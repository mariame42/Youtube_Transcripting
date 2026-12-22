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
    is_generated: bool = True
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

    @property
    def cost_usd(self) -> float:
        """Total run cost: the winning tier plus anything spent on failed tiers."""
        return sum(a.cost_usd for a in self.attempts)

    def as_dict(self, include_segments: bool = True) -> dict:
        return {
            "video": self.metadata.as_dict(),
            "transcript": self.transcript.as_dict(include_segments=include_segments),
            "attempts": [a.as_dict() for a in self.attempts],
            "elapsed_s": round(self.elapsed_s, 3),
            "cost_usd": round(self.cost_usd, 6),
            "cache_hit": self.cache_hit,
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
