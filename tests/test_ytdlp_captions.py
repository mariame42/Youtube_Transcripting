"""Tier 1b: caption parsing for the yt-dlp route.

Both parsers are exercised against the real shapes YouTube emits, including the
rolling-duplicate auto-caption VTT that doubles every sentence if parsed naively.
"""

from __future__ import annotations

import json

import pytest

from youtube_summarizer.config import Config
from youtube_summarizer.sources.ytdlp_captions import (
    YtDlpCaptionsSource,
    _best_file,
    _language_from_filename,
    _language_priority,
    parse_json3,
    parse_subtitle_file,
    parse_vtt,
)

JSON3 = json.dumps(
    {
        "events": [
            {"tStartMs": 0, "dDurationMs": 1200, "segs": [{"utf8": "Hello"}, {"utf8": " world"}]},
            # Spacing marker: no segs, must be dropped.
            {"tStartMs": 1200, "dDurationMs": 10},
            {"tStartMs": 1500, "dDurationMs": 2000, "segs": [{"utf8": "second cue"}]},
            # Newline-only content, also dropped.
            {"tStartMs": 3500, "dDurationMs": 100, "segs": [{"utf8": "\n"}]},
        ]
    }
)

VTT = """WEBVTT
Kind: captions
Language: ar

00:00:01.000 --> 00:00:04.000
مرحبا بكم

00:00:04.000 --> 00:00:07.500
في هذا الفيديو
"""

# YouTube auto-captions repeat each line as a rolling two-line display.
VTT_ROLLING = """WEBVTT

00:00:00.000 --> 00:00:02.000
first line

00:00:02.000 --> 00:00:04.000
first line

00:00:04.000 --> 00:00:06.000
second line
"""

VTT_TAGGED = """WEBVTT

00:00:00.000 --> 00:00:02.000
<c.colorE5E5E5>hello</c> <00:00:01.000><c> there</c>
"""


class TestParseJson3:
    def test_cues_are_parsed_with_millisecond_timings(self) -> None:
        segments = parse_json3(JSON3)
        assert [s.text for s in segments] == ["Hello world", "second cue"]
        assert segments[0].start == pytest.approx(0.0)
        assert segments[0].duration == pytest.approx(1.2)
        assert segments[1].start == pytest.approx(1.5)

    def test_spacing_and_newline_events_are_dropped(self) -> None:
        assert len(parse_json3(JSON3)) == 2

    def test_empty_payload_yields_nothing(self) -> None:
        assert parse_json3('{"events": []}') == []
        assert parse_json3("{}") == []


class TestParseVtt:
    def test_arabic_cues_parse_with_correct_times(self) -> None:
        segments = parse_vtt(VTT)
        assert [s.text for s in segments] == ["مرحبا بكم", "في هذا الفيديو"]
        assert segments[0].start == pytest.approx(1.0)
        assert segments[0].duration == pytest.approx(3.0)

    def test_rolling_duplicates_are_collapsed(self) -> None:
        """Auto-captions repeat lines; naive parsing says everything twice."""
        assert [s.text for s in parse_vtt(VTT_ROLLING)] == ["first line", "second line"]

    def test_inline_tags_and_karaoke_timings_are_stripped(self) -> None:
        assert parse_vtt(VTT_TAGGED)[0].text == "hello there"

    def test_srt_comma_decimals_are_accepted(self) -> None:
        srt = "1\n00:00:01,500 --> 00:00:03,000\nhi there\n"
        segments = parse_vtt(srt)
        assert segments[0].start == pytest.approx(1.5)
        assert segments[0].text == "hi there"

    def test_header_only_file_yields_nothing(self) -> None:
        assert parse_vtt("WEBVTT\n\n") == []


class TestFileSelection:
    def test_json3_is_detected_by_extension(self, tmp_path) -> None:
        path = tmp_path / "abc12345678.en.json3"
        path.write_text(JSON3, encoding="utf-8")
        assert len(parse_subtitle_file(path)) == 2

    def test_vtt_is_detected_by_extension(self, tmp_path) -> None:
        path = tmp_path / "abc12345678.ar.vtt"
        path.write_text(VTT, encoding="utf-8")
        assert len(parse_subtitle_file(path)) == 2

    def test_unknown_extension_falls_back_to_cue_parsing(self, tmp_path) -> None:
        path = tmp_path / "abc12345678.en.unknown"
        path.write_text(VTT, encoding="utf-8")
        assert len(parse_subtitle_file(path)) == 2

    def test_language_is_read_from_the_filename(self, tmp_path) -> None:
        assert _language_from_filename(tmp_path / "abc.ar.json3") == "ar"
        assert _language_from_filename(tmp_path / "abc.en-GB.vtt") == "en-GB"
        assert _language_from_filename(tmp_path / "abc") is None

    def test_target_language_wins_over_format(self, tmp_path) -> None:
        en_json = tmp_path / "v.en.json3"
        ar_vtt = tmp_path / "v.ar.vtt"
        assert _best_file([en_json, ar_vtt], "ar") == ar_vtt

    def test_json3_wins_within_the_same_language(self, tmp_path) -> None:
        vtt = tmp_path / "v.ar.vtt"
        json3 = tmp_path / "v.ar.json3"
        assert _best_file([vtt, json3], "ar") == json3


class TestLanguagePriority:
    def test_arabic_requests_arabic_then_english_pivot(self) -> None:
        assert _language_priority("ar") == ["ar", "ar-.*", "en", "en-.*"]

    def test_english_does_not_duplicate_itself(self) -> None:
        assert _language_priority("en") == ["en", "en-.*"]


class TestAvailability:
    def test_enabled_by_default(self) -> None:
        assert YtDlpCaptionsSource(Config()).available

    def test_can_be_switched_off(self) -> None:
        config = Config()
        config.captions.enabled_ytdlp = False
        source = YtDlpCaptionsSource(config)
        assert not source.available
        assert "ENABLE_YTDLP_CAPTIONS" in source.unavailable_reason
