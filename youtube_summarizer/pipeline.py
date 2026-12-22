"""The automatic fallback chain.

One entry point, :meth:`TranscriptPipeline.run`, which walks the tiers in order
and returns the first transcript it can stand behind.

The three rules that define the chain's behaviour:

1. **A recoverable failure advances; a fatal one stops.** A tier that raises
   :class:`~youtube_summarizer.errors.SourceUnavailable` hands over to the next
   tier. A tier that raises :class:`~youtube_summarizer.errors.FatalVideoError`
   -- private, removed, age-restricted, region-blocked, live, or genuinely
   speechless -- aborts the whole run immediately. Trying speech recognition on
   a deleted video wastes minutes to learn what tier 1 already knew.

2. **Every attempt is recorded.** Success, skip, failure and abort all land in
   the attempt log that ships with the result, with elapsed time and cost. This
   is what makes "two fallback mechanisms that switch automatically" verifiable
   after the fact rather than a claim.

3. **A transcript with no real speech is not a transcript.** Before returning,
   the winning transcript is checked against ``[Music]``-style non-speech
   filtering. Below the configured speech threshold the run fails with
   ``no_speech`` instead of handing an empty shell to the summary stage.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable

from .config import Config
from .errors import (
    AllSourcesFailed,
    ConfigurationError,
    FatalVideoError,
    NoSpeechDetected,
    PipelineError,
    SourceUnavailable,
)
from .models import (
    AttemptOutcome,
    SourceAttempt,
    TextSource,
    Transcript,
    TranscriptResult,
    VideoMetadata,
    speech_ratio,
    strip_non_speech,
)
from .sources import TranscriptSourceBase, build_chain
from .youtube import extract_video_id, probe_video

logger = logging.getLogger(__name__)


class TranscriptPipeline:
    """Resolves a YouTube URL to a transcript using the configured chain."""

    def __init__(
        self,
        config: Config | None = None,
        sources: Iterable[TranscriptSourceBase] | None = None,
    ) -> None:
        self.config = config or Config.from_env()
        self.sources = list(sources) if sources is not None else build_chain(self.config)

    # ----------------------------------------------------------------- #

    def run(self, url_or_id: str, target_language: str | None = None) -> TranscriptResult:
        """Fetch a transcript for ``url_or_id``.

        :param url_or_id: any YouTube URL form, or a bare 11-character video id.
        :param target_language: ``en`` or ``ar``; the language the caller wants
            output in. Used to pick the best caption track, and passed to the
            ASR tier as a spoken-language hint. Translation happens downstream.
        :returns: the transcript plus the full attempt log, timing and cost.
        :raises FatalVideoError: the video can never be transcribed.
        :raises AllSourcesFailed: every tier was tried and none succeeded.
        """
        started = time.monotonic()
        language = (target_language or self.config.default_language).lower()
        video_id = extract_video_id(url_or_id)

        logger.info("Processing %s (target language: %s)", video_id, language)

        metadata = VideoMetadata(video_id=video_id)
        attempts: list[SourceAttempt] = []

        for source in self.sources:
            # The ASR tier needs a duration to chunk and price the run, so the
            # metadata probe is deferred until something actually asks for it.
            # Tiers 1 and 2 do not need it, and skipping it keeps the common
            # path at one network round trip instead of two.
            if source.kind is TextSource.SPEECH_RECOGNITION and metadata.duration_s is None:
                metadata = self._probe(metadata, attempts)

            attempt, transcript = self._try_source(source, metadata, language)
            attempts.append(attempt)

            if transcript is not None:
                transcript = self._verify_speech(transcript)
                elapsed = time.monotonic() - started
                logger.info(
                    "%s resolved via %s in %.1fs ($%.5f)",
                    video_id,
                    transcript.provider,
                    elapsed,
                    sum(a.cost_usd for a in attempts),
                )
                return TranscriptResult(
                    metadata=metadata,
                    transcript=transcript,
                    attempts=attempts,
                    elapsed_s=elapsed,
                )

            if attempt.outcome is AttemptOutcome.FATAL:
                raise self._fatal_from(attempt)

        raise AllSourcesFailed(video_id, attempts)

    # ----------------------------------------------------------------- #

    def _try_source(
        self,
        source: TranscriptSourceBase,
        metadata: VideoMetadata,
        language: str,
    ) -> tuple[SourceAttempt, Transcript | None]:
        """Run one tier, converting whatever happens into an attempt record."""
        if not source.available:
            logger.info("Skipping %s: %s", source.name, source.unavailable_reason)
            return (
                SourceAttempt(
                    source=source.name,
                    outcome=AttemptOutcome.SKIPPED,
                    detail=source.unavailable_reason,
                ),
                None,
            )

        started = time.monotonic()
        try:
            transcript = source.fetch(metadata, language)
        except FatalVideoError as exc:
            logger.warning("%s reported a fatal condition: %s", source.name, exc)
            return (
                SourceAttempt(
                    source=source.name,
                    outcome=AttemptOutcome.FATAL,
                    elapsed_s=time.monotonic() - started,
                    error_code=getattr(exc, "code", "fatal"),
                    detail=str(exc),
                ),
                None,
            )
        except (SourceUnavailable, ConfigurationError) as exc:
            logger.info("%s did not deliver: %s", source.name, exc)
            return (
                SourceAttempt(
                    source=source.name,
                    outcome=AttemptOutcome.FAILED,
                    elapsed_s=time.monotonic() - started,
                    error_code=getattr(exc, "code", "source_unavailable"),
                    detail=str(exc),
                ),
                None,
            )
        except Exception as exc:  # noqa: BLE001 - a bug in one tier must not
            # take down the chain; log it loudly and let the next tier try.
            logger.exception("%s raised an unexpected error", source.name)
            return (
                SourceAttempt(
                    source=source.name,
                    outcome=AttemptOutcome.FAILED,
                    elapsed_s=time.monotonic() - started,
                    error_code="unexpected_error",
                    detail=f"{type(exc).__name__}: {exc}",
                ),
                None,
            )

        return (
            SourceAttempt(
                source=source.name,
                outcome=AttemptOutcome.SUCCESS,
                elapsed_s=time.monotonic() - started,
                cost_usd=transcript.cost_usd,
                detail=f"{len(transcript.segments)} segments in {transcript.language}",
            ),
            transcript,
        )

    def _probe(self, metadata: VideoMetadata, attempts: list[SourceAttempt]) -> VideoMetadata:
        """Resolve video metadata, recording the probe as its own attempt step.

        A fatal verdict here propagates: if YouTube says the video is private,
        there is nothing left to try.
        """
        started = time.monotonic()
        try:
            probed = probe_video(metadata.video_id, self.config.audio)
        except FatalVideoError as exc:
            attempts.append(
                SourceAttempt(
                    source="metadata_probe",
                    outcome=AttemptOutcome.FATAL,
                    elapsed_s=time.monotonic() - started,
                    error_code=getattr(exc, "code", "fatal"),
                    detail=str(exc),
                )
            )
            raise
        except Exception as exc:  # noqa: BLE001 - the probe is best-effort
            logger.info("Metadata probe failed (%s); continuing", exc)
            return metadata

        # Keep anything the probe could not determine.
        return VideoMetadata(
            video_id=metadata.video_id,
            title=probed.title or metadata.title,
            channel=probed.channel or metadata.channel,
            duration_s=probed.duration_s or metadata.duration_s,
            is_live=probed.is_live,
            language_hint=probed.language_hint or metadata.language_hint,
        )

    def _verify_speech(self, transcript: Transcript) -> Transcript:
        """Reject transcripts that are mostly sound tags rather than speech.

        Black-box testing of YouSumm showed a music-only video coming back as
        repeated ``[Music]`` tags and stray characters, which it then summarised
        regardless (docs/YouSumm_Observed_Behaviour.md, section 5). The brief
        explicitly forbids that, so the check is enforced here, once, where
        every tier passes through.
        """
        text = transcript.text
        speech = strip_non_speech(text)
        ratio = speech_ratio(text)

        if len(speech) < self.config.min_speech_chars or ratio < self.config.min_speech_ratio:
            raise NoSpeechDetected(
                f"This video contains no usable speech: only {len(speech)} characters "
                f"of speech remain after filtering non-speech audio markers "
                f"({ratio:.0%} of the transcript). No summary will be generated."
            )
        return transcript

    @staticmethod
    def _fatal_from(attempt: SourceAttempt) -> PipelineError:
        """Rebuild a fatal error from its attempt record, for the final raise."""
        error = FatalVideoError(attempt.detail or "The video cannot be transcribed")
        error.code = attempt.error_code or "fatal"  # type: ignore[attr-defined]
        return error


def fetch_transcript(
    url_or_id: str,
    target_language: str | None = None,
    config: Config | None = None,
) -> TranscriptResult:
    """Convenience wrapper: build a pipeline from the environment and run it."""
    return TranscriptPipeline(config=config).run(url_or_id, target_language)
