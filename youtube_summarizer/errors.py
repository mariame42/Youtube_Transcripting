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
    """Base class for every error this package raises.

    Carries ``attempts``: the fallback chain as it stood when the error was
    raised. Without it a fatal verdict arrives with no record of which tiers
    ran, which is exactly the information a test report needs.
    """

    #: Populated by the pipeline on the way out; empty when raised standalone.
    attempts: list = []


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


class ASRKeyRejected(TranscriptionFailed):
    """The speech-to-text provider refused the API key.

    Every later chunk would be refused the same way, so the chunk loop stops
    on this instead of paying the upload again for each one.
    """

    code = "asr_key_rejected"


# --------------------------------------------------------------------------- #
# Operator-facing
# --------------------------------------------------------------------------- #


class NetworkUnavailable(PipelineError):
    """The network itself is unreachable.

    Deliberately *not* a :class:`SourceUnavailable`: with no network, every
    remaining tier will fail in milliseconds for the same reason, and the run
    would end as ``all_sources_failed`` -- which reads identically to "this
    video has no transcript anywhere". A test report built from that cannot
    tell an outage from a finding, so this aborts the chain and says so.
    """

    code = "network_unavailable"


class SummarizationFailed(PipelineError):
    """The summary stage could not produce usable output.

    Separate from the transcript errors on purpose: the transcript is the
    deliverable the brief treats as mandatory, so a summary failure should
    degrade the run to transcript-only rather than discard work already paid for.
    """

    code = "summarization_failed"


class ConfigurationError(PipelineError):
    """A source was asked to run without the credentials or settings it needs."""

    code = "configuration_error"


class DependencyMissing(ConfigurationError):
    """A required external binary or optional package is not installed."""

    code = "dependency_missing"


class YouTubeBlocked(PipelineError):
    """Every tier that talks to YouTube directly was refused by the bot gate.

    Distinct from :class:`AllSourcesFailed`, which means "no source has a
    transcript for this video". This means "this host cannot currently reach
    YouTube at all", which says nothing about the video and has a completely
    different remedy -- so reporting it as ``all_sources_failed`` would send
    the reader looking for a problem with the video.
    """

    code = "youtube_blocked"

    REMEDIES = (
        "Fixes, cheapest first:\n"
        "  1. Set SUPADATA_API_KEY or TRANSCRIPTYT_API_KEY so a hosted "
        "provider can fetch captions when this computer is blocked.\n"
        "  2. Change egress IP -- a phone hotspot is enough to confirm the "
        "block is IP-level.\n"
        "  3. Set WEBSHARE_PROXY_USERNAME/PASSWORD (residential) to restore "
        "direct access, which is the only option that also fixes tier 1.\n"
        "Note: cookies do not help tier 1 -- youtube-transcript-api has cookie "
        "auth disabled in its own source."
    )

    def __init__(self, video_id: str, attempts: list) -> None:
        self.video_id = video_id
        self.attempts = attempts
        blocked = [a.source for a in attempts if a.error_code == "blocked_by_youtube"]
        super().__init__(
            f"YouTube is blocking this host, so no tier that contacts it directly "
            f"could run ({', '.join(blocked) or 'all direct tiers'}). This is an "
            f"IP problem, not a problem with video {video_id}.\n\n{self.REMEDIES}"
        )


class AllSourcesFailed(PipelineError):
    """Every configured tier was attempted and none produced a transcript."""

    code = "all_sources_failed"

    def __init__(self, video_id: str, attempts: list) -> None:
        self.video_id = video_id
        self.attempts = attempts
        detail = "; ".join(f"{a.source}: {a.detail or a.outcome}" for a in attempts)
        super().__init__(f"No transcript source succeeded for {video_id} ({detail})")
