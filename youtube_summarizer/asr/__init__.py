"""Speech-recognition backends, addressed by ``provider:model`` id."""

from __future__ import annotations

from ..config import ASRConfig, AudioConfig
from ..errors import ConfigurationError
from .base import ASRBackend, ASRResult
from .elevenlabs_scribe import ElevenLabsScribeBackend
from .groq_whisper import GroqWhisperBackend
from .local_whisper import LocalWhisperBackend

#: Provider prefix -> implementation. Adding a provider means adding one entry.
BACKEND_REGISTRY: dict[str, type[ASRBackend]] = {
    "groq": GroqWhisperBackend,
    "elevenlabs": ElevenLabsScribeBackend,
    "local": LocalWhisperBackend,
}


def build_backend(
    backend_id: str,
    config: ASRConfig,
    audio_config: AudioConfig | None = None,
) -> ASRBackend:
    """Instantiate the backend named by ``backend_id`` (``provider:model``)."""
    if ":" not in backend_id:
        raise ConfigurationError(
            f"ASR backend id {backend_id!r} must be in 'provider:model' form, "
            f"e.g. 'groq:whisper-large-v3-turbo'"
        )
    provider = backend_id.split(":", 1)[0]
    backend_cls = BACKEND_REGISTRY.get(provider)
    if backend_cls is None:
        known = ", ".join(sorted(BACKEND_REGISTRY))
        raise ConfigurationError(
            f"Unknown ASR provider {provider!r} in {backend_id!r}. Known providers: {known}"
        )
    return backend_cls(config, backend_id, audio_config)


__all__ = ["ASRBackend", "ASRResult", "BACKEND_REGISTRY", "build_backend"]
