"""Tier 1: YouTube's own caption tracks.

Fastest and free, but the least reliable to reach. YouTube answers requests from
datacenter IP ranges with a bot check rather than the caption track, which the
library raises as ``RequestBlocked``/``IpBlocked``. Independent testing in
October 2026 found 9 of 9 requests blocked from a cloud server and 9 of 9
succeeding through a residential exit, so a residential proxy is effectively
mandatory in production -- configure one via ``WEBSHARE_PROXY_*`` or
``YT_PROXY_*``. On a laptop it usually just works, which is exactly the trap
this tier sets for anyone who only tests locally.

Note that the official YouTube Data API cannot substitute here: ``captions.
download`` only works for videos the authenticated account owns, which is why
every tool in this space reads the player's caption track instead.
"""

from __future__ import annotations

import logging

from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import (
    AgeRestricted,
    CouldNotRetrieveTranscript,
    InvalidVideoId,
    NoTranscriptFound,
    PoTokenRequired,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
    VideoUnplayable,
    YouTubeDataUnparsable,
    YouTubeRequestFailed,
)
from youtube_transcript_api.proxies import GenericProxyConfig, WebshareProxyConfig

from ..errors import (
    BlockedByYouTube,
    CaptionsUnavailable,
    FatalVideoError,
    InvalidYouTubeURL,
    VideoAgeRestricted,
    VideoRemoved,
)
from ..models import Segment, TextSource, Transcript, VideoMetadata
from ..youtube import classify_unavailability
from .base import TranscriptSourceBase

logger = logging.getLogger(__name__)


class YouTubeCaptionsSource(TranscriptSourceBase):
    name = "youtube_captions"
    kind = TextSource.YOUTUBE_CAPTIONS

    @property
    def available(self) -> bool:
        return self.config.captions.enabled

    @property
    def unavailable_reason(self) -> str:
        return "Disabled via ENABLE_YOUTUBE_CAPTIONS"

    def _build_api(self) -> YouTubeTranscriptApi:
        cfg = self.config.captions
        proxy_config = None
        if cfg.webshare_username and cfg.webshare_password:
            proxy_config = WebshareProxyConfig(
                proxy_username=cfg.webshare_username,
                proxy_password=cfg.webshare_password,
                retries_when_blocked=cfg.retries_when_blocked,
            )
        elif cfg.proxy_http_url or cfg.proxy_https_url:
            proxy_config = GenericProxyConfig(
                http_url=cfg.proxy_http_url,
                https_url=cfg.proxy_https_url,
            )
        return YouTubeTranscriptApi(proxy_config=proxy_config)

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        api = self._build_api()
        video_id = metadata.video_id

        try:
            transcript_list = api.list(video_id)
        except CouldNotRetrieveTranscript as exc:
            raise self._translate_error(exc) from exc

        selected = self._select_track(transcript_list, target_language)
        if selected is None:
            raise CaptionsUnavailable(f"No caption track is published for video {video_id}")

        try:
            fetched = selected.fetch()
        except CouldNotRetrieveTranscript as exc:
            raise self._translate_error(exc) from exc

        segments = [
            Segment(start=s.start, duration=s.duration, text=s.text)
            for s in fetched.snippets
            if s.text and s.text.strip()
        ]
        if not segments:
            raise CaptionsUnavailable(f"Caption track for {video_id} is published but empty")

        logger.info(
            "Caption track for %s: %s (%s), %d segments",
            video_id,
            fetched.language_code,
            "auto-generated" if fetched.is_generated else "manual",
            len(segments),
        )
        self.emit_segments(segments)
        return Transcript(
            video_id=video_id,
            segments=segments,
            language=fetched.language_code,
            source=self.kind,
            provider="youtube-transcript-api",
            is_generated=fetched.is_generated,
            cost_usd=0.0,
        )

    def _select_track(self, transcript_list, target_language: str):
        """Pick the best caption track available.

        Preference order, best first:

        1. a manually written track in the requested output language,
        2. an auto-generated track in the requested output language,
        3. a manually written track in any language,
        4. an auto-generated track in any language.

        Manual tracks beat auto-generated ones outside the target language
        because auto-captions in Arabic are frequently poor, and translating a
        clean source beats summarising a noisy one. Translating whatever we land
        on is the next stage's job, not this one's.
        """
        target = _language_family(target_language)
        candidates = list(transcript_list)
        if not candidates:
            return None

        def rank(transcript) -> tuple[int, int]:
            family = _language_family(transcript.language_code)
            in_target = family == target
            if in_target and not transcript.is_generated:
                tier = 0
            elif in_target:
                tier = 1
            elif not transcript.is_generated:
                tier = 2
            else:
                tier = 3
            # English is the most reliable auto-caption language and the best
            # pivot for translation, so prefer it among equals.
            return (tier, 0 if family == "en" else 1)

        return min(candidates, key=rank)

    def _translate_error(self, exc: CouldNotRetrieveTranscript) -> Exception:
        """Map library exceptions onto this package's error taxonomy."""
        if isinstance(exc, RequestBlocked):  # also covers IpBlocked
            return BlockedByYouTube(
                "YouTube is blocking caption requests from this IP. Configure a "
                "residential proxy (WEBSHARE_PROXY_USERNAME/PASSWORD or "
                "YT_PROXY_HTTPS_URL) to use this tier from a server."
            )
        if isinstance(exc, PoTokenRequired):
            return BlockedByYouTube("YouTube demanded a proof-of-origin token for this request.")
        if isinstance(exc, InvalidVideoId):
            return InvalidYouTubeURL(f"{exc.video_id!r} is not a valid video id")
        if isinstance(exc, VideoUnavailable):
            return VideoRemoved("The video is no longer available on YouTube.")
        if isinstance(exc, AgeRestricted):
            return VideoAgeRestricted(
                "The video is age-restricted; captions need a signed-in session."
            )
        if isinstance(exc, VideoUnplayable):
            # The playability reason is where private/removed/region actually
            # surface, so classify it before falling back to "try the next tier".
            classified = classify_unavailability(
                " ".join(filter(None, [exc.reason or "", *exc.sub_reasons]))
            )
            if isinstance(classified, FatalVideoError):
                return classified
            return CaptionsUnavailable(
                f"YouTube reports the video as unplayable: {exc.reason or 'no reason given'}"
            )
        if isinstance(exc, (TranscriptsDisabled, NoTranscriptFound)):
            return CaptionsUnavailable("No usable caption track is published for this video.")
        if isinstance(exc, (YouTubeRequestFailed, YouTubeDataUnparsable)):
            return CaptionsUnavailable(
                f"YouTube returned an unusable response: {type(exc).__name__}"
            )
        return CaptionsUnavailable(str(exc).splitlines()[0] if str(exc) else repr(exc))


def _language_family(code: str | None) -> str:
    """``ar-EG`` -> ``ar``. Keeps regional caption variants comparable."""
    if not code:
        return ""
    return code.split("-")[0].lower()
