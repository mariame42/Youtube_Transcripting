"""Tier 1b: the same caption track, fetched by yt-dlp instead.

This reads exactly what tier 1 reads -- YouTube's published caption track -- but
through a completely different client. That is the entire point: when tier 1 is
refused, the question is whether the *video* has captions or whether *our
request* was rejected, and a second independent implementation answers it for
free.

Why it is worth a tier of its own rather than being redundant:

* ``youtube-transcript-api`` has cookie auth commented out in its own source and
  no way to choose an InnerTube client. Its only lever is a proxy.
* yt-dlp supports cookies, ``player_client`` selection and proxies, and is
  maintained far more aggressively against YouTube's changes.

So the two tiers fail independently often enough to be worth the ~2 s. Note that
``skip_download`` is set: this fetches the caption track only and never touches
audio, so it costs nothing like the speech-recognition tier does.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
from pathlib import Path

from ..errors import (
    CaptionsUnavailable,
    DependencyMissing,
    FatalVideoError,
)
from ..models import Segment, TextSource, Transcript, VideoMetadata
from ..youtube import classify_unavailability, ytdlp_js_options
from .base import TranscriptSourceBase
from .youtube_captions import _language_family

logger = logging.getLogger(__name__)

#: json3 carries millisecond timings; vtt is the text fallback if it is absent.
_SUBTITLE_FORMAT = "json3/vtt/best"


class YtDlpCaptionsSource(TranscriptSourceBase):
    name = "ytdlp_captions"
    kind = TextSource.YOUTUBE_CAPTIONS

    @property
    def available(self) -> bool:
        if not self.config.captions.enabled_ytdlp:
            return False
        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            return False
        return True

    @property
    def unavailable_reason(self) -> str:
        if not self.config.captions.enabled_ytdlp:
            return "Disabled via ENABLE_YTDLP_CAPTIONS"
        return "yt-dlp is not installed"

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        try:
            import yt_dlp
        except ImportError as exc:
            raise DependencyMissing("yt-dlp is not installed") from exc

        audio_cfg = self.config.audio
        work_dir = Path(tempfile.mkdtemp(prefix=f"yts-subs-{metadata.video_id}-"))
        try:
            options: dict = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                # Captions only. No audio, no video, no transcoding.
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitlesformat": _SUBTITLE_FORMAT,
                "subtitleslangs": _language_priority(target_language),
                "outtmpl": str(work_dir / "%(id)s.%(ext)s"),
                "socket_timeout": 30,
                # Format selection still runs with skip_download, and a missing
                # media format must not cost us the caption track.
                "ignore_no_formats_error": True,
            }
            options.update(ytdlp_js_options())
            if audio_cfg.cookies_file:
                options["cookiefile"] = audio_cfg.cookies_file
            if audio_cfg.cookies_from_browser:
                options["cookiesfrombrowser"] = (audio_cfg.cookies_from_browser,)
            if self.config.captions.ytdlp_player_client:
                options["extractor_args"] = {
                    "youtube": {"player_client": [self.config.captions.ytdlp_player_client]}
                }

            try:
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(metadata.url, download=True)
            except Exception as exc:
                classified = classify_unavailability(str(exc))
                if isinstance(classified, FatalVideoError):
                    raise classified from exc
                if classified is not None:
                    raise classified from exc
                raise CaptionsUnavailable(
                    f"yt-dlp could not fetch captions: {str(exc).splitlines()[0][:200]}"
                ) from exc

            written = sorted(work_dir.glob(f"{metadata.video_id}*"))
            if not written:
                # yt-dlp succeeded but wrote nothing: the video has no caption
                # track in any requested language.
                available = sorted(
                    set((info or {}).get("subtitles", {}))
                    | set((info or {}).get("automatic_captions", {}))
                )
                raise CaptionsUnavailable(
                    "yt-dlp found no caption track for the requested languages"
                    + (f" (available: {', '.join(available[:8])})" if available else "")
                )

            path = _best_file(written, target_language)
            segments = parse_subtitle_file(path)
            if not segments:
                raise CaptionsUnavailable(f"Caption file {path.name} contained no cues")

            language = _language_from_filename(path) or target_language
            is_generated = language in (info or {}).get("automatic_captions", {}) or (
                language not in (info or {}).get("subtitles", {})
            )

            logger.info(
                "yt-dlp captions for %s: %s, %d segments from %s",
                metadata.video_id,
                language,
                len(segments),
                path.suffix.lstrip("."),
            )
            self.emit_segments(segments)
            return Transcript(
                video_id=metadata.video_id,
                segments=segments,
                language=language,
                source=self.kind,
                provider="yt-dlp:subtitles",
                is_generated=is_generated,
                cost_usd=0.0,
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)


def _language_priority(target_language: str) -> list[str]:
    """Languages to request, best first, mirroring tier 1's preference order."""
    target = _language_family(target_language)
    wanted = [target, f"{target}-.*"]
    if target != "en":
        wanted += ["en", "en-.*"]
    return wanted


def _best_file(paths: list[Path], target_language: str) -> Path:
    """Prefer the target language, and json3 over vtt for its exact timings."""
    target = _language_family(target_language)

    def rank(path: Path) -> tuple[int, int]:
        lang = _language_from_filename(path) or ""
        return (
            0 if _language_family(lang) == target else 1,
            0 if path.suffix == ".json3" else 1,
        )

    return min(paths, key=rank)


def _language_from_filename(path: Path) -> str | None:
    """``abc123.ar.json3`` -> ``ar``."""
    parts = path.name.split(".")
    return parts[-2] if len(parts) >= 3 else None


# --------------------------------------------------------------------------- #
# Parsers
# --------------------------------------------------------------------------- #


def parse_subtitle_file(path: Path) -> list[Segment]:
    """Parse a yt-dlp caption file into segments, by extension."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".json3":
        return parse_json3(text)
    if path.suffix in (".vtt", ".srt"):
        return parse_vtt(text)
    # Unknown extension: try json first, then fall back to cue parsing.
    try:
        return parse_json3(text)
    except (ValueError, KeyError, TypeError):
        return parse_vtt(text)


def parse_json3(text: str) -> list[Segment]:
    """Parse YouTube's ``json3`` caption format.

    Shape: ``{"events": [{"tStartMs", "dDurationMs", "segs": [{"utf8"}]}]}``.
    Times are milliseconds. Events with no ``segs`` are spacing markers.
    """
    payload = json.loads(text)
    segments: list[Segment] = []
    for event in payload.get("events") or []:
        segs = event.get("segs")
        if not segs:
            continue
        content = "".join(seg.get("utf8", "") for seg in segs).strip()
        if not content or content == "\n":
            continue
        segments.append(
            Segment(
                start=float(event.get("tStartMs", 0)) / 1000.0,
                duration=float(event.get("dDurationMs", 0)) / 1000.0,
                text=re.sub(r"\s+", " ", content),
            )
        )
    return segments


_VTT_CUE = re.compile(
    r"(?P<h1>\d{2}):(?P<m1>\d{2}):(?P<s1>\d{2}[.,]\d{3})\s*-->\s*"
    r"(?P<h2>\d{2}):(?P<m2>\d{2}):(?P<s2>\d{2}[.,]\d{3})"
)
#: WebVTT inline karaoke timings and tags, which auto-captions are full of.
_VTT_TAG = re.compile(r"<[^>]+>")


def parse_vtt(text: str) -> list[Segment]:
    """Parse WebVTT/SRT cues, dropping tags and consecutive duplicate lines.

    YouTube's auto-caption VTT repeats each line as a rolling two-line display,
    so naive parsing doubles every sentence. Consecutive identical cue text is
    collapsed.
    """
    segments: list[Segment] = []
    lines = text.splitlines()
    index = 0

    while index < len(lines):
        match = _VTT_CUE.search(lines[index])
        if not match:
            index += 1
            continue

        start = _vtt_time(match.group("h1"), match.group("m1"), match.group("s1"))
        end = _vtt_time(match.group("h2"), match.group("m2"), match.group("s2"))

        index += 1
        body: list[str] = []
        while index < len(lines) and lines[index].strip() and not _VTT_CUE.search(lines[index]):
            body.append(lines[index])
            index += 1

        content = _VTT_TAG.sub("", " ".join(body)).strip()
        content = re.sub(r"\s+", " ", content)
        if not content:
            continue
        if segments and segments[-1].text == content:
            continue
        segments.append(Segment(start=start, duration=max(end - start, 0.0), text=content))

    return segments


def _vtt_time(hours: str, minutes: str, seconds: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds.replace(",", "."))
