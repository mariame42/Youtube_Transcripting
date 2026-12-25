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

import errno
import logging
import time
from collections.abc import Callable, Iterable

import requests

from .cache import Cache
from .config import Config
from .errors import (
    AllSourcesFailed,
    ConfigurationError,
    FatalVideoError,
    NetworkUnavailable,
    NoSpeechDetected,
    PipelineError,
    SourceUnavailable,
    YouTubeBlocked,
)
from .models import (
    AttemptOutcome,
    Segment,
    SourceAttempt,
    TextSource,
    Transcript,
    TranscriptResult,
    VideoMetadata,
    speech_ratio,
    strip_non_speech,
)
from .sources import TranscriptSourceBase, build_chain
from .summarize import build_summarizer
from .summarize.prompts import build_system_prompt
from .youtube import extract_video_id, probe_video

logger = logging.getLogger(__name__)

#: ``on_event(kind, data)``: how a streaming caller hears about progress.
EventCallback = Callable[[str, dict], None]

#: errnos that mean "there is no route to the internet", as opposed to the many
#: other things an OSError can be. Catching bare OSError here would misreport a
#: missing ffmpeg binary (FileNotFoundError) or a full disk as a network outage.
_NETWORK_ERRNOS = frozenset(
    {
        errno.ENETUNREACH,
        errno.ENETDOWN,
        errno.EHOSTUNREACH,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.ETIMEDOUT,
    }
)


def _is_network_error(exc: BaseException) -> bool:
    """Whether ``exc`` means the host cannot reach the network at all."""
    if isinstance(exc, requests.exceptions.ConnectionError | requests.exceptions.Timeout):
        return True
    if isinstance(exc, OSError) and exc.errno in _NETWORK_ERRNOS:
        return True
    # urllib3/requests nest the original socket error in __cause__.
    cause = exc.__cause__
    return cause is not None and cause is not exc and _is_network_error(cause)


class TranscriptPipeline:
    """Resolves a YouTube URL to a transcript using the configured chain."""

    def __init__(
        self,
        config: Config | None = None,
        sources: Iterable[TranscriptSourceBase] | None = None,
    ) -> None:
        self.config = config or Config.from_env()
        self.sources = list(sources) if sources is not None else build_chain(self.config)
        self._on_event: EventCallback | None = None
        self.cache = Cache(
            self.config.cache.directory,
            enabled=self.config.cache.enabled,
            ttl_days=self.config.cache.ttl_days,
            negative_ttl_days=self.config.cache.negative_ttl_days,
        )

    # ----------------------------------------------------------------- #

    def run(
        self,
        url_or_id: str,
        target_language: str | None = None,
        summarize: bool = False,
        use_cache: bool = True,
        on_event: EventCallback | None = None,
    ) -> TranscriptResult:
        """Fetch a transcript for ``url_or_id``, optionally summarising it.

        :param url_or_id: any YouTube URL form, or a bare 11-character video id.
        :param target_language: ``en`` or ``ar``; the language the caller wants
            output in. Used to pick the best caption track, passed to the ASR
            tier as a spoken-language hint, and used as the summary's output
            language -- which is where translation actually happens.
        :param summarize: also generate summary, key points and Q&A. Off by
            default so transcript-only runs cost nothing extra and stay fast.
        :param use_cache: read from the cache. Writes happen regardless, so
            ``False`` refreshes a stale entry rather than bypassing the cache.
        :param on_event: called with ``(kind, data)`` as segments arrive and
            stages finish, for callers that show progress live.
        :returns: the transcript plus the full attempt log, timing and cost.
        :raises FatalVideoError: the video can never be transcribed.
        :raises AllSourcesFailed: every tier was tried and none succeeded.
        """
        self._on_event = on_event
        try:
            return self._run(url_or_id, target_language, summarize, use_cache)
        finally:
            self._on_event = None

    def _run(
        self,
        url_or_id: str,
        target_language: str | None,
        summarize: bool,
        use_cache: bool,
    ) -> TranscriptResult:
        started = time.monotonic()
        language = (target_language or self.config.default_language).lower()
        video_id = extract_video_id(url_or_id)

        logger.info("Processing %s (target language: %s)", video_id, language)

        # A hit returns in milliseconds and costs nothing. A cached fatal
        # verdict raises from here, so a known-private video fails instantly
        # instead of walking the whole chain again.
        if use_cache:
            cached = self.cache.get_transcript(video_id, language)
            if cached is not None:
                for segment in cached.transcript.segments:
                    self._emit_segment(segment)
                self._emit_transcript_done(cached, cache_hit=True)
                if summarize:
                    if cached.summary is None:
                        self.add_summary(cached, language, use_cache=use_cache)
                    else:
                        self._emit("summary_start", model=cached.summary.provider)
                        self._emit("summary_done", summary=cached.summary.as_dict(), removed=[])
                cached.elapsed_s = time.monotonic() - started
                return cached

        metadata = VideoMetadata(video_id=video_id)
        attempts: list[SourceAttempt] = []

        try:
            result = self._walk_chain(video_id, metadata, language, attempts, started)
        except PipelineError as exc:
            # Attach the chain to whatever is propagating, so callers can report
            # which tiers ran even when the outcome was fatal.
            exc.attempts = attempts
            # Only durable facts about the video are remembered; a bot gate or
            # an outage describes this host, and caching it would turn a
            # transient failure into a permanent wrong answer.
            self.cache.put_failure(video_id, language, exc)
            raise

        self.cache.put_transcript(result, language)
        self._emit_transcript_done(result, cache_hit=False)
        if summarize:
            self.add_summary(result, language, use_cache=use_cache)
        return result

    # ----------------------------------------------------------------- #
    # Live events

    def _emit(self, kind: str, **data) -> None:
        """Send one event to the streaming caller. A broken listener never
        breaks the run: the transcript matters more than the live view."""
        if self._on_event is None:
            return
        try:
            self._on_event(kind, data)
        except Exception:  # noqa: BLE001
            logger.exception("Event listener failed on %s", kind)

    def _emit_segment(self, segment: Segment) -> None:
        self._emit(
            "segment",
            start=round(segment.start, 3),
            timestamp=segment.timestamp,
            text=segment.text,
        )

    def _emit_transcript_done(self, result: TranscriptResult, cache_hit: bool) -> None:
        # The final segments replace what was streamed: overlap trimming and
        # sorting can make the authoritative list differ from the live one.
        self._emit(
            "transcript_done",
            source=result.transcript.source.value,
            provider=result.transcript.provider,
            language=result.transcript.language,
            cache_hit=cache_hit,
            segments=[s.as_dict() for s in result.transcript.segments],
        )

    def add_summary(
        self,
        result: TranscriptResult,
        target_language: str,
        use_cache: bool = True,
        on_event: EventCallback | None = None,
    ) -> TranscriptResult:
        """Attach a summary to ``result``, in place, degrading rather than raising.

        A summary failure leaves the transcript intact and records why in
        ``summary_error``. The transcript is the mandatory deliverable and has
        already been paid for -- losing it because a second, optional stage
        failed would be the wrong trade.
        """
        if on_event is None:
            return self._add_summary(result, target_language, use_cache)
        previous, self._on_event = self._on_event, on_event
        try:
            return self._add_summary(result, target_language, use_cache)
        finally:
            self._on_event = previous

    def _add_summary(
        self,
        result: TranscriptResult,
        target_language: str,
        use_cache: bool,
    ) -> TranscriptResult:
        summarizer = build_summarizer(self.config)
        if not summarizer.available:
            result.summary_error = summarizer.unavailable_reason
            logger.info("Skipping summary: %s", result.summary_error)
            self._emit("summary_failed", reason=result.summary_error)
            return result

        # The summary key includes a fingerprint of the model and the prompt, so
        # editing prompts.py or switching models invalidates it rather than
        # silently serving output generated by the old instructions.
        model = self.config.summary.models[0] if self.config.summary.models else "unknown"
        prompt = build_system_prompt(target_language)
        video_id = result.metadata.video_id

        if use_cache:
            cached = self.cache.get_summary(video_id, target_language, model, prompt)
            if cached is not None:
                result.summary = cached
                self._emit("summary_start", model=cached.provider, cache_hit=True)
                self._emit("summary_done", summary=cached.as_dict(), removed=[])
                return result

        started = time.monotonic()
        logger.info("Summarising with %s", model)
        self._emit("summary_start", model=model, cache_hit=False)
        try:
            if self._on_event is not None:
                result.summary = summarizer.summarize(
                    result.transcript.segments,
                    target_language,
                    metadata=result.metadata,
                    source_language=result.transcript.language,
                    on_event=self._emit_raw,
                )
            else:
                result.summary = summarizer.summarize(
                    result.transcript.segments,
                    target_language,
                    metadata=result.metadata,
                    source_language=result.transcript.language,
                )
        except PipelineError as exc:
            result.summary_error = str(exc)
            logger.warning("Summary failed, keeping the transcript: %s", exc)
            self._emit("summary_failed", reason=result.summary_error)
        except Exception as exc:  # noqa: BLE001 - an optional stage must not
            # take down a completed transcript run.
            logger.exception("Summary raised an unexpected error")
            result.summary_error = f"{type(exc).__name__}: {exc}"
            self._emit("summary_failed", reason=result.summary_error)
        else:
            result.elapsed_s += time.monotonic() - started
            if result.summary is not None:
                self.cache.put_summary(video_id, target_language, model, prompt, result.summary)
                self._emit(
                    "summary_done",
                    summary=result.summary.as_dict(),
                    removed=list(result.summary.removed),
                )
        return result

    def _emit_raw(self, kind: str, data: dict) -> None:
        self._emit(kind, **data)

    def _walk_chain(
        self,
        video_id: str,
        metadata: VideoMetadata,
        language: str,
        attempts: list[SourceAttempt],
        started: float,
    ) -> TranscriptResult:
        """Walk the tiers in order. Split out so :meth:`run` can annotate errors."""
        youtube_blocked = False

        for source in self.sources:
            # Once the bot gate has refused us, every other tier that contacts
            # YouTube from this host gets the same answer. Skipping them turns
            # four identical walls of text into one actionable verdict, and
            # stops the futile requests that deepen the block.
            if youtube_blocked and source.reaches_youtube_directly:
                logger.info("Skipping %s: YouTube is blocking this host", source.name)
                attempts.append(
                    SourceAttempt(
                        source=source.name,
                        outcome=AttemptOutcome.SKIPPED,
                        error_code="blocked_by_youtube",
                        detail=(
                            "Skipped: YouTube is blocking this host, so this tier "
                            "would be refused the same way"
                        ),
                    )
                )
                continue

            # The ASR tier needs a duration to chunk and price the run, so the
            # metadata probe is deferred until something actually asks for it.
            # Tiers 1 and 2 do not need it, and skipping it keeps the common
            # path at one network round trip instead of two.
            if source.kind is TextSource.SPEECH_RECOGNITION and metadata.duration_s is None:
                metadata = self._probe(metadata, attempts)

            attempt, transcript = self._try_source(source, metadata, language)
            attempts.append(attempt)
            if attempt.error_code == "blocked_by_youtube":
                youtube_blocked = True

            if transcript is not None:
                try:
                    transcript = self._verify_speech(transcript)
                except NoSpeechDetected as exc:
                    self._emit("transcript_rejected", source=source.name, reason=str(exc))
                    raise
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

        # A gated host and a video with no transcript anywhere look identical in
        # an `all_sources_failed`, but they need completely different responses.
        if youtube_blocked and not any(
            a.outcome is AttemptOutcome.FAILED and a.error_code != "blocked_by_youtube"
            for a in attempts
        ):
            raise YouTubeBlocked(video_id, attempts)

        raise AllSourcesFailed(video_id, attempts)

    # ----------------------------------------------------------------- #

    def _try_source(
        self,
        source: TranscriptSourceBase,
        metadata: VideoMetadata,
        language: str,
    ) -> tuple[SourceAttempt, Transcript | None]:
        """Run one tier, converting whatever happens into an attempt record."""
        emitted = 0

        def on_segment(segment: Segment) -> None:
            nonlocal emitted
            emitted += 1
            self._emit_segment(segment)

        source.on_segment = on_segment if self._on_event is not None else None
        try:
            attempt, transcript = self._try_source_inner(source, metadata, language)
        finally:
            source.on_segment = None

        if transcript is None and emitted:
            # Part of a transcript is already on screen; say why it stopped
            # before the next tier starts streaming underneath it.
            self._emit(
                "transcript_reset",
                source=source.name,
                reason=attempt.detail or "This method stopped partway",
            )
        elif transcript is not None and not emitted:
            for segment in transcript.segments:
                self._emit_segment(segment)
        return attempt, transcript

    def _try_source_inner(
        self,
        source: TranscriptSourceBase,
        metadata: VideoMetadata,
        language: str,
    ) -> tuple[SourceAttempt, Transcript | None]:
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
        logger.info("Trying %s", source.name)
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
        except NetworkUnavailable:
            raise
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
            if _is_network_error(exc):
                # No network means every later tier fails the same way in
                # milliseconds, and the run would end as "no source succeeded"
                # -- indistinguishable from a video that genuinely has no
                # transcript. Abort and say which it was.
                logger.error("%s could not reach the network: %s", source.name, exc)
                raise NetworkUnavailable(
                    f"The network is unreachable, so {source.name} could not be "
                    f"attempted. This says nothing about the video; re-run when "
                    f"connectivity is restored."
                ) from exc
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

        has_letters = any(ch.isalpha() for ch in speech)
        if not has_letters or ratio < self.config.min_speech_ratio:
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
    summarize: bool = False,
    use_cache: bool = True,
) -> TranscriptResult:
    """Convenience wrapper: build a pipeline from the environment and run it."""
    return TranscriptPipeline(config=config).run(
        url_or_id, target_language, summarize=summarize, use_cache=use_cache
    )
