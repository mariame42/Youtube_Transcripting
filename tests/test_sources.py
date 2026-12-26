"""Per-source logic: track selection, error mapping, and payload parsing."""

from __future__ import annotations

import pytest
from youtube_transcript_api._errors import (
    AgeRestricted,
    IpBlocked,
    NoTranscriptFound,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
    VideoUnplayable,
)

from youtube_summarizer.config import Config
from youtube_summarizer.errors import (
    BlockedByYouTube,
    CaptionsUnavailable,
    NoSpeechDetected,
    VideoAgeRestricted,
    VideoPrivate,
    VideoRemoved,
)
from youtube_summarizer.sources.supadata import SupadataSource
from youtube_summarizer.sources.transcriptyt import TranscriptYTSource
from youtube_summarizer.sources.youtube_captions import YouTubeCaptionsSource

VIDEO_ID = "dQw4w9WgXcQ"


class FakeTrack:
    """Stands in for youtube_transcript_api's Transcript metadata object."""

    def __init__(self, language_code: str, is_generated: bool) -> None:
        self.language_code = language_code
        self.is_generated = is_generated

    def __repr__(self) -> str:
        kind = "auto" if self.is_generated else "manual"
        return f"<{self.language_code}/{kind}>"


class TestCaptionTrackSelection:
    """Manual beats auto; the requested language beats everything."""

    @pytest.fixture
    def source(self) -> YouTubeCaptionsSource:
        return YouTubeCaptionsSource(Config())

    def test_prefers_manual_captions_in_the_target_language(self, source) -> None:
        tracks = [
            FakeTrack("en", is_generated=True),
            FakeTrack("ar", is_generated=False),
            FakeTrack("ar", is_generated=True),
        ]
        assert source._select_track(tracks, "ar") == tracks[1]

    def test_falls_back_to_auto_captions_in_the_target_language(self, source) -> None:
        tracks = [FakeTrack("en", is_generated=False), FakeTrack("ar", is_generated=True)]
        assert source._select_track(tracks, "ar") == tracks[1]

    def test_prefers_manual_in_another_language_over_auto_in_another(self, source) -> None:
        """Clean source text translates better than noisy auto-captions."""
        tracks = [FakeTrack("fr", is_generated=True), FakeTrack("de", is_generated=False)]
        assert source._select_track(tracks, "ar") == tracks[1]

    def test_regional_variants_count_as_the_target_language(self, source) -> None:
        tracks = [FakeTrack("en", is_generated=False), FakeTrack("ar-EG", is_generated=True)]
        assert source._select_track(tracks, "ar") == tracks[1]

    def test_english_is_the_preferred_pivot_among_equals(self, source) -> None:
        tracks = [
            FakeTrack("fr", is_generated=True),
            FakeTrack("en", is_generated=True),
            FakeTrack("de", is_generated=True),
        ]
        assert source._select_track(tracks, "ar") == tracks[1]

    def test_no_tracks_at_all_selects_nothing(self, source) -> None:
        assert source._select_track([], "en") is None


class TestCaptionErrorMapping:
    """Library exceptions must land on the right side of the fatal split."""

    @pytest.fixture
    def source(self) -> YouTubeCaptionsSource:
        return YouTubeCaptionsSource(Config())

    @pytest.mark.parametrize("exc_cls", [RequestBlocked, IpBlocked])
    def test_ip_blocks_are_recoverable(self, source, exc_cls) -> None:
        mapped = source._translate_error(exc_cls(VIDEO_ID))
        assert isinstance(mapped, BlockedByYouTube)

    def test_disabled_captions_are_recoverable(self, source) -> None:
        """No captions here just means the next tier should try."""
        mapped = source._translate_error(TranscriptsDisabled(VIDEO_ID))
        assert isinstance(mapped, CaptionsUnavailable)

    def test_no_track_in_the_requested_language_is_recoverable(self, source) -> None:
        mapped = source._translate_error(
            NoTranscriptFound(VIDEO_ID, requested_language_codes=["ar"], transcript_data={})
        )
        assert isinstance(mapped, CaptionsUnavailable)

    def test_unavailable_video_is_fatal(self, source) -> None:
        assert isinstance(source._translate_error(VideoUnavailable(VIDEO_ID)), VideoRemoved)

    def test_age_restriction_is_fatal(self, source) -> None:
        assert isinstance(source._translate_error(AgeRestricted(VIDEO_ID)), VideoAgeRestricted)

    def test_unplayable_reason_is_classified_as_private(self, source) -> None:
        """The playability reason is where private videos actually surface."""
        exc = VideoUnplayable(VIDEO_ID, reason="Private video", sub_reasons=[])
        assert isinstance(source._translate_error(exc), VideoPrivate)

    def test_unplayable_with_an_unknown_reason_stays_recoverable(self, source) -> None:
        exc = VideoUnplayable(VIDEO_ID, reason="Something new", sub_reasons=[])
        assert isinstance(source._translate_error(exc), CaptionsUnavailable)

    def test_unplayable_sub_reasons_are_searched_too(self, source) -> None:
        exc = VideoUnplayable(
            VIDEO_ID,
            reason="Video unavailable",
            sub_reasons=["This video has been removed by the uploader"],
        )
        assert isinstance(source._translate_error(exc), VideoRemoved)


class TestSupadataPayloadParsing:
    """Their offsets are milliseconds; ours are seconds. Get this wrong and
    every timestamp in a 1 h video is off by a factor of 1000."""

    def test_offsets_are_converted_from_milliseconds(self) -> None:
        segments = SupadataSource._to_segments(
            [
                {"text": "hello", "offset": 0, "duration": 1500, "lang": "en"},
                {"text": "world", "offset": 90_000, "duration": 2000, "lang": "en"},
            ]
        )
        assert segments[0].start == pytest.approx(0.0)
        assert segments[0].duration == pytest.approx(1.5)
        assert segments[1].start == pytest.approx(90.0)
        assert segments[1].timestamp == "1:30"

    def test_blank_chunks_are_dropped(self) -> None:
        segments = SupadataSource._to_segments(
            [
                {"text": "  ", "offset": 0, "duration": 1000},
                {"text": "real", "offset": 1000, "duration": 1000},
            ]
        )
        assert [s.text for s in segments] == ["real"]

    def test_chunks_are_sorted_by_time(self) -> None:
        segments = SupadataSource._to_segments(
            [
                {"text": "second", "offset": 5000, "duration": 1000},
                {"text": "first", "offset": 1000, "duration": 1000},
            ]
        )
        assert [s.text for s in segments] == ["first", "second"]

    def test_missing_fields_default_to_zero(self) -> None:
        segments = SupadataSource._to_segments([{"text": "no timing"}])
        assert segments[0].start == 0.0
        assert segments[0].duration == 0.0

    def test_a_plain_string_payload_still_yields_text(self) -> None:
        segments = SupadataSource._to_segments("just one block of text")
        assert segments[0].text == "just one block of text"

    def test_empty_content_list_yields_nothing(self) -> None:
        """Documented as "no speech detected"; the source turns this into an error."""
        assert SupadataSource._to_segments([]) == []


class TestTranscriptYTPayloadParsing:
    def test_timings_stay_in_seconds(self) -> None:
        segments = TranscriptYTSource._to_segments(
            [
                {"text": "hello", "start": 0.24, "duration": 3.84},
                {"text": "world", "start": 90.0, "end": 92.5},
            ]
        )
        assert segments[0].start == pytest.approx(0.24)
        assert segments[0].duration == pytest.approx(3.84)
        assert segments[1].duration == pytest.approx(2.5)
        assert segments[1].timestamp == "1:30"

    def test_blank_chunks_are_dropped(self) -> None:
        segments = TranscriptYTSource._to_segments(
            [{"text": "  ", "start": 0}, {"text": "real", "start": 1, "duration": 1}]
        )
        assert [s.text for s in segments] == ["real"]


class TestSourceAvailability:
    def test_supadata_is_unavailable_without_a_key(self) -> None:
        config = Config()
        config.supadata.api_key = None
        source = SupadataSource(config)
        assert not source.available
        assert "SUPADATA_API_KEY" in source.unavailable_reason

    def test_supadata_is_available_with_a_key(self) -> None:
        config = Config()
        config.supadata.api_key = "test-key"
        assert SupadataSource(config).available

    def test_disabling_a_tier_reports_the_flag_that_did_it(self) -> None:
        config = Config()
        config.supadata.api_key = "test-key"
        config.supadata.enabled = False
        source = SupadataSource(config)
        assert not source.available
        assert "ENABLE_THIRD_PARTY_API" in source.unavailable_reason

    def test_captions_tier_needs_no_credentials(self) -> None:
        assert YouTubeCaptionsSource(Config()).available

    def test_transcriptyt_is_unavailable_without_a_key(self) -> None:
        config = Config()
        config.transcriptyt.api_key = None
        source = TranscriptYTSource(config)
        assert not source.available
        assert "TRANSCRIPTYT_API_KEY" in source.unavailable_reason

    def test_transcriptyt_is_available_with_a_key(self) -> None:
        config = Config()
        config.transcriptyt.api_key = "test-key"
        assert TranscriptYTSource(config).available


class TestSpeechlessIsFatalNotRecoverable:
    def test_no_speech_detected_stops_the_chain(self) -> None:
        """Running ASR over audio a provider already found silent wastes minutes."""
        from youtube_summarizer.errors import FatalVideoError, SourceUnavailable

        assert issubclass(NoSpeechDetected, FatalVideoError)
        assert not issubclass(NoSpeechDetected, SourceUnavailable)


class TestSupadataProvenance:
    """Supadata reports no manual/auto distinction, so we must not invent one."""

    def test_native_mode_reports_unknown_provenance(self) -> None:
        from youtube_summarizer.models import Segment, TextSource, Transcript

        t = Transcript(
            video_id="abc12345678",
            segments=[Segment(start=0.0, duration=1.0, text="x")],
            language="ar",
            source=TextSource.THIRD_PARTY_API,
            provider="supadata:native",
            is_generated=None,
        )
        assert t.as_dict(include_segments=False)["provenance"] == "unknown"

    def test_cli_says_so_rather_than_claiming_manual_captions(self) -> None:
        from youtube_summarizer.cli import _provenance

        assert _provenance(None) == " (provenance not reported by this provider)"
        assert _provenance(True) == " (auto-generated)"
        assert _provenance(False) == " (manual captions)"
