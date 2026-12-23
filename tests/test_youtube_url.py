"""URL parsing: the one place a typo silently becomes a wrong video."""

from __future__ import annotations

import pytest

from youtube_summarizer.errors import (
    BlockedByYouTube,
    InvalidYouTubeURL,
    VideoAgeRestricted,
    VideoPrivate,
    VideoRemoved,
)
from youtube_summarizer.youtube import classify_unavailability, extract_video_id

VIDEO_ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "url",
    [
        VIDEO_ID,
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
        f"http://www.youtube.com/watch?v={VIDEO_ID}",
        f"www.youtube.com/watch?v={VIDEO_ID}",
        f"youtube.com/watch?v={VIDEO_ID}",
        f"https://m.youtube.com/watch?v={VIDEO_ID}",
        f"https://music.youtube.com/watch?v={VIDEO_ID}",
        f"https://www.youtube.com/watch?v={VIDEO_ID}&t=42s",
        f"https://www.youtube.com/watch?list=PL123&v={VIDEO_ID}",
        f"https://youtu.be/{VIDEO_ID}",
        f"https://youtu.be/{VIDEO_ID}?t=42",
        f"https://www.youtube.com/embed/{VIDEO_ID}",
        f"https://www.youtube-nocookie.com/embed/{VIDEO_ID}",
        f"https://www.youtube.com/shorts/{VIDEO_ID}",
        f"https://www.youtube.com/live/{VIDEO_ID}",
        f"https://www.youtube.com/v/{VIDEO_ID}",
        f"  https://youtu.be/{VIDEO_ID}  ",
    ],
)
def test_extracts_id_from_every_url_form(url: str) -> None:
    assert extract_video_id(url) == VIDEO_ID


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "not a url",
        "https://vimeo.com/123456",
        "https://www.youtube.com/watch?v=tooshort",
        "https://www.youtube.com/@somechannel",
        "https://www.youtube.com/watch",
    ],
)
def test_rejects_non_video_urls(value: str) -> None:
    with pytest.raises(InvalidYouTubeURL):
        extract_video_id(value)


def test_ids_with_hyphens_and_underscores_survive() -> None:
    assert extract_video_id("https://youtu.be/a-b_c1234XY") == "a-b_c1234XY"


class TestClassifyUnavailability:
    """The fatal/recoverable split, driven off YouTube's own wording."""

    def test_private_is_fatal(self) -> None:
        error = classify_unavailability("Private video. Sign in if you've been granted access")
        assert isinstance(error, VideoPrivate)

    def test_removed_is_fatal(self) -> None:
        error = classify_unavailability("This video has been removed by the uploader")
        assert isinstance(error, VideoRemoved)

    def test_age_restriction_is_fatal(self) -> None:
        error = classify_unavailability("Sign in to confirm your age")
        assert isinstance(error, VideoAgeRestricted)

    def test_bot_gate_is_recoverable_not_fatal(self) -> None:
        """A bot check says nothing about the video, so the chain must continue."""
        error = classify_unavailability("Sign in to confirm you're not a bot")
        assert isinstance(error, BlockedByYouTube)

    def test_bot_gate_wins_over_signin_wording(self) -> None:
        # "Sign in to confirm you're not a bot" also contains "sign in", which
        # must not be mistaken for the private-video message.
        error = classify_unavailability(
            "ERROR: [youtube] abc: Sign in to confirm you're not a bot. Use --cookies"
        )
        assert isinstance(error, BlockedByYouTube)
        assert not isinstance(error, VideoPrivate)

    @pytest.mark.parametrize("apostrophe", ["'", "\u2019", "\u2018", "\u02bc", "\u00b4"])
    def test_bot_gate_matches_whatever_apostrophe_youtube_uses(self, apostrophe: str) -> None:
        """YouTube emits U+2019, not U+0027. Matching only the latter silently
        misclassified every yt-dlp bot-gate as a generic download failure."""
        error = classify_unavailability(
            f"ERROR: [youtube] abc: Sign in to confirm you{apostrophe}re not a bot."
        )
        assert isinstance(error, BlockedByYouTube)

    def test_private_video_matches_with_a_curly_apostrophe(self) -> None:
        error = classify_unavailability(
            "Private video. Sign in if you\u2019ve been granted access to this video"
        )
        assert isinstance(error, VideoPrivate)

    def test_unknown_message_stays_unknown(self) -> None:
        assert classify_unavailability("HTTP Error 500") is None
        assert classify_unavailability(None) is None
