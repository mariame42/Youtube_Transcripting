"""YouTube URL parsing and video availability probing."""

from __future__ import annotations

import logging
import re
import shutil
from urllib.parse import parse_qs, urlparse

from .config import AudioConfig
from .errors import (
    BlockedByYouTube,
    InvalidYouTubeURL,
    VideoAgeRestricted,
    VideoIsLive,
    VideoPrivate,
    VideoRegionBlocked,
    VideoRemoved,
)
from .models import VideoMetadata

logger = logging.getLogger(__name__)

#: YouTube video ids are exactly 11 characters of base64url alphabet.
_VIDEO_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")

_PATH_PREFIXES = ("/embed/", "/shorts/", "/live/", "/v/", "/e/")

#: yt-dlp only enables deno by default. Without a runtime and the solver script
#: it cannot solve YouTube's JS challenge, so it sees no audio formats even with
#: valid cookies.
_JS_RUNTIMES = ("deno", "node", "bun")


def ytdlp_js_options() -> dict:
    """yt-dlp options that let it solve YouTube's JS challenge."""
    runtimes = {name: {} for name in _JS_RUNTIMES if shutil.which(name)}
    if not runtimes:
        return {}
    return {"js_runtimes": runtimes, "remote_components": {"ejs:github"}}


_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "youtu.be",
    "www.youtu.be",
}


def extract_video_id(url_or_id: str) -> str:
    """Return the 11-character video id from any common YouTube URL form.

    Accepts ``watch?v=``, ``youtu.be/``, ``/embed/``, ``/shorts/``, ``/live/``,
    ``/v/`` and a bare id.

    :raises InvalidYouTubeURL: if no plausible video id is present.
    """
    if not url_or_id or not url_or_id.strip():
        raise InvalidYouTubeURL("No YouTube URL or video id was provided")

    candidate = url_or_id.strip()

    # A bare id, which is what callers who already parsed the URL pass in.
    if _VIDEO_ID.match(candidate):
        return candidate

    if "://" not in candidate:
        candidate = f"https://{candidate}"

    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS:
        raise InvalidYouTubeURL(f"Not a YouTube URL: {url_or_id!r}")

    # youtu.be/<id>
    if host.endswith("youtu.be"):
        video_id = parsed.path.lstrip("/").split("/")[0]
        if _VIDEO_ID.match(video_id):
            return video_id
        raise InvalidYouTubeURL(f"No video id in short URL: {url_or_id!r}")

    # watch?v=<id>, and the attribution-link style ?v= inside a query string
    query = parse_qs(parsed.query)
    for key in ("v", "video_id"):
        values = query.get(key)
        if values and _VIDEO_ID.match(values[0]):
            return values[0]

    # /embed/<id>, /shorts/<id>, /live/<id>, /v/<id>
    for prefix in _PATH_PREFIXES:
        if parsed.path.startswith(prefix):
            video_id = parsed.path[len(prefix) :].split("/")[0]
            if _VIDEO_ID.match(video_id):
                return video_id

    raise InvalidYouTubeURL(f"Could not find a video id in {url_or_id!r}")


# --------------------------------------------------------------------------- #
# Availability probing
# --------------------------------------------------------------------------- #

# yt-dlp surfaces YouTube's playability status as free text. These patterns map
# it onto our typed errors. Ordered most specific first.
_FATAL_PATTERNS: list[tuple[re.Pattern[str], type[Exception], str]] = [
    (
        re.compile(r"private video|sign in if you've been granted", re.I),
        VideoPrivate,
        "The video is private.",
    ),
    (
        re.compile(
            r"removed by the uploader|account associated with this video has been "
            r"terminated|video has been removed",
            re.I,
        ),
        VideoRemoved,
        "The video has been removed.",
    ),
    (
        re.compile(r"video unavailable|does not exist|no longer available", re.I),
        VideoRemoved,
        "The video is unavailable or no longer exists.",
    ),
    (
        re.compile(r"age-restricted|confirm your age|inappropriate for some users", re.I),
        VideoAgeRestricted,
        "The video is age-restricted and needs a signed-in session.",
    ),
    (
        re.compile(
            r"not made this video available in your country|blocked it in your "
            r"country|not available in your country",
            re.I,
        ),
        VideoRegionBlocked,
        "The video is blocked in this region.",
    ),
    (
        re.compile(r"live event will begin|premieres in|is live and the stream", re.I),
        VideoIsLive,
        "The video is a live or upcoming stream.",
    ),
]

# Not fatal: the request was bot-gated, which says nothing about the video.
_BOT_GATE = re.compile(
    r"sign in to confirm you'?re not a bot|confirm you are not a bot|"
    r"failed to extract any player response|please sign in",
    re.I,
)


#: YouTube and yt-dlp render apostrophes as U+2019 ("you\u2019re not a bot"), while
#: hand-written patterns use U+0027. Normalising before matching avoids a whole
#: class of silently-unmatched messages.
_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'", "`": "'", "\u00b4": "'"})


def _normalise(message: str) -> str:
    return message.translate(_APOSTROPHES)


def classify_unavailability(message: str | None) -> Exception | None:
    """Map a YouTube/yt-dlp status message onto a typed error, if it is one.

    Returns ``None`` when the message does not indicate a known condition, so
    callers can keep the ambiguity rather than guessing.
    """
    if not message:
        return None
    message = _normalise(message)
    if _BOT_GATE.search(message):
        return BlockedByYouTube(
            "YouTube answered the bot check instead of the video data. "
            "This is an IP/session problem, not a problem with the video."
        )
    for pattern, error_cls, human in _FATAL_PATTERNS:
        if pattern.search(message):
            return error_cls(human)
    return None


def probe_video(video_id: str, audio_config: AudioConfig | None = None) -> VideoMetadata:
    """Best-effort metadata lookup via yt-dlp, without downloading anything.

    Used for two things: the duration the speech recognition tier needs for
    chunking and cost estimation, and classifying *why* a video cannot be
    transcribed.

    Failures here are deliberately not fatal unless YouTube gave a definitive
    answer (private, removed, age-restricted, region-blocked, live). A bot-gated
    or otherwise unparsable probe returns a metadata object with unknown fields
    so that the caption and third-party tiers still get their turn -- those
    reach YouTube by a different route and often succeed where yt-dlp does not.

    :raises FatalVideoError: when YouTube gave a definitive negative answer.
    """
    try:
        import yt_dlp
    except ImportError:
        logger.debug("yt-dlp is not installed; skipping metadata probe")
        return VideoMetadata(video_id=video_id)

    options: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    options.update(ytdlp_js_options())
    if audio_config:
        if audio_config.cookies_file:
            options["cookiefile"] = audio_config.cookies_file
        if audio_config.cookies_from_browser:
            options["cookiesfrombrowser"] = (audio_config.cookies_from_browser,)

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    except Exception as exc:  # yt_dlp.utils.DownloadError and friends
        classified = classify_unavailability(str(exc))
        if isinstance(classified, Exception) and not isinstance(classified, BlockedByYouTube):
            raise classified from exc
        logger.info(
            "Metadata probe for %s was inconclusive (%s); continuing without it",
            video_id,
            type(exc).__name__,
        )
        return VideoMetadata(video_id=video_id)

    if not info:
        return VideoMetadata(video_id=video_id)

    live_status = info.get("live_status")
    if live_status in {"is_live", "is_upcoming"}:
        raise VideoIsLive(
            "The video is a live or upcoming stream, so there is no final transcript to fetch."
        )

    duration = info.get("duration")
    return VideoMetadata(
        video_id=video_id,
        title=info.get("title"),
        channel=info.get("channel") or info.get("uploader"),
        duration_s=float(duration) if duration else None,
        is_live=bool(info.get("is_live")),
        language_hint=info.get("language"),
    )
