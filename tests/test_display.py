"""Display-only Arabic shaping.

The invariant worth protecting: shaping is a rendering step, so it must never
reach stored data. Presentation forms in a transcript break search, copy-paste
and every downstream stage.
"""

from __future__ import annotations

import json

import pytest

from youtube_summarizer.cli import render_text
from youtube_summarizer.display import (
    contains_rtl,
    shape_for_terminal,
    shaping_available,
)
from youtube_summarizer.models import (
    AttemptOutcome,
    Segment,
    SourceAttempt,
    TextSource,
    Transcript,
    TranscriptResult,
    VideoMetadata,
)

ARABIC = "حسنا، انا شيراز ومن فضلك لا تسأل عن"


#: Unicode Arabic Presentation Forms A and B.
def _presentation_forms(text: str) -> list[str]:
    return [c for c in text if 0xFE70 <= ord(c) <= 0xFEFF or 0xFB50 <= ord(c) <= 0xFDFF]


class TestRtlDetection:
    def test_arabic_is_detected(self) -> None:
        assert contains_rtl(ARABIC)

    def test_latin_is_not(self) -> None:
        assert not contains_rtl("Hello world, 123.")

    def test_mixed_text_is_detected(self) -> None:
        assert contains_rtl("Chapter 1: المقدمة")

    def test_empty_text_is_not(self) -> None:
        assert not contains_rtl("")


@pytest.mark.skipif(not shaping_available(), reason="arabic-display extras not installed")
class TestShaping:
    def test_shaping_produces_presentation_forms(self) -> None:
        """Which is correct for a dumb terminal and wrong for storage."""
        assert _presentation_forms(shape_for_terminal(ARABIC))

    def test_latin_text_is_returned_untouched(self) -> None:
        assert shape_for_terminal("Hello world") == "Hello world"

    def test_shaping_is_not_the_identity_for_arabic(self) -> None:
        assert shape_for_terminal(ARABIC) != ARABIC


def _result(text: str) -> TranscriptResult:
    return TranscriptResult(
        metadata=VideoMetadata(video_id="abc12345678", title="Test"),
        transcript=Transcript(
            video_id="abc12345678",
            segments=[Segment(start=1.0, duration=3.0, text=text)],
            language="ar",
            source=TextSource.YOUTUBE_CAPTIONS,
            provider="test",
        ),
        attempts=[SourceAttempt(source="youtube_captions", outcome=AttemptOutcome.SUCCESS)],
    )


class TestRenderingKeepsDataClean:
    def test_text_output_is_unshaped_by_default(self) -> None:
        assert ARABIC in render_text(_result(ARABIC))

    def test_json_output_is_never_shaped(self) -> None:
        """The flag is display-only; serialised data stays logical-order."""
        payload = json.loads(json.dumps(_result(ARABIC).as_dict(), ensure_ascii=False))
        stored = payload["transcript"]["segments"][0]["text"]
        assert stored == ARABIC
        assert not _presentation_forms(stored)

    def test_stored_text_stays_searchable(self) -> None:
        stored = _result(ARABIC).transcript.text
        assert "شيراز" in stored

    @pytest.mark.skipif(not shaping_available(), reason="arabic-display extras not installed")
    def test_the_flag_only_changes_printed_text(self) -> None:
        result = _result(ARABIC)
        shaped = render_text(result, shape_arabic=True)

        assert _presentation_forms(shaped), "printed text should be shaped"
        # The source of truth is untouched by rendering it.
        assert result.transcript.segments[0].text == ARABIC

    @pytest.mark.skipif(not shaping_available(), reason="arabic-display extras not installed")
    def test_timestamps_survive_shaping(self) -> None:
        """The bidi pass must not drag the timestamp into the Arabic run."""
        assert "[0:01]" in render_text(_result(ARABIC), shape_arabic=True)
