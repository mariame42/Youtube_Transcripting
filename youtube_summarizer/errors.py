"""Error taxonomy for the pipeline.

The distinction that matters for the fallback chain is :class:`FatalVideoError`
versus :class:`SourceUnavailable`:

* ``SourceUnavailable`` means "this tier could not deliver, try the next one".
* ``FatalVideoError`` means "no tier will ever succeed, stop now" (private,
  removed, invalid, or genuinely speechless videos).

Collapsing the two is how summarisers end up fabricating summaries for videos
they never transcribed, so every source is required to pick one deliberately.
"""

from __future__ import annotations


class PipelineError(Exception):
    """Base class for every error this package raises."""


# --------------------------------------------------------------------------- #
# Fatal: abort the chain, never produce a summary
# --------------------------------------------------------------------------- #


class FatalVideoError(PipelineError):
    """The video can never be transcribed. Do not try further sources."""

    #: Stable machine-readable code, surfaced to API clients and the CLI.
    code = "fatal"


class InvalidYouTubeURL(FatalVideoError):
    code = "invalid_url"


class VideoPrivate(FatalVideoError):
    code = "video_private"


class VideoRemoved(FatalVideoError):
    code = "video_removed"


class VideoAgeRestricted(FatalVideoError):
    code = "video_age_restricted"


class VideoRegionBlocked(FatalVideoError):
    code = "video_region_blocked"


class VideoIsLive(FatalVideoError):
    """Live or upcoming stream: there is no final transcript to fetch."""

    code = "video_is_live"


class NoSpeechDetected(FatalVideoError):
    """Audio exists but carries no usable speech (music, ambience, silence).

    Raised instead of returning a near-empty transcript, so that the summary
    stage is never handed material it would have to invent content from.
    """

    code = "no_speech"


# --------------------------------------------------------------------------- #
# Recoverable: the chain moves on to the next tier
# --------------------------------------------------------------------------- #


class SourceUnavailable(PipelineError):
    """This source failed, but another source might still succeed."""

    code = "source_unavailable"


class CaptionsUnavailable(SourceUnavailable):
    """No caption track exists, or YouTube refused to serve it."""

    code = "captions_unavailable"


class BlockedByYouTube(SourceUnavailable):
    """YouTube answered the bot check instead of the data (datacenter IP)."""

    code = "blocked_by_youtube"


class ProviderError(SourceUnavailable):
    """A third-party API returned an error or an unusable payload."""

    code = "provider_error"


class ProviderQuotaExceeded(ProviderError):
    code = "provider_quota_exceeded"


class AudioAcquisitionFailed(SourceUnavailable):
    """The audio stream could not be downloaded."""

    code = "audio_acquisition_failed"


class TranscriptionFailed(SourceUnavailable):
    """The ASR backend errored out."""

    code = "transcription_failed"


# --------------------------------------------------------------------------- #
# Operator-facing
# --------------------------------------------------------------------------- #


class ConfigurationError(PipelineError):
    """A source was asked to run without the credentials or settings it needs."""

    code = "configuration_error"


class DependencyMissing(ConfigurationError):
    """A required external binary or optional package is not installed."""

    code = "dependency_missing"


class AllSourcesFailed(PipelineError):
    """Every configured tier was attempted and none produced a transcript."""

    code = "all_sources_failed"

    def __init__(self, video_id: str, attempts: list) -> None:
        self.video_id = video_id
        self.attempts = attempts
        detail = "; ".join(f"{a.source}: {a.detail or a.outcome}" for a in attempts)
        super().__init__(f"No transcript source succeeded for {video_id} ({detail})")
