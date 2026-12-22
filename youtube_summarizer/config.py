"""Configuration, loaded from the environment and never from the repository.

Every secret is read from an environment variable (optionally populated from a
local ``.env`` file, which ``.gitignore`` excludes). ``.env.example`` documents
the full set without carrying any values.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # python-dotenv is convenient but not required to run
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - exercised only without the extra

    def load_dotenv(*_args, **_kwargs) -> bool:  # type: ignore[misc]
        return False


PROJECT_ROOT = Path(__file__).resolve().parent.parent

_TRUE = {"1", "true", "yes", "on"}


def _env_str(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, default)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    return int(_env_float(name, default))


@dataclass
class CaptionsConfig:
    """Tier 1: YouTube's own caption tracks via ``youtube-transcript-api``."""

    enabled: bool = True
    #: Residential proxy. Required on datacenter IPs, where YouTube answers the
    #: bot check instead of the caption track -- see README "Known limitations".
    proxy_http_url: str | None = None
    proxy_https_url: str | None = None
    #: Webshare's rotating residential pool has first-class support in the
    #: library; supplying these takes precedence over the generic proxy URLs.
    webshare_username: str | None = None
    webshare_password: str | None = None
    retries_when_blocked: int = 3

    @classmethod
    def from_env(cls) -> CaptionsConfig:
        return cls(
            enabled=_env_bool("ENABLE_YOUTUBE_CAPTIONS", True),
            proxy_http_url=_env_str("YT_PROXY_HTTP_URL"),
            proxy_https_url=_env_str("YT_PROXY_HTTPS_URL"),
            webshare_username=_env_str("WEBSHARE_PROXY_USERNAME"),
            webshare_password=_env_str("WEBSHARE_PROXY_PASSWORD"),
            retries_when_blocked=_env_int("YT_PROXY_RETRIES_WHEN_BLOCKED", 3),
        )


@dataclass
class SupadataConfig:
    """Tier 2: a hosted transcript API that runs its own fetching infrastructure."""

    enabled: bool = True
    api_key: str | None = None
    base_url: str = "https://api.supadata.ai/v1"
    #: ``native`` = existing captions only, ``auto`` = captions then Supadata's
    #: own ASR, ``generate`` = force their ASR. ``native`` keeps tier 2 cheap and
    #: leaves speech recognition to tier 3, where we control the model.
    mode: str = "native"
    #: Videos over ~20 minutes come back as a 202 + jobId that must be polled.
    poll_interval_s: float = 1.0
    poll_timeout_s: float = 300.0
    request_timeout_s: float = 30.0
    #: Which published plan to price runs against; see pricing.py.
    plan: str = "pro"

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @classmethod
    def from_env(cls) -> SupadataConfig:
        return cls(
            enabled=_env_bool("ENABLE_THIRD_PARTY_API", True),
            api_key=_env_str("SUPADATA_API_KEY"),
            base_url=_env_str("SUPADATA_BASE_URL", "https://api.supadata.ai/v1"),
            mode=_env_str("SUPADATA_MODE", "native") or "native",
            poll_interval_s=_env_float("SUPADATA_POLL_INTERVAL_S", 1.0),
            poll_timeout_s=_env_float("SUPADATA_POLL_TIMEOUT_S", 300.0),
            request_timeout_s=_env_float("SUPADATA_REQUEST_TIMEOUT_S", 30.0),
            plan=_env_str("SUPADATA_PLAN", "pro") or "pro",
        )


@dataclass
class AudioConfig:
    """Audio acquisition and chunking for the speech recognition tier."""

    #: Chunk length in seconds. 600 s of 16 kHz mono FLAC lands well under
    #: Groq's 25 MB free-tier upload cap, with headroom for dense audio.
    chunk_seconds: float = 600.0
    #: Overlap between consecutive chunks so a word split by a hard cut is
    #: complete in at least one of them. Half of it is trimmed from each side
    #: when the chunks are stitched back together.
    overlap_seconds: float = 6.0
    sample_rate: int = 16000
    #: FLAC is lossless and roughly half the size of equivalent WAV.
    audio_format: str = "flac"
    ffmpeg_path: str | None = None
    #: Browser cookie jar in Netscape format. Often the only way to get audio
    #: from a server IP, since YouTube bot-gates anonymous requests.
    cookies_file: str | None = None
    cookies_from_browser: str | None = None
    download_timeout_s: float = 900.0
    #: Hard stop on how much audio we are willing to send to a paid ASR API in
    #: one run. 4 h at $0.04/h is about $0.16; raise deliberately.
    max_audio_seconds: float = 4 * 3600.0

    @classmethod
    def from_env(cls) -> AudioConfig:
        return cls(
            chunk_seconds=_env_float("AUDIO_CHUNK_SECONDS", 600.0),
            overlap_seconds=_env_float("AUDIO_CHUNK_OVERLAP_SECONDS", 6.0),
            sample_rate=_env_int("AUDIO_SAMPLE_RATE", 16000),
            audio_format=_env_str("AUDIO_FORMAT", "flac") or "flac",
            ffmpeg_path=_env_str("FFMPEG_PATH"),
            cookies_file=_env_str("YOUTUBE_COOKIES_FILE"),
            cookies_from_browser=_env_str("YOUTUBE_COOKIES_FROM_BROWSER"),
            download_timeout_s=_env_float("AUDIO_DOWNLOAD_TIMEOUT_S", 900.0),
            max_audio_seconds=_env_float("MAX_AUDIO_SECONDS", 4 * 3600.0),
        )


@dataclass
class ASRConfig:
    """Tier 3: speech recognition backends, in preference order.

    Arabic and English are routed differently on purpose. On Arabic, Whisper
    large-v3 is weak (36.9% average WER on the Open Universal Arabic ASR
    leaderboard; 44.4% on Gulf call-centre audio), while ElevenLabs Scribe v2
    reports 13.1% on Egyptian Arabic. On English, Groq's turbo model is roughly
    5x cheaper than Scribe at comparable quality, so it leads there.
    """

    enabled: bool = True
    #: Backend ids, best-first, tried in order until one is configured and works.
    backends: list[str] = field(
        default_factory=lambda: ["groq:whisper-large-v3-turbo", "local:faster-whisper"]
    )
    #: Overrides ``backends`` when the source language is Arabic.
    arabic_backends: list[str] = field(
        default_factory=lambda: [
            "elevenlabs:scribe_v3",
            "groq:whisper-large-v3",
            "local:faster-whisper",
        ]
    )
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    elevenlabs_api_key: str | None = None
    elevenlabs_base_url: str = "https://api.elevenlabs.io/v1"
    #: Local faster-whisper. ``small`` keeps a CPU-only PoC usable; ``large-v3``
    #: is the quality setting and wants a GPU.
    local_model: str = "small"
    local_device: str = "auto"
    local_compute_type: str = "int8"
    #: Voice activity detection skips silence, which is faster and cheaper and
    #: reduces hallucination on quiet passages. It is only an optimisation: the
    #: backend retries without it if it strips everything.
    local_vad_filter: bool = True
    request_timeout_s: float = 300.0
    max_retries: int = 2

    @classmethod
    def from_env(cls) -> ASRConfig:
        defaults = cls()
        backends = _env_str("ASR_BACKENDS")
        arabic_backends = _env_str("ASR_BACKENDS_ARABIC")
        return cls(
            enabled=_env_bool("ENABLE_SPEECH_RECOGNITION", True),
            backends=_split(backends) or defaults.backends,
            arabic_backends=_split(arabic_backends) or defaults.arabic_backends,
            groq_api_key=_env_str("GROQ_API_KEY"),
            groq_base_url=_env_str("GROQ_BASE_URL", defaults.groq_base_url),
            elevenlabs_api_key=_env_str("ELEVENLABS_API_KEY"),
            elevenlabs_base_url=_env_str("ELEVENLABS_BASE_URL", defaults.elevenlabs_base_url),
            local_model=_env_str("LOCAL_WHISPER_MODEL", defaults.local_model),
            local_device=_env_str("LOCAL_WHISPER_DEVICE", defaults.local_device),
            local_compute_type=_env_str("LOCAL_WHISPER_COMPUTE_TYPE", defaults.local_compute_type),
            local_vad_filter=_env_bool("LOCAL_WHISPER_VAD_FILTER", True),
            request_timeout_s=_env_float("ASR_REQUEST_TIMEOUT_S", 300.0),
            max_retries=_env_int("ASR_MAX_RETRIES", 2),
        )

    def backends_for(self, language: str | None) -> list[str]:
        """Backend preference order for a given source language."""
        if language and language.lower().startswith("ar"):
            return self.arabic_backends
        return self.backends


def _split(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass
class Config:
    """Top-level configuration object passed through the whole pipeline."""

    captions: CaptionsConfig = field(default_factory=CaptionsConfig)
    supadata: SupadataConfig = field(default_factory=SupadataConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    asr: ASRConfig = field(default_factory=ASRConfig)

    #: Below this fraction of real speech (after stripping [Music] and friends)
    #: a transcript is treated as speechless rather than summarised.
    min_speech_ratio: float = 0.35
    #: And below this many characters of real speech, likewise.
    min_speech_chars: int = 120
    #: Default output language when the caller does not pass one.
    default_language: str = "en"
    cache_dir: Path = PROJECT_ROOT / ".cache"
    work_dir: Path | None = None

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> Config:
        """Build a config from the environment, loading ``.env`` if present."""
        load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
        cache_dir = _env_str("CACHE_DIR")
        work_dir = _env_str("WORK_DIR")
        return cls(
            captions=CaptionsConfig.from_env(),
            supadata=SupadataConfig.from_env(),
            audio=AudioConfig.from_env(),
            asr=ASRConfig.from_env(),
            min_speech_ratio=_env_float("MIN_SPEECH_RATIO", 0.35),
            min_speech_chars=_env_int("MIN_SPEECH_CHARS", 120),
            default_language=_env_str("DEFAULT_OUTPUT_LANGUAGE", "en") or "en",
            cache_dir=Path(cache_dir) if cache_dir else PROJECT_ROOT / ".cache",
            work_dir=Path(work_dir) if work_dir else None,
        )

    def describe(self) -> dict:
        """Which tiers are live, for the CLI's ``--check`` output. No secrets."""
        return {
            "youtube_captions": {
                "enabled": self.captions.enabled,
                "proxy": bool(self.captions.webshare_username or self.captions.proxy_https_url),
            },
            "third_party_api": {
                "enabled": self.supadata.enabled,
                "configured": self.supadata.configured,
                "mode": self.supadata.mode,
            },
            "speech_recognition": {
                "enabled": self.asr.enabled,
                "backends": self.asr.backends,
                "arabic_backends": self.asr.arabic_backends,
                "groq_key": bool(self.asr.groq_api_key),
                "elevenlabs_key": bool(self.asr.elevenlabs_api_key),
            },
        }


__all__ = [
    "Config",
    "CaptionsConfig",
    "SupadataConfig",
    "AudioConfig",
    "ASRConfig",
    "PROJECT_ROOT",
]
