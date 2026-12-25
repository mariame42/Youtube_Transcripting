"""Data types shared across the pipeline."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum


class TextSource(StrEnum):
    """Which tier of the fallback chain produced the text.

    Mirrors the three sources named in the assignment brief.
    """

    YOUTUBE_CAPTIONS = "existing_captions"
    THIRD_PARTY_API = "third_party_transcript_api"
    SPEECH_RECOGNITION = "speech_recognition"


class AttemptOutcome(StrEnum):
    SUCCESS = "success"
    SKIPPED = "skipped"  # not configured / not enabled
    FAILED = "failed"  # recoverable, chain continued
    FATAL = "fatal"  # chain aborted


@dataclass
class SourceAttempt:
    """One tier's turn at bat. Collected for every run, successful or not.

    This is the audit trail that makes the fallback chain observable: which
    tiers ran, why each one gave up, and what it cost.
    """

    source: str
    outcome: AttemptOutcome
    elapsed_s: float = 0.0
    cost_usd: float = 0.0
    error_code: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "outcome": self.outcome.value,
            "elapsed_s": round(self.elapsed_s, 3),
            "cost_usd": round(self.cost_usd, 6),
            "error_code": self.error_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Segment:
    """A timestamped slice of transcript. Times are seconds from video start."""

    start: float
    duration: float
    text: str

    @property
    def end(self) -> float:
        return self.start + self.duration

    def shifted(self, offset: float) -> Segment:
        """Return this segment moved along the timeline by ``offset`` seconds."""
        return Segment(start=self.start + offset, duration=self.duration, text=self.text)

    @property
    def timestamp(self) -> str:
        """``h:mm:ss`` / ``m:ss`` label, matching YouTube's own deep-link format."""
        total = int(self.start)
        hours, remainder = divmod(total, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    def as_dict(self) -> dict:
        return {
            "start": round(self.start, 3),
            "duration": round(self.duration, 3),
            "timestamp": self.timestamp,
            "text": self.text,
        }


@dataclass
class VideoMetadata:
    """What we know about the video before transcribing it."""

    video_id: str
    title: str | None = None
    channel: str | None = None
    duration_s: float | None = None
    is_live: bool = False
    language_hint: str | None = None

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    def as_dict(self) -> dict:
        return {
            "video_id": self.video_id,
            "url": self.url,
            "title": self.title,
            "channel": self.channel,
            "duration_s": self.duration_s,
            "is_live": self.is_live,
        }


@dataclass
class Transcript:
    """A transcript plus the provenance needed to report source, time and cost."""

    video_id: str
    segments: list[Segment]
    language: str
    source: TextSource
    provider: str
    #: True = auto-generated, False = human-written, None = the provider does
    #: not say. Guessing False would claim human-written captions we never
    #: verified, and Arabic auto-captions are the known weak point the brief
    #: calls out -- so the uncertainty is kept rather than flattened.
    is_generated: bool | None = True
    cost_usd: float = 0.0
    #: Seconds of audio actually billed/processed (ASR tiers); 0 for caption tiers.
    billed_audio_s: float = 0.0

    @property
    def text(self) -> str:
        return " ".join(s.text.strip() for s in self.segments if s.text.strip())

    @property
    def covered_s(self) -> float:
        return max((s.end for s in self.segments), default=0.0)

    def as_dict(self, include_segments: bool = True) -> dict:
        data = {
            "video_id": self.video_id,
            "language": self.language,
            "source": self.source.value,
            "provider": self.provider,
            "is_generated": self.is_generated,
            "provenance": (
                "unknown"
                if self.is_generated is None
                else "auto-generated"
                if self.is_generated
                else "manual"
            ),
            "segment_count": len(self.segments),
            "covered_s": round(self.covered_s, 2),
            "cost_usd": round(self.cost_usd, 6),
        }
        if include_segments:
            data["segments"] = [s.as_dict() for s in self.segments]
        return data


@dataclass
class TranscriptResult:
    """Everything one pipeline run produced, including the failed attempts."""

    metadata: VideoMetadata
    transcript: Transcript
    attempts: list[SourceAttempt] = field(default_factory=list)
    elapsed_s: float = 0.0
    cache_hit: bool = False
    #: None when summarisation was not requested, or when it failed. A summary
    #: failure must never discard the transcript -- that is the deliverable the
    #: brief treats as mandatory, and it has already been paid for.
    summary: Summary | None = None
    #: Why the summary is absent, when it is.
    summary_error: str | None = None

    @property
    def cost_usd(self) -> float:
        """Total run cost: the winning tier plus anything spent on failed tiers."""
        return sum(a.cost_usd for a in self.attempts)

    def as_dict(self, include_segments: bool = True, include_summary: bool = True) -> dict:
        return {
            "video": self.metadata.as_dict(),
            "transcript": self.transcript.as_dict(include_segments=include_segments),
            "attempts": [a.as_dict() for a in self.attempts],
            "elapsed_s": round(self.elapsed_s, 3),
            "cost_usd": round(self.cost_usd, 6),
            "cache_hit": self.cache_hit,
            # Excluded when caching the transcript: summaries are cached under
            # their own key, which includes the model and prompt fingerprint.
            "summary": self.summary.as_dict() if (self.summary and include_summary) else None,
            "summary_error": self.summary_error if include_summary else None,
        }


# --------------------------------------------------------------------------- #
# Non-speech filtering
# --------------------------------------------------------------------------- #

# Caption tracks mark non-speech audio with bracketed tags. Black-box testing of
# YouSumm showed a music-only video transcribed as "[Music]" repeated plus noise
# characters, which was then summarised anyway -- see
# docs/YouSumm_Observed_Behaviour.md section 5. We strip these tags before
# judging whether a video actually contains speech.
_NON_SPEECH_TAG = re.compile(
    r"[\[\(（]\s*(?:music|musik|música|applause|laughter|silence|inaudible|foreign|"
    r"sound effects?|background noise|no audio|موسيقى|تصفيق|ضحك|صمت|"
    r"[^\[\]\(\)（）]{0,30})\s*[\]\)）]",
    re.IGNORECASE,
)
_MUSIC_NOTE = re.compile(r"[♪♫♬♩]")


def strip_non_speech(text: str) -> str:
    """Remove bracketed sound tags and music glyphs, collapsing whitespace."""
    cleaned = _NON_SPEECH_TAG.sub(" ", text)
    cleaned = _MUSIC_NOTE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def speech_ratio(text: str) -> float:
    """Fraction of the text that survives non-speech filtering (0.0-1.0)."""
    raw = re.sub(r"\s+", "", text)
    if not raw:
        return 0.0
    return len(re.sub(r"\s+", "", strip_non_speech(text))) / len(raw)


# --------------------------------------------------------------------------- #
# Summarisation
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class KeyPoint:
    """One substantive moment, anchored to a timestamp in the transcript."""

    timestamp: str
    point: str

    def as_dict(self) -> dict:
        return {"timestamp": self.timestamp, "point": self.point}


@dataclass(frozen=True)
class QuestionAnswer:
    """A question a viewer would ask, answered only from the transcript.

    ``timestamps`` is empty exactly when the transcript does not answer the
    question -- an outcome the prompt treats as a valid, useful result rather
    than a failure to paper over.
    """

    question: str
    answer: str
    timestamps: list[str]

    @property
    def answered(self) -> bool:
        return bool(self.timestamps)

    def as_dict(self) -> dict:
        return {
            "question": self.question,
            "answer": self.answer,
            "timestamps": list(self.timestamps),
            "answered_from_transcript": self.answered,
        }


@dataclass
class Summary:
    """The summary stage's output, plus what it cost to produce."""

    language: str
    title: str
    summary: str
    key_points: list[KeyPoint]
    questions: list[QuestionAnswer]
    #: Non-empty when the model judged the transcript too thin to summarise well.
    coverage_note: str = ""
    provider: str = ""
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    elapsed_s: float = 0.0
    #: True when the transcript was clipped to fit the model's context window.
    transcript_truncated: bool = False
    #: Timestamp-verification result, filled by summarize.grounding.verify.
    #: Shipped with the result so a reader can see how well-sourced it is.
    grounding: dict = field(default_factory=dict)
    #: What verification took out, as ``{"point", "reason"}``, for the live
    #: view. Not persisted: ``grounding`` already records the counts.
    removed: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "language": self.language,
            "title": self.title,
            "summary": self.summary,
            "key_points": [k.as_dict() for k in self.key_points],
            "questions": [q.as_dict() for q in self.questions],
            "coverage_note": self.coverage_note,
            "provider": self.provider,
            "cost_usd": round(self.cost_usd, 6),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "elapsed_s": round(self.elapsed_s, 3),
            "transcript_truncated": self.transcript_truncated,
            "grounding": self.grounding,
        }
