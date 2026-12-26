"""The fallback chain, in order.

Ordering is by cost and latency, cheapest first, which also happens to be
quality-neutral: tiers 1 and 2 read the *same* caption track, they just reach it
by different routes.

=====  =========================  ========  ================  =====================
Tier   Source                     Latency   Cost per video    Fails when
=====  =========================  ========  ================  =====================
1      YouTube caption track      ~1-3 s    $0                No captions, or our
                                                              IP is bot-gated
2      Third-party transcript API ~2-30 s   ~$0.006           No captions exist
2b     TranscriptYT                  ~2-30 s   ~$0.003           No captions exist
3      Speech recognition         minutes   $0.04-0.20/hour   Audio unreachable
=====  =========================  ========  ================  =====================
"""

from __future__ import annotations

from ..config import Config
from .base import TranscriptSourceBase
from .speech_recognition import SpeechRecognitionSource
from .supadata import SupadataSource
from .transcriptyt import TranscriptYTSource
from .youtube_captions import YouTubeCaptionsSource
from .ytdlp_captions import YtDlpCaptionsSource

#: Chain order. The pipeline walks this list top to bottom.
DEFAULT_CHAIN: list[type[TranscriptSourceBase]] = [
    YouTubeCaptionsSource,
    YtDlpCaptionsSource,
    SupadataSource,
    TranscriptYTSource,
    SpeechRecognitionSource,
]


def build_chain(config: Config) -> list[TranscriptSourceBase]:
    """Instantiate every source in the chain, enabled or not.

    Disabled and unconfigured tiers are kept in the list on purpose so the
    attempt report can say "skipped: SUPADATA_API_KEY is not set" instead of
    silently pretending the tier never existed.
    """
    return [source_cls(config) for source_cls in DEFAULT_CHAIN]


__all__ = [
    "TranscriptSourceBase",
    "YouTubeCaptionsSource",
    "YtDlpCaptionsSource",
    "SupadataSource",
    "TranscriptYTSource",
    "SpeechRecognitionSource",
    "DEFAULT_CHAIN",
    "build_chain",
]
