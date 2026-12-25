"""Tier 3: transcribe the audio ourselves.

The last resort, and the only tier that works for a video with no caption track
anywhere -- which is the case the whole assignment hinges on. It is also the
slowest and the only one with a meaningful per-video cost, so it runs last.

Flow: download audio-only -> normalise to 16 kHz mono FLAC -> split into
overlapping chunks -> transcribe each chunk -> stitch the results back onto the
original timeline.

Two layers of fallback live here, not one:

* across backends -- try each configured ASR provider in turn until one is
  both available and working (Arabic gets a different preference order);
* within a backend -- a chunk that fails is retried, and if it still fails the
  run continues with a gap rather than throwing away 89 good minutes. A run is
  only failed outright if too much of the audio is missing to summarise
  honestly.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from pathlib import Path

from ..asr import ASRBackend, build_backend
from ..audio import AudioChunk, download_audio, split_audio
from ..errors import (
    ASRKeyRejected,
    AudioAcquisitionFailed,
    ConfigurationError,
    DependencyMissing,
    NoSpeechDetected,
    TranscriptionFailed,
)
from ..models import Segment, TextSource, Transcript, VideoMetadata
from .base import TranscriptSourceBase

logger = logging.getLogger(__name__)

#: If fewer than this fraction of chunks succeed, the transcript has too many
#: holes to summarise responsibly and the run fails instead.
MIN_CHUNK_SUCCESS_RATIO = 0.7


class SpeechRecognitionSource(TranscriptSourceBase):
    name = "speech_recognition"
    kind = TextSource.SPEECH_RECOGNITION

    @property
    def available(self) -> bool:
        if not self.config.asr.enabled:
            return False
        return any(self._candidate_backends(None))

    @property
    def unavailable_reason(self) -> str:
        if not self.config.asr.enabled:
            return "Disabled via ENABLE_SPEECH_RECOGNITION"
        configured = ", ".join(self.config.asr.backends_for(None))
        return f"No ASR backend is usable (tried: {configured})"

    def _candidate_backends(self, language: str | None) -> list[ASRBackend]:
        """Configured backends for ``language`` that are actually usable."""
        usable: list[ASRBackend] = []
        for backend_id in self.config.asr.backends_for(language):
            try:
                backend = build_backend(backend_id, self.config.asr, self.config.audio)
            except ConfigurationError as exc:
                logger.warning("Skipping ASR backend %s: %s", backend_id, exc)
                continue
            if backend.available:
                usable.append(backend)
            else:
                logger.debug(
                    "ASR backend %s is unusable: %s", backend_id, backend.unavailable_reason
                )
        return usable

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        # The spoken language is what the ASR model needs, and it is not the same
        # thing as the requested output language. Use the probe's hint when we
        # have one and only treat the target as a hint when we do not.
        spoken_hint = metadata.language_hint or target_language
        backends = self._candidate_backends(spoken_hint)
        if not backends:
            raise ConfigurationError(self.unavailable_reason)

        work_dir = self._work_dir(metadata.video_id)
        owns_work_dir = self.config.work_dir is None
        try:
            audio = download_audio(metadata.video_id, work_dir, self.config.audio)

            limit = self.config.audio.max_audio_seconds
            if audio.duration_s > limit:
                raise AudioAcquisitionFailed(
                    f"Audio is {audio.duration_s / 3600:.1f} h, over the "
                    f"MAX_AUDIO_SECONDS guard of {limit / 3600:.1f} h. Raise it "
                    f"deliberately if this cost is acceptable."
                )

            chunks = split_audio(audio, work_dir, self.config.audio)

            last_error: Exception | None = None
            for backend in backends:
                try:
                    return self._transcribe_with(
                        backend, chunks, metadata, audio.duration_s, spoken_hint
                    )
                except (TranscriptionFailed, DependencyMissing) as exc:
                    logger.warning(
                        "ASR backend %s failed for %s: %s",
                        backend.backend_id,
                        metadata.video_id,
                        exc,
                    )
                    last_error = exc
                    continue

            raise TranscriptionFailed(
                f"Every ASR backend failed for {metadata.video_id}: {last_error}"
            )
        finally:
            if owns_work_dir:
                shutil.rmtree(work_dir, ignore_errors=True)

    # ----------------------------------------------------------------- #

    def _work_dir(self, video_id: str) -> Path:
        """Scratch space for the download and its chunks.

        A configured ``WORK_DIR`` is kept (useful when debugging or re-running
        the same video); the default temp directory is deleted after the run so
        a day of 500 videos does not quietly fill the disk.
        """
        if self.config.work_dir:
            path = self.config.work_dir / video_id
            path.mkdir(parents=True, exist_ok=True)
            return path
        return Path(tempfile.mkdtemp(prefix=f"yts-{video_id}-"))

    def _transcribe_with(
        self,
        backend: ASRBackend,
        chunks: list[AudioChunk],
        metadata: VideoMetadata,
        duration_s: float,
        language_hint: str | None,
    ) -> Transcript:
        segments: list[Segment] = []
        detected_language: str | None = None
        total_cost = 0.0
        #: Chunks the backend processed without erroring.
        succeeded = 0
        #: Of those, how many actually contained speech. The difference between
        #: the two is what separates "the provider is broken" from "this video
        #: has no speech in it".
        with_content = 0
        chunk_error: TranscriptionFailed | None = None

        logger.info(
            "Transcribing %s with %s (%d chunk%s)",
            metadata.video_id,
            backend.backend_id,
            len(chunks),
            "" if len(chunks) == 1 else "s",
        )

        for chunk in chunks:
            started = time.monotonic()
            streamed = 0

            def on_chunk_segment(segment: Segment, chunk: AudioChunk = chunk) -> None:
                nonlocal streamed
                placed = _place_on_timeline([segment], chunk)
                streamed += 1
                self.emit_segments(placed)

            backend.on_segment = on_chunk_segment if self.on_segment is not None else None
            try:
                result = backend.transcribe(
                    chunk.path,
                    _iso639_1(language_hint),
                    chunk.duration_s,
                )
            except ASRKeyRejected:
                raise
            except TranscriptionFailed as exc:
                # One bad chunk should not cost us the rest of the video. Record
                # the gap and move on; the ratio check below decides whether the
                # result is still usable.
                chunk_error = exc
                logger.warning(
                    "Chunk %d/%d of %s failed: %s",
                    chunk.index + 1,
                    len(chunks),
                    metadata.video_id,
                    exc,
                )
                continue
            finally:
                backend.on_segment = None

            succeeded += 1
            total_cost += result.cost_usd
            if result.segments:
                with_content += 1
                detected_language = detected_language or result.language
            placed = _place_on_timeline(result.segments, chunk)
            segments.extend(placed)
            if not streamed:
                # Hosted backends return a whole chunk at once.
                self.emit_segments(placed)

            logger.debug(
                "Chunk %d/%d done in %.1fs (%d segments)",
                chunk.index + 1,
                len(chunks),
                time.monotonic() - started,
                len(result.segments),
            )

        if not succeeded:
            raise TranscriptionFailed(
                f"{backend.backend_id} failed on every chunk of {metadata.video_id}: {chunk_error}"
            )

        if not with_content:
            # Every chunk was processed successfully and every one came back
            # empty. That is a property of the audio, not of the backend, so
            # trying another model would only cost time and money to reach the
            # same answer -- and the brief requires this to be an error rather
            # than an empty transcript handed to the summary stage.
            raise NoSpeechDetected(
                f"No speech was detected anywhere in this video "
                f"({backend.backend_id} processed all {len(chunks)} "
                f"chunk{'' if len(chunks) == 1 else 's'} and found none). "
                f"No summary will be generated."
            )

        ratio = succeeded / len(chunks)
        if ratio < MIN_CHUNK_SUCCESS_RATIO:
            raise TranscriptionFailed(
                f"Only {succeeded}/{len(chunks)} chunks transcribed "
                f"({ratio:.0%}); the transcript has too many gaps to use."
            )
        if ratio < 1.0:
            logger.warning(
                "%s transcribed with %d/%d chunks; the transcript has gaps",
                metadata.video_id,
                succeeded,
                len(chunks),
            )

        segments.sort(key=lambda s: s.start)
        return Transcript(
            video_id=metadata.video_id,
            segments=segments,
            language=detected_language or language_hint or "und",
            source=self.kind,
            provider=backend.backend_id,
            is_generated=True,
            cost_usd=total_cost,
            billed_audio_s=duration_s,
        )


def _place_on_timeline(segments: list[Segment], chunk: AudioChunk) -> list[Segment]:
    """Shift a chunk's segments to absolute time and drop the overlap duplicates.

    Each chunk's audio starts at ``chunk.start_s``, so timings are offset by
    that much. Segments whose midpoint falls outside ``[keep_from_s,
    keep_until_s)`` belong to a neighbouring chunk's half of the seam and are
    discarded -- midpoint rather than start, so a segment straddling the
    boundary is assigned to whichever chunk holds more of it.
    """
    placed: list[Segment] = []
    for segment in segments:
        absolute = segment.shifted(chunk.start_s)
        midpoint = absolute.start + absolute.duration / 2
        if chunk.keep_from_s <= midpoint < chunk.keep_until_s:
            placed.append(absolute)
    return placed


def _iso639_1(language: str | None) -> str | None:
    """Normalise ``ar-EG`` / ``en-US`` to the bare code the APIs expect."""
    if not language:
        return None
    code = language.split("-")[0].strip().lower()
    return code or None


__all__ = ["SpeechRecognitionSource", "MIN_CHUNK_SUCCESS_RATIO"]
