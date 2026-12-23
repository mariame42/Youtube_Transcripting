"""Read a saved run back off disk.

Exists so the summary stage can be driven independently of the fetch stage.
That separation is worth having for three reasons:

* **Fetching is the fragile part.** YouTube bot-gates hosts, and a transcript
  that took a residential IP or a paid provider to obtain should not have to be
  re-fetched because you want to try a different summary model.
* **Summarisation is the part you iterate on.** Comparing Qwen against Gemini on
  the same transcript is the only way to settle Arabic quality, and it should
  cost one API call per comparison, not one transcript fetch as well.
* **Costs are separable.** A re-summarise is ~$0.002; a re-fetch can be a paid
  provider call or minutes of ASR.

The format read here is exactly what :meth:`TranscriptResult.as_dict` writes, so
``--json -o file`` output round-trips without a separate export step.
"""

from __future__ import annotations

import json
from pathlib import Path

from .errors import PipelineError
from .models import (
    AttemptOutcome,
    KeyPoint,
    QuestionAnswer,
    Segment,
    SourceAttempt,
    Summary,
    TextSource,
    Transcript,
    TranscriptResult,
    VideoMetadata,
)


class TranscriptFileError(PipelineError):
    """The file is missing, unreadable, or not a transcript run."""

    code = "bad_transcript_file"


def summary_from_dict(payload: dict) -> Summary:
    """Rebuild a :class:`Summary` from its ``as_dict`` form."""
    return Summary(
        language=payload.get("language", ""),
        title=payload.get("title", ""),
        summary=payload.get("summary", ""),
        key_points=[
            KeyPoint(timestamp=str(k.get("timestamp", "")), point=str(k.get("point", "")))
            for k in payload.get("key_points") or []
        ],
        questions=[
            QuestionAnswer(
                question=str(q.get("question", "")),
                answer=str(q.get("answer", "")),
                timestamps=[str(t) for t in (q.get("timestamps") or [])],
            )
            for q in payload.get("questions") or []
        ],
        coverage_note=payload.get("coverage_note", ""),
        provider=payload.get("provider", ""),
        cost_usd=float(payload.get("cost_usd", 0.0) or 0.0),
        input_tokens=int(payload.get("input_tokens", 0) or 0),
        output_tokens=int(payload.get("output_tokens", 0) or 0),
        elapsed_s=float(payload.get("elapsed_s", 0.0) or 0.0),
        transcript_truncated=bool(payload.get("transcript_truncated", False)),
        grounding=payload.get("grounding") or {},
    )


def result_from_dict(payload: dict) -> TranscriptResult:
    """Rebuild a full :class:`TranscriptResult`, attempt log included.

    Used by the cache, which stores exactly what ``as_dict`` produces.
    """
    result = _result_from_payload(payload, source_label="cache")
    for raw in payload.get("attempts") or []:
        result.attempts.append(
            SourceAttempt(
                source=raw.get("source", "unknown"),
                outcome=AttemptOutcome(raw.get("outcome", "success")),
                elapsed_s=float(raw.get("elapsed_s", 0.0) or 0.0),
                cost_usd=float(raw.get("cost_usd", 0.0) or 0.0),
                error_code=raw.get("error_code"),
                detail=raw.get("detail"),
            )
        )
    result.elapsed_s = float(payload.get("elapsed_s", 0.0) or 0.0)
    if payload.get("summary"):
        result.summary = summary_from_dict(payload["summary"])
    return result


def load_result(path: str | Path) -> TranscriptResult:
    """Rebuild a :class:`TranscriptResult` from a saved JSON run.

    Accepts both the full run shape (``{"video": ..., "transcript": ...}``) and
    a bare transcript object, so a hand-extracted fragment still works.
    """
    path = Path(path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise TranscriptFileError(f"No such file: {path}") from exc
    except ValueError as exc:
        raise TranscriptFileError(f"{path} is not valid JSON: {exc}") from exc
    except OSError as exc:
        raise TranscriptFileError(f"Could not read {path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise TranscriptFileError(f"{path} does not contain a transcript run")

    body = payload.get("transcript") if "transcript" in payload else payload
    if not isinstance(body, dict):
        raise TranscriptFileError(f"{path} has no 'transcript' object")

    raw_segments = body.get("segments")
    if not raw_segments:
        raise TranscriptFileError(
            f"{path} has no transcript segments. A run that failed or was saved "
            f"with --no-segments cannot be summarised."
        )

    segments = [
        Segment(
            start=float(s.get("start", 0.0)),
            duration=float(s.get("duration", 0.0)),
            text=str(s.get("text", "")),
        )
        for s in raw_segments
        if str(s.get("text", "")).strip()
    ]
    if not segments:
        raise TranscriptFileError(f"{path} contains only empty segments")

    return _result_from_payload(payload, source_label=path.stem)


def _result_from_payload(payload: dict, source_label: str) -> TranscriptResult:
    """Shared rebuild for both the file loader and the cache."""
    body = payload.get("transcript") if "transcript" in payload else payload
    raw_segments = (body or {}).get("segments") or []
    segments = [
        Segment(
            start=float(s.get("start", 0.0)),
            duration=float(s.get("duration", 0.0)),
            text=str(s.get("text", "")),
        )
        for s in raw_segments
        if str(s.get("text", "")).strip()
    ]
    if not segments:
        raise TranscriptFileError("No usable transcript segments")

    video = payload.get("video") or {}
    video_id = body.get("video_id") or video.get("video_id") or source_label

    # `source` is informational once loaded; an unrecognised value should not
    # block a re-summarise of a perfectly good transcript.
    try:
        source = TextSource(body.get("source", TextSource.YOUTUBE_CAPTIONS))
    except ValueError:
        source = TextSource.YOUTUBE_CAPTIONS

    transcript = Transcript(
        video_id=video_id,
        segments=segments,
        language=body.get("language") or "und",
        source=source,
        provider=body.get("provider") or "loaded-from-file",
        is_generated=body.get("is_generated"),
        cost_usd=0.0,  # already paid; not re-charged to this run
    )

    duration = video.get("duration_s")
    return TranscriptResult(
        metadata=VideoMetadata(
            video_id=video_id,
            title=video.get("title"),
            channel=video.get("channel"),
            duration_s=float(duration) if duration else None,
        ),
        transcript=transcript,
    )
