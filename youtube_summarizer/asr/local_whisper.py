"""Local faster-whisper. The zero-cost, zero-credentials backstop.

Needs no API key, which makes it the backend that keeps the PoC runnable and
testable out of the box, and the one that proves the chain reaches tier 3 at
all. It is also the slowest: ``small`` on CPU runs at roughly real time, so a
90 minute video takes about 90 minutes. Treat it as a correctness fallback and
a development convenience, not a production path -- for 500 videos/day the
$0.04/hour hosted option is cheaper than the compute it would take to match it.

Model is loaded lazily and cached per process, because loading weights costs
several seconds and every chunk of a long video hits the same backend.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from ..audio import decode_pcm
from ..errors import DependencyMissing, TranscriptionFailed
from ..models import Segment
from .base import ASRBackend, ASRResult

logger = logging.getLogger(__name__)


@lru_cache(maxsize=2)
def _load_model(model_size: str, device: str, compute_type: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise DependencyMissing(
            "faster-whisper is not installed. Install it with "
            "`pip install faster-whisper`, or point ASR_BACKENDS at a hosted "
            "backend instead."
        ) from exc

    logger.info(
        "Loading faster-whisper %s on %s (%s); first run downloads the weights",
        model_size,
        device,
        compute_type,
    )
    return WhisperModel(model_size, device=device, compute_type=compute_type)


class LocalWhisperBackend(ASRBackend):
    @property
    def available(self) -> bool:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False
        return True

    @property
    def unavailable_reason(self) -> str:
        return "faster-whisper is not installed"

    def transcribe(self, path: Path, language: str | None, duration_s: float) -> ASRResult:
        try:
            model = _load_model(
                self.config.local_model,
                self.config.local_device,
                self.config.local_compute_type,
            )
        except DependencyMissing:
            raise
        except Exception as exc:
            # Loading weights reaches the network on first use, so a CDN hiccup
            # or an unsupported compute type surfaces here. Report it as a
            # transcription failure so tier 3 moves to the next ASR backend
            # instead of the whole chain dying on an unhandled error.
            raise TranscriptionFailed(
                f"Could not load faster-whisper model {self.config.local_model!r}: {exc}"
            ) from exc

        try:
            # Decode with our own ffmpeg rather than letting faster-whisper open
            # the file through PyAV; see audio.decode_pcm for why.
            samples = decode_pcm(path, self.audio_config)
            segments, info = self._run(
                model,
                samples,
                language,
                vad=self.config.local_vad_filter,
                on_segment=self.on_segment,
            )

            # Silero VAD is trained on speech and rejects singing over dense
            # instrumentation outright -- on a music video it discards 100% of
            # the audio, which looks identical to a speechless video. VAD is an
            # optimisation, not a verdict, so when it leaves nothing at all we
            # retry once on the raw audio before believing there is no speech.
            if not segments and self.config.local_vad_filter:
                logger.info("VAD removed all audio in %s; retrying without it", path.name)
                segments, info = self._run(
                    model, samples, language, vad=False, on_segment=self.on_segment
                )
        except DependencyMissing:
            raise
        except Exception as exc:
            raise TranscriptionFailed(f"Local transcription of {path.name} failed: {exc}") from exc

        # An empty result is returned rather than raised: "the model heard
        # nothing" is a fact about the audio, which the caller turns into a
        # no-speech verdict, not a backend failure to retry elsewhere.
        return ASRResult(
            segments=segments,
            language=getattr(info, "language", None) or language,
            cost_usd=0.0,
        )

    @staticmethod
    def _run(model, samples, language: str | None, vad: bool, on_segment=None):
        raw_segments, info = model.transcribe(
            samples,
            language=language,
            vad_filter=vad,
            beam_size=5,
            # Explicitly transcribe: the alternative, "translate", silently
            # turns Arabic audio into English text and would make the reported
            # source language a lie.
            task="transcribe",
        )
        # faster-whisper decodes lazily: each iteration of this generator is
        # the model working on the next stretch of audio, so handing segments
        # out here is what makes the text appear while it is still running.
        segments: list[Segment] = []
        for s in raw_segments:
            if not (s.text and s.text.strip()):
                continue
            segment = Segment(
                start=float(s.start),
                duration=max(float(s.end) - float(s.start), 0.0),
                text=s.text.strip(),
            )
            segments.append(segment)
            if on_segment is not None:
                on_segment(segment)
        return segments, info
