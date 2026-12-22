"""YouTube transcript pipeline with an automatic fallback chain.

Resolves a YouTube URL to a timestamped transcript by trying, in order:
YouTube's own caption track, a hosted third-party transcript API, and finally
speech recognition over the downloaded audio with chunking for long videos.

    from youtube_summarizer import fetch_transcript

    result = fetch_transcript("https://youtu.be/dQw4w9WgXcQ", "en")
    print(result.transcript.source, result.cost_usd, result.elapsed_s)
"""

from __future__ import annotations

from .config import Config
from .errors import (
    AllSourcesFailed,
    FatalVideoError,
    NoSpeechDetected,
    PipelineError,
    SourceUnavailable,
)
from .models import (
    Segment,
    SourceAttempt,
    TextSource,
    Transcript,
    TranscriptResult,
    VideoMetadata,
)
from .pipeline import TranscriptPipeline, fetch_transcript
from .youtube import extract_video_id

__version__ = "0.1.0"

__all__ = [
    "Config",
    "TranscriptPipeline",
    "fetch_transcript",
    "extract_video_id",
    "Segment",
    "Transcript",
    "TranscriptResult",
    "SourceAttempt",
    "TextSource",
    "VideoMetadata",
    "PipelineError",
    "FatalVideoError",
    "SourceUnavailable",
    "NoSpeechDetected",
    "AllSourcesFailed",
    "__version__",
]
