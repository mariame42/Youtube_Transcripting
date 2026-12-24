"""Run the YouSumm black-box samples through our pipeline and write a comparison.

Every sample that yields a transcript is also summarised, because the brief
asks for cost per run in the test results and the transcript tiers are often
free -- a run that reaches a caption track and stops reports $0.00, which
evidences nothing about what the pipeline actually costs. The summary stage is
also where Arabic and English output quality becomes visible at all.

Summaries are cached under their own key, so re-running costs one model call
per sample only when the transcript, model or prompt changed.

Results go to ``output/``, which is gitignored apart from ``comparison.md``.
Re-run with:

    uv run python scripts/compare_yousumm_samples.py
"""

from __future__ import annotations

import json
import pathlib
import time
from datetime import datetime
from pathlib import Path

from youtube_summarizer.audio import DownloadTimeout
from youtube_summarizer.errors import (
    AllSourcesFailed,
    BlockedByYouTube,
    FatalVideoError,
    NetworkUnavailable,
    PipelineError,
    YouTubeBlocked,
)
from youtube_summarizer.pipeline import TranscriptPipeline

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output"
#: Superseded runs. A sample can change tier between runs -- YouTube published
#: auto-captions for "-nDBEFGPwgo" forty minutes after speech recognition had
#: been the only way to transcribe it -- and the newer run is not more
#: informative than the one it replaces, just more recent. Both are evidence.
ARCHIVE = OUTPUT / "ours" / "archive"

# Observed YouSumm app results, recorded by hand during black-box testing.
SAMPLES = [
    {
        "id": "N6fadxTRTBY",
        "label": "Arabic as main + more than hour",
        "url": "https://youtu.be/N6fadxTRTBY",
        "lang": "ar",
        "yousumm": {
            "time": "4 sec",
            "processed": True,
            "languages": "arabic",
            "error": None,
        },
    },
    {
        "id": "q0mmJrkQYaU",
        "label": "No sound",
        "url": "https://youtu.be/q0mmJrkQYaU",
        "lang": "en",
        "yousumm": {
            "time": "6 sec",
            "processed": False,
            "languages": None,
            "error": "No subtitles for this video / youtube doesn't provide subtitles for this video",
        },
    },
    {
        "id": "ocH1NEPn17E",
        "label": "Birds sound",
        "url": "https://youtu.be/ocH1NEPn17E",
        "lang": "ar",
        "yousumm": {
            "time": "40-50 sec first run; later runs instant (cache)",
            "processed": False,
            "languages": None,
            "error": "No subtitles for this video / youtube doesn't provide subtitles for this video",
        },
    },
    {
        "id": "1F_WfPYqYQk",
        "label": "Music, subtitles are [music] tags",
        "url": "https://youtu.be/1F_WfPYqYQk",
        "lang": "ar",
        "yousumm": {
            "time": "4 sec",
            "processed": True,
            "languages": "arabic",
            "error": None,
        },
    },
    {
        "id": "jscJ8ep7WV4",
        "label": 'With subtitles "Hi only"',
        "url": "https://youtu.be/jscJ8ep7WV4",
        "lang": "ar",
        "yousumm": {
            "time": "4 sec",
            "processed": True,
            "languages": "arabic",
            "error": None,
        },
    },
    {
        "id": "X49Hoh5tR-0",
        "label": "With full subtitles",
        "url": "https://youtu.be/X49Hoh5tR-0",
        "lang": "en",
        "yousumm": {
            "time": "20 sec",
            "processed": True,
            "languages": "english",
            "error": None,
        },
    },
    {
        "id": "-nDBEFGPwgo",
        "label": "Without subtitles",
        "url": "https://youtu.be/-nDBEFGPwgo",
        "lang": "en",
        "yousumm": {
            "time": "6 sec",
            "processed": False,
            "languages": None,
            "error": "No subtitles for this video / youtube doesn't provide subtitles for this video",
        },
    },
]


# How much a result is worth keeping. A run blocked by YouTube tells us nothing
# about the video, so it must never overwrite a real verdict from a run that got
# through -- in a flaky environment the newest run is often the least useful one.
# Derived from the error classes rather than hand-written strings: the first
# version of this set listed "blocked_by_youtube" but not "youtube_blocked",
# so a fully gated run was scored as a real finding about the video and
# preserved over good data. Deriving it makes a missing code an ImportError.
_INFRASTRUCTURE_ERRORS = (
    AllSourcesFailed,
    YouTubeBlocked,
    NetworkUnavailable,
    BlockedByYouTube,
    DownloadTimeout,
)
_INFRASTRUCTURE_CODES = {error.code for error in _INFRASTRUCTURE_ERRORS}


def _result_rank(result: dict) -> int:
    """2 = transcript, 1 = real verdict about the video, 0 = infrastructure noise."""
    if result.get("processed"):
        return 2
    if result.get("error_code") in _INFRASTRUCTURE_CODES:
        return 0
    return 1


#: Fields that record work actually done. A cache hit performs none of it, so
#: these carry forward from the last run that did rather than being overwritten
#: with zeros -- "processing time and estimated cost per run" is a measurement,
#: and 0.00s is a fact about our cache, not about the video.
_MEASURED_FIELDS = (
    "elapsed_s",
    "total_elapsed_s",
    "summary_elapsed_s",
    "cost_usd",
    "total_cost_usd",
    "summary_cost_usd",
)


def _is_cache_hit(result: dict) -> bool:
    """Whether this run returned a stored answer instead of doing the work.

    Successes report it directly. A fatal verdict carries no ``cache_hit``
    field, but it cannot be reached in zero seconds without one: every cold
    path makes at least one network call first.
    """
    if result.get("cache_hit"):
        return True
    return not result.get("processed") and result.get("elapsed_s", 0.0) <= 0.0


def _carry_forward_measurements(current: dict, previous: dict | None) -> dict:
    """Keep the last real timing and cost when this run only hit the cache.

    A previous cache-hit run is safe to inherit from: its measurements were
    themselves carried forward from the last cold run, so the chain always
    terminates at a real measurement.
    """
    merged = dict(current)
    if previous is None or not _is_cache_hit(current):
        merged["measured_at"] = current.get("run_at")
        return merged
    for field in _MEASURED_FIELDS:
        if field in previous:
            merged[field] = previous[field]
    merged["measured_at"] = previous.get("measured_at") or previous.get("run_at")
    return merged


def _evidence_key(result: dict) -> tuple:
    """What makes a run materially different evidence, rather than a repeat.

    Timing and cost vary run to run and are not interesting on their own; the
    winning tier and the verdict are the things a reader draws conclusions from.
    """
    return (result.get("processed"), result.get("error_code"), result.get("source"))


def _archive(previous: dict, video_id: str) -> pathlib.Path | None:
    """Keep a superseded run, so a tier that no longer fires is still evidenced."""
    stamp = str(previous.get("run_at") or "unknown").replace(":", "").replace(" ", "_")
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    path = ARCHIVE / f"{video_id}.{stamp}.json"
    if path.exists():
        return None
    path.write_text(json.dumps(previous, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _load_archive() -> dict[str, list[dict]]:
    """Archived runs by video id, oldest first."""
    archived: dict[str, list[dict]] = {}
    if not ARCHIVE.exists():
        return archived
    for path in sorted(ARCHIVE.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        video_id = path.name.split(".")[0] or path.stem
        archived.setdefault(video_id, []).append(entry)
    return archived


def _load_previous(path: pathlib.Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _preview(segments, limit: int = 8) -> list[str]:
    lines = []
    for segment in segments[:limit]:
        lines.append(f"[{segment.timestamp}] {segment.text}")
    if len(segments) > limit:
        lines.append(f"... ({len(segments) - limit} more segments)")
    return lines


#: Summary columns every row carries, so a failed run and a summarised one have
#: the same shape and the table formatter needs no special cases.
_NO_SUMMARY = {
    "summary_ok": False,
    "summary_error": "no transcript to summarise",
    "summary_cost_usd": 0.0,
    "summary_elapsed_s": 0.0,
    "summary_provider": None,
    "key_point_count": 0,
    "question_count": 0,
    "grounded_ratio": None,
}


def _summary_fields(result) -> dict:
    """Flatten the summary stage into the columns the comparison table needs.

    A missing summary is reported, never fatal: ``add_summary`` degrades rather
    than raising, and the transcript is the mandatory deliverable.
    """
    summary = result.summary
    if summary is None:
        return {**_NO_SUMMARY, "summary_error": result.summary_error or "not generated"}
    grounding = summary.grounding or {}
    return {
        "summary_ok": True,
        "summary_error": None,
        "summary_cost_usd": round(summary.cost_usd, 6),
        "summary_elapsed_s": round(summary.elapsed_s, 2),
        "summary_provider": summary.provider,
        "key_point_count": len(summary.key_points),
        "question_count": len(summary.questions),
        "grounded_ratio": grounding.get("grounded_ratio"),
    }


def run_ours(sample: dict) -> dict:
    started = time.monotonic()
    pipeline = TranscriptPipeline()
    try:
        result = pipeline.run(sample["url"], sample["lang"])
    except FatalVideoError as exc:
        return {
            "processed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "language": None,
            "source": None,
            "error_code": getattr(exc, "code", "fatal"),
            "error": str(exc),
            "attempts": [a.as_dict() for a in getattr(exc, "attempts", [])],
            # A fatal verdict can follow a tier that succeeded and charged us
            # (no_speech after a paid fetch), so cost comes from the attempts.
            "cost_usd": round(sum(a.cost_usd for a in getattr(exc, "attempts", [])), 6),
            "preview": [],
            **_NO_SUMMARY,
        }
    except AllSourcesFailed as exc:
        return {
            "processed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "language": None,
            "source": None,
            "error_code": exc.code,
            "error": str(exc),
            "attempts": [a.as_dict() for a in exc.attempts],
            "cost_usd": round(sum(a.cost_usd for a in exc.attempts), 6),
            "preview": [],
            **_NO_SUMMARY,
        }
    except PipelineError as exc:
        return {
            "processed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "language": None,
            "source": None,
            "error_code": getattr(exc, "code", "error"),
            "error": str(exc),
            "attempts": [a.as_dict() for a in getattr(exc, "attempts", [])],
            # A fatal verdict can follow a tier that succeeded and charged us
            # (no_speech after a paid fetch), so cost comes from the attempts.
            "cost_usd": round(sum(a.cost_usd for a in getattr(exc, "attempts", [])), 6),
            "preview": [],
            **_NO_SUMMARY,
        }

    # The transcript is in hand, so the summary stage runs against it. Its cost
    # and its citation-verification rate are the only evidence the test results
    # carry for the summary, translation and grounding stages.
    #
    # Read the transcript time first: add_summary accumulates into elapsed_s,
    # so afterwards it is the total, and treating it as transcript-only would
    # count the summary twice.
    transcript_elapsed = result.elapsed_s
    pipeline.add_summary(result, sample["lang"])

    payload = result.as_dict(include_segments=True)
    payload["processed"] = True
    payload["elapsed_s"] = round(transcript_elapsed, 2)
    payload["error_code"] = None
    payload["error"] = None
    payload["preview"] = _preview(result.transcript.segments)
    payload["language"] = result.transcript.language
    payload["source"] = f"{result.transcript.source.value} via {result.transcript.provider}"
    payload["cost_usd"] = round(result.cost_usd, 6)
    payload.update(_summary_fields(result))
    # Headline figures: YouSumm's recorded times cover its summary too, so
    # comparing transcript-only time against them would flatter us.
    payload["total_cost_usd"] = round(result.cost_usd + payload["summary_cost_usd"], 6)
    payload["total_elapsed_s"] = round(result.elapsed_s, 2)
    return payload


def _yn(value: bool) -> str:
    return "yes" if value else "no"


def _cell(text: object, limit: int = 90) -> str:
    """One table cell: pipes escaped, long text cut to its first sentence.

    The full text is never lost -- it is printed under the sample below. A
    verdict repeated at full length in four rows turns the summary table into
    something nobody reads.
    """
    value = str(text).replace("|", "/").strip()
    if len(value) <= limit:
        return value
    head = value[:limit]
    stop = head.rfind(". ")
    return (head[: stop + 1] if stop > limit // 2 else head.rstrip()) + " [...]"


def _summary_cell(ours: dict) -> str:
    """Table cell for the summary stage: what it produced, or why it did not."""
    if ours.get("summary_ok"):
        return f"{ours['key_point_count']} key points, {ours['question_count']} Q&A"
    # A refusal is the correct outcome for a speechless video, so it is reported
    # as a result rather than hidden behind a dash.
    return str(ours.get("summary_error") or "-").replace("|", "/")


def _citation_cell(ours: dict) -> str:
    ratio = ours.get("grounded_ratio")
    return "-" if ratio is None else f"{ratio * 100:.0f}%"


def _superseded_section(rows: list[dict]) -> list[str]:
    """Earlier runs whose verdict or winning tier differed from the current one.

    Without this the table only ever shows the most recent answer, and a tier
    that fired once and then stopped being needed leaves no trace -- which is
    how the only end-to-end evidence for speech recognition came to be
    overwritten by a caption track that did not exist an hour earlier.
    """
    archived = _load_archive()
    if not archived:
        return []
    labels = {row["id"]: row["label"] for row in rows}
    lines = [
        "",
        "## Superseded runs",
        "",
        "The same video can resolve through a different tier on a later run, so",
        "the current table is a snapshot rather than the whole record. Earlier",
        "runs that reached a different verdict or tier are kept in",
        "`output/ours/archive/` and listed here.",
        "",
        "| Sample | Run at | Processed | Source / error |",
        "|---|---|---|---|",
    ]
    for video_id, entries in sorted(archived.items()):
        for entry in entries:
            detail = entry.get("source") or entry.get("error") or "-"
            lines.append(
                "| {label} | {at} | {ok} | {detail} |".format(
                    label=labels.get(video_id, video_id),
                    at=entry.get("run_at") or "-",
                    ok=_yn(bool(entry.get("processed"))),
                    detail=str(detail).replace("|", "/"),
                )
            )
    return lines


def _summary_detail(ours: dict, key_point_limit: int = 4) -> list[str]:
    """The summary itself, which is the only readable evidence of its quality.

    Key points are truncated: the point is to show the register and that every
    claim carries a verified timestamp, not to reproduce the whole summary.
    """
    if not ours.get("summary_ok"):
        if ours.get("summary_error") and ours.get("processed"):
            return [f"Summary: not generated -- {ours['summary_error']}", ""]
        return []

    summary = ours.get("summary") or {}
    grounding = summary.get("grounding") or {}
    lines = [
        "Summary:",
        "",
        f"- provider: {ours.get('summary_provider') or '-'}",
        f"- tokens: {summary.get('input_tokens', 0):,} in"
        f" / {summary.get('output_tokens', 0):,} out",
        f"- citations: {grounding.get('exact', 0)} exact,"
        f" {grounding.get('snapped', 0)} snapped to a nearby segment,"
        f" {grounding.get('dropped', 0)} dropped as unverifiable",
    ]
    if summary.get("coverage_note"):
        lines.append(f"- coverage note: {summary['coverage_note']}")
    if summary.get("summary"):
        lines += ["", f"> {summary['summary']}"]
    key_points = summary.get("key_points") or []
    if key_points:
        lines += ["", "Key points:", ""]
        for point in key_points[:key_point_limit]:
            stamp = point.get("timestamp") or "-"
            lines.append(f"- [{stamp}] {point.get('point', '')}")
        if len(key_points) > key_point_limit:
            lines.append(f"- ... ({len(key_points) - key_point_limit} more)")
    lines.append("")
    return lines


def write_comparison(rows: list[dict]) -> None:
    lines = [
        "# YouSumm vs our pipeline",
        "",
        "YouSumm numbers are the hand-recorded app results. Our numbers are from",
        "this run of `scripts/compare_yousumm_samples.py`.",
        "",
        "Our time and cost are totals for the whole run -- transcript *and*",
        "summary -- because YouSumm's recorded times cover its summary too.",
        "Citations is the share of summary timestamps that verified against the",
        "transcript; unverifiable ones are removed before the summary is shown.",
        "",
        "A `*` marks a row this run served from cache. Its time and cost are the",
        "last cold measurement, carried forward -- a cache hit returns in ~0.0s",
        "for $0, which measures the cache rather than the pipeline.",
        "",
        "| Sample | YouSumm processed | YouSumm time | YouSumm language | YouSumm error | Ours processed | Ours time | Ours cost | Ours language | Ours source / error | Summary | Citations |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        ys = row["yousumm"]
        ours = row["ours"]
        ours_detail = ours.get("source") or ours.get("error") or "-"
        lines.append(
            "| {label} | {yp} | {yt} | {yl} | {ye} | {op} | {ot:.2f}s{cached} | ${oc:.5f} "
            "| {ol} | {od} | {sm} | {ci} |".format(
                label=row["label"],
                yp=_yn(ys["processed"]),
                yt=ys["time"],
                yl=ys["languages"] or "-",
                ye=_cell(ys["error"] or "-", 56),
                op=_yn(ours["processed"]),
                ot=ours.get("total_elapsed_s", ours["elapsed_s"]),
                cached=" *" if ours.get("served_from_cache") else "",
                oc=ours.get("total_cost_usd", ours.get("cost_usd", 0.0)),
                ol=ours.get("language") or "-",
                od=_cell(ours_detail),
                sm=_summary_cell(ours),
                ci=_citation_cell(ours),
            )
        )

    lines += _superseded_section(rows)
    lines += ["", "## Per-sample detail", ""]
    for row in rows:
        ys = row["yousumm"]
        ours = row["ours"]
        lines += [
            f"### {row['label']}",
            "",
            f"- URL: {row['url']}",
            f"- Requested language: `{row['lang']}`",
            "",
            "**YouSumm**",
            "",
            f"- time: {ys['time']}",
            f"- processed: {_yn(ys['processed'])}",
            f"- languages: {ys['languages'] or '-'}",
            f"- error: {ys['error'] or '-'}",
            "",
            "**Ours**",
            "",
            f"- time: {ours['elapsed_s']:.2f}s transcript"
            f" + {ours.get('summary_elapsed_s', 0):.2f}s summary",
            f"- processed: {_yn(ours['processed'])}",
            f"- language: {ours.get('language') or '-'}",
            f"- source: {ours.get('source') or '-'}",
            f"- cost: ${ours.get('cost_usd', 0):.5f} transcript"
            f" + ${ours.get('summary_cost_usd', 0):.5f} summary"
            f" = ${ours.get('total_cost_usd', ours.get('cost_usd', 0)):.5f}",
            f"- error: {ours.get('error') or '-'}",
            "",
        ]
        lines.extend(_summary_detail(ours))
        if ours.get("preview"):
            lines.append("Transcript preview:")
            lines.append("")
            lines.extend(f"    {line}" for line in ours["preview"])
            lines.append("")
        if ours.get("attempts"):
            lines.append("Fallback chain:")
            lines.append("")
            for attempt in ours["attempts"]:
                lines.append(
                    f"- {attempt['source']}: {attempt['outcome']}"
                    f" ({attempt.get('detail') or attempt.get('error_code') or ''})"
                )
            lines.append("")

    (OUTPUT / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "yousumm").mkdir(exist_ok=True)
    (OUTPUT / "ours").mkdir(exist_ok=True)

    yousumm_dump = []
    rows = []

    for sample in SAMPLES:
        print(f"Running {sample['id']} ({sample['label']})...", flush=True)
        yousumm_dump.append(
            {
                "id": sample["id"],
                "label": sample["label"],
                "url": sample["url"],
                **sample["yousumm"],
            }
        )
        (OUTPUT / "yousumm" / f"{sample['id']}.json").write_text(
            json.dumps(
                {
                    "id": sample["id"],
                    "label": sample["label"],
                    "url": sample["url"],
                    **sample["yousumm"],
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        ours = run_ours(sample)
        ours["run_at"] = datetime.now().astimezone().isoformat(timespec="seconds")

        out_path = OUTPUT / "ours" / f"{sample['id']}.json"
        previous = _load_previous(out_path)
        status = "ok" if ours["processed"] else ours.get("error_code")

        if previous is not None and _result_rank(previous) > _result_rank(ours):
            # Keep the better earlier result and say so, rather than silently
            # replacing evidence with "YouTube blocked us".
            print(
                f"  -> {status} in {ours['elapsed_s']:.2f}s"
                f"  (keeping better result from {previous.get('run_at', 'an earlier run')})",
                flush=True,
            )
            ours = previous
        else:
            cached = _is_cache_hit(ours)
            if previous is not None and _evidence_key(previous) != _evidence_key(ours):
                archived = _archive(previous, sample["id"])
                if archived is not None:
                    print(f"  -> archived the superseded run to {archived.name}", flush=True)
            ours = _carry_forward_measurements(ours, previous)
            # Recorded rather than re-derived: carry-forward restores a non-zero
            # elapsed_s, after which the run is indistinguishable from a cold one.
            ours["served_from_cache"] = cached
            out_path.write_text(
                json.dumps(ours, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            suffix = (
                f"  (cache hit; timings measured {ours.get('measured_at', 'earlier')})"
                if cached
                else ""
            )
            print(f"  -> {status} in {ours['elapsed_s']:.2f}s{suffix}", flush=True)

        rows.append({**sample, "ours": ours})

    (OUTPUT / "yousumm.json").write_text(
        json.dumps(yousumm_dump, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    write_comparison(rows)
    (OUTPUT / "README.md").write_text(
        "\n".join(
            [
                "# Sample comparison output",
                "",
                "- `yousumm/` and `yousumm.json`: hand-recorded YouSumm app results",
                "- `ours/`: our pipeline result for the same video",
                "- `comparison.md`: side-by-side table and per-sample detail",
                "",
                "Re-run with `make compare`.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(f"Wrote {OUTPUT / 'comparison.md'}")


if __name__ == "__main__":
    main()
