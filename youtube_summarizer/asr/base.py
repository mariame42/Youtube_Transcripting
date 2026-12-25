"""The contract every speech-recognition backend implements."""

from __future__ import annotations

import abc
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import ASRConfig, AudioConfig
from ..models import Segment


@dataclass
class ASRResult:
    """One backend's output for one audio file."""

    segments: list[Segment]
    language: str | None
    cost_usd: float


class ASRBackend(abc.ABC):
    """A speech-recognition provider.

    Backends are addressed by a ``provider:model`` id (``groq:whisper-large-v3-turbo``)
    which doubles as the key into the rate card in ``pricing.py``.
    """

    #: ``provider:model``.
    backend_id: str

    def __init__(
        self,
        config: ASRConfig,
        backend_id: str,
        audio_config: AudioConfig | None = None,
    ) -> None:
        self.config = config
        self.backend_id = backend_id
        # Local backends decode audio themselves and need the sample rate and
        # ffmpeg location; hosted ones ignore this.
        self.audio_config = audio_config or AudioConfig()
        #: Set by the speech-recognition tier for one ``transcribe`` call.
        #: Backends that decode incrementally call it per segment, with times
        #: relative to the file; the rest leave it alone and the tier emits
        #: the whole file's segments when ``transcribe`` returns.
        self.on_segment: Callable[[Segment], None] | None = None

    @property
    def model(self) -> str:
        return self.backend_id.split(":", 1)[1]

    @property
    @abc.abstractmethod
    def available(self) -> bool:
        """Whether this backend has the credentials/packages it needs."""

    @property
    def unavailable_reason(self) -> str:
        return "Not configured"

    @abc.abstractmethod
    def transcribe(self, path: Path, language: str | None, duration_s: float) -> ASRResult:
        """Transcribe one audio file.

        ``language`` is an ISO-639-1 hint for the *spoken* language; passing it
        measurably improves accuracy and stops Whisper-family models from
        silently translating Arabic into English. ``None`` means auto-detect.

        :raises TranscriptionFailed: on any provider-side failure.
        """
