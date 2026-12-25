"""Run one link through every chosen method and model, and compare them.

Methods run one after another rather than side by side: local Whisper takes
the whole CPU, so running it next to anything else would slow both down and
the timings would measure the contention, not the method. The cache is skipped
for the same reason -- a cached answer measures the disk.
"""

from __future__ import annotations

import copy
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

from web.server import (
    METHOD_LABELS,
    MODEL_LABELS,
    Timeline,
    available_options,
    friendly_error,
    method_sources,
    relabel_speech_attempts,
)
from youtube_summarizer.config import Config
from youtube_summarizer.errors import PipelineError
from youtube_summarizer.models import TranscriptResult
from youtube_summarizer.pipeline import TranscriptPipeline
from youtube_summarizer.youtube import extract_video_id

from . import store
from .judge import Judge, JudgeFailed

logger = logging.getLogger(__name__)

Send = Callable[[str, dict], None]

#: A stage "streamed" when its first text came this much earlier than its end.
#: Below this the difference is the time it takes to render, not streaming.
STREAM_MARGIN_S = 0.5

_TRANSCRIPT_EVENTS = {"segment", "transcript_reset", "transcript_rejected", "transcript_done"}
_SUMMARY_EVENTS = {"summary_start", "summary_partial", "summary_reset", "summary_done"}


def streamed(first_s: float | None, end_s: float | None) -> bool:
    """Whether text was on screen noticeably before the stage finished."""
    if first_s is None or end_s is None:
        return False
    return end_s - first_s >= STREAM_MARGIN_S


def run_analysis(
    payload: dict,
    send: Send,
    judge: Judge | None = None,
    config_factory: Callable[[], Config] = Config.from_env,
    save: bool = True,
) -> dict:
    """Compare the chosen methods and models on one link; returns the report."""
    url = str(payload.get("url") or "").strip()
    language = str(payload.get("lang") or "en").lower()
    options = available_options(config_factory())
    usable_methods = [m["id"] for m in options["methods"] if m["available"] and m["id"] != "auto"]
    methods = [m for m in payload.get("methods") or usable_methods if m in usable_methods]
    models = [m for m in payload.get("models") or options["models"] if m in options["models"]]
    judge = judge or Judge(config_factory().summary)

    report: dict = {
        "url": url,
        "lang": language,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "methods": [],
        "transcripts": {},
        "transcript_ranking": None,
        "transcript_judge_error": None,
        "best_method": None,
        "best_chosen_by": None,
        "summaries": [],
        "summary_ranking": None,
        "summary_judge_error": None,
        "judge_model": judge.model,
        "error": None,
    }

    try:
        report["video_id"] = extract_video_id(url)
    except PipelineError:
        report["error"] = "That is not a valid YouTube link."
    if not report["error"] and not methods:
        report["error"] = "Tick at least one transcript method that is set up."
    if report["error"]:
        send("done", report)
        return report

    send(
        "analysis_start",
        {
            "video_id": report["video_id"],
            "methods": [{"id": m, "label": METHOD_LABELS.get(m, m)} for m in methods],
            "models": [{"id": m, "label": MODEL_LABELS.get(m, m)} for m in models],
            "judge_model": judge.model,
            "judge_available": judge.available,
        },
    )

    results: dict[str, TranscriptResult] = {}
    for method in methods:
        entry, result = _run_method(method, url, language, send, config_factory)
        report["methods"].append(entry)
        if result is not None:
            results[method] = result
            report["transcripts"][method] = [s.as_dict() for s in result.transcript.segments]

    if not results:
        report["error"] = "No method produced a transcript."
        return _finish(report, send, save)

    metadata = next(iter(results.values())).metadata
    best = _rank_transcripts(report, results, metadata, judge, send)
    report["best_method"] = best
    send("best_transcript", {"method": best, "chosen_by": report["best_chosen_by"]})

    summaries: dict[str, dict] = {}
    for model in models:
        entry, summary = _run_model(model, results[best], language, send, config_factory)
        report["summaries"].append(entry)
        if summary is not None:
            summaries[model] = summary

    if summaries:
        _rank_summaries(report, results[best], summaries, judge, send)

    return _finish(report, send, save)


def _run_method(
    method: str, url: str, language: str, send: Send, config_factory: Callable[[], Config]
) -> tuple[dict, TranscriptResult | None]:
    config = config_factory()
    pipeline = TranscriptPipeline(config=config, sources=method_sources(config, method))
    timeline = Timeline()

    def on_event(kind: str, data: dict) -> None:
        timeline.record(kind)
        if kind in _TRANSCRIPT_EVENTS:
            send(kind, {**data, "method": method})

    send("method_start", {"method": method})
    started = time.monotonic()
    result: TranscriptResult | None = None
    error = None
    try:
        result = pipeline.run(url, language, summarize=False, use_cache=False, on_event=on_event)
    except PipelineError as exc:
        attempts = relabel_speech_attempts(
            [a.as_dict() for a in getattr(exc, "attempts", [])], method
        )
        error = friendly_error(getattr(exc, "code", "error"), str(exc), attempts)
    except Exception as exc:  # noqa: BLE001 - one broken method must not end the comparison
        logger.exception("Method %s crashed during analysis", method)
        error = f"Unexpected error: {type(exc).__name__}"
    total_s = round(time.monotonic() - started, 2)

    marks = timeline.as_dict()
    first_s = marks["transcript_first_s"] if result is not None else None
    end_s = marks["transcript_done_s"] if result is not None else None
    entry = {
        "method": method,
        "label": METHOD_LABELS.get(method, method),
        "ok": result is not None,
        "error": error,
        "first_s": first_s,
        "total_s": total_s,
        "streamed": streamed(first_s, end_s),
        "cost_usd": round(result.cost_usd, 6) if result is not None else 0.0,
        "lines": len(result.transcript.segments) if result is not None else 0,
        "chars": len(result.transcript.text) if result is not None else 0,
        "language": result.transcript.language if result is not None else None,
        "provider": result.transcript.provider if result is not None else None,
    }
    send("method_done", entry)
    return entry, result


def _rank_transcripts(
    report: dict, results: dict[str, TranscriptResult], metadata, judge: Judge, send: Send
) -> str:
    first_that_worked = next(iter(results))
    if not judge.available:
        report["transcript_judge_error"] = judge.unavailable_reason
    else:
        send("judge_start", {"stage": "transcripts", "model": judge.model})
        try:
            ranking = judge.judge_transcripts(
                metadata, {m: r.transcript.segments for m, r in results.items()}
            )
        except JudgeFailed as exc:
            report["transcript_judge_error"] = str(exc)
        else:
            report["transcript_ranking"] = ranking
            send("transcript_ranking", ranking)
            if ranking.get("best") in results:
                report["best_chosen_by"] = "judge"
                return ranking["best"]

    if report["transcript_judge_error"]:
        send("judge_failed", {"stage": "transcripts", "reason": report["transcript_judge_error"]})
    report["best_chosen_by"] = "first that worked"
    return first_that_worked


def _run_model(
    model: str,
    source: TranscriptResult,
    language: str,
    send: Send,
    config_factory: Callable[[], Config],
) -> tuple[dict, dict | None]:
    config = config_factory()
    config.summary.models = [model]
    pipeline = TranscriptPipeline(config=config, sources=[])
    result = copy.copy(source)
    result.summary = None
    result.summary_error = None
    timeline = Timeline()

    def on_event(kind: str, data: dict) -> None:
        timeline.record(kind)
        if kind in _SUMMARY_EVENTS:
            send(kind, {**data, "model": model})

    send("model_start", {"model": model})
    started = time.monotonic()
    pipeline.add_summary(result, language, use_cache=False, on_event=on_event)
    total_s = round(time.monotonic() - started, 2)

    marks = timeline.as_dict()
    summary = result.summary
    ok = summary is not None
    entry = {
        "model": model,
        "label": MODEL_LABELS.get(model, model),
        "ok": ok,
        "error": None if ok else friendly_error("summarization_failed", result.summary_error),
        "first_s": marks["summary_first_s"] if ok else None,
        "total_s": total_s,
        "streamed": ok and streamed(marks["summary_first_s"], marks["summary_end_s"]),
        "cost_usd": round(summary.cost_usd, 6) if ok else 0.0,
        "key_points": len(summary.key_points) if ok else 0,
        "questions": len(summary.questions) if ok else 0,
        "removed": len(summary.removed) if ok else 0,
        "summary": summary.as_dict() if ok else None,
    }
    send("model_done", entry)
    return entry, entry["summary"]


def _rank_summaries(
    report: dict, source: TranscriptResult, summaries: dict[str, dict], judge: Judge, send: Send
) -> None:
    if not judge.available:
        report["summary_judge_error"] = judge.unavailable_reason
    else:
        send("judge_start", {"stage": "summaries", "model": judge.model})
        try:
            ranking = judge.judge_summaries(source.transcript.segments, summaries)
        except JudgeFailed as exc:
            report["summary_judge_error"] = str(exc)
        else:
            report["summary_ranking"] = ranking
            send("summary_ranking", ranking)
            return
    send("judge_failed", {"stage": "summaries", "reason": report["summary_judge_error"]})


def _finish(report: dict, send: Send, save: bool) -> dict:
    report["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    judge_cost = sum(
        (ranking or {}).get("cost_usd", 0.0)
        for ranking in (report["transcript_ranking"], report["summary_ranking"])
    )
    report["cost_usd"] = round(
        sum(m["cost_usd"] for m in report["methods"])
        + sum(s["cost_usd"] for s in report["summaries"])
        + judge_cost,
        6,
    )
    if save:
        report["id"] = store.save(report)
    send("done", report)
    return report
