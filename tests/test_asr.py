"""Speech-recognition tier: backend routing, registry, and gap tolerance."""

from __future__ import annotations

from pathlib import Path

import pytest

from youtube_summarizer.asr import BACKEND_REGISTRY, build_backend
from youtube_summarizer.asr.base import ASRBackend, ASRResult
from youtube_summarizer.asr.elevenlabs_scribe import _group_words
from youtube_summarizer.audio import AudioChunk
from youtube_summarizer.config import ASRConfig, Config
from youtube_summarizer.errors import (
    ASRKeyRejected,
    ConfigurationError,
    NoSpeechDetected,
    TranscriptionFailed,
)
from youtube_summarizer.models import Segment, VideoMetadata
from youtube_summarizer.pricing import asr_cost_usd
from youtube_summarizer.sources.speech_recognition import (
    MIN_CHUNK_SUCCESS_RATIO,
    SpeechRecognitionSource,
)


class TestBackendRegistry:
    def test_builds_each_known_provider(self) -> None:
        config = ASRConfig()
        for provider in BACKEND_REGISTRY:
            backend = build_backend(f"{provider}:some-model", config)
            assert backend.model == "some-model"

    def test_rejects_an_id_without_a_model(self) -> None:
        with pytest.raises(ConfigurationError, match="provider:model"):
            build_backend("groq", ASRConfig())

    def test_rejects_an_unknown_provider(self) -> None:
        with pytest.raises(ConfigurationError, match="Unknown ASR provider"):
            build_backend("acme:model", ASRConfig())


class TestLanguageRouting:
    """Arabic must not be sent to a model that scores ~37% WER on it."""

    def test_arabic_gets_the_arabic_preference_list(self) -> None:
        config = ASRConfig()
        assert config.backends_for("ar") == config.arabic_backends
        assert config.backends_for("ar-EG") == config.arabic_backends
        assert config.backends_for("AR") == config.arabic_backends

    def test_everything_else_gets_the_default_list(self) -> None:
        config = ASRConfig()
        assert config.backends_for("en") == config.backends
        assert config.backends_for(None) == config.backends

    def test_arabic_prefers_scribe_over_whisper(self) -> None:
        assert ASRConfig().arabic_backends[0].startswith("elevenlabs:")

    def test_english_prefers_the_cheapest_credible_model(self) -> None:
        assert ASRConfig().backends[0] == "groq:whisper-large-v3-turbo"


class TestPricing:
    def test_turbo_is_priced_at_four_cents_an_hour(self) -> None:
        assert asr_cost_usd("groq:whisper-large-v3-turbo", 3600) == pytest.approx(0.04)

    def test_groq_bills_a_ten_second_minimum(self) -> None:
        """A 3 s chunk still costs 10 s, which matters for chunked long videos."""
        three_seconds = asr_cost_usd("groq:whisper-large-v3-turbo", 3.0)
        ten_seconds = asr_cost_usd("groq:whisper-large-v3-turbo", 10.0)
        assert three_seconds == pytest.approx(ten_seconds)

    def test_scribe_is_five_times_turbo(self) -> None:
        scribe = asr_cost_usd("elevenlabs:scribe_v3", 3600)
        turbo = asr_cost_usd("groq:whisper-large-v3-turbo", 3600)
        assert scribe == pytest.approx(turbo * 5)

    def test_local_inference_has_no_api_cost(self) -> None:
        assert asr_cost_usd("local:faster-whisper", 7200) == 0.0

    def test_an_unpriced_backend_does_not_raise(self) -> None:
        assert asr_cost_usd("acme:model", 3600) == 0.0

    def test_a_ninety_minute_video_on_turbo_costs_six_cents(self) -> None:
        assert asr_cost_usd("groq:whisper-large-v3-turbo", 90 * 60) == pytest.approx(0.06)


class FakeBackend(ASRBackend):
    """A backend whose per-chunk behaviour the test dictates."""

    def __init__(
        self,
        config: ASRConfig,
        backend_id: str = "fake:model",
        *,
        fail_indices: set[int] | None = None,
        fail_all: bool = False,
        empty_indices: set[int] | None = None,
        empty_all: bool = False,
        usable: bool = True,
    ) -> None:
        super().__init__(config, backend_id)
        self._fail_indices = fail_indices or set()
        self._fail_all = fail_all
        self._empty_indices = empty_indices or set()
        self._empty_all = empty_all
        self._usable = usable
        self.calls = 0

    @property
    def available(self) -> bool:
        return self._usable

    def transcribe(self, path: Path, language: str | None, duration_s: float) -> ASRResult:
        index = self.calls
        self.calls += 1
        if self._fail_all or index in self._fail_indices:
            raise TranscriptionFailed(f"chunk {index} refused")
        if self._empty_all or index in self._empty_indices:
            # Processed fine, found no speech.
            return ASRResult(segments=[], language=language, cost_usd=0.01)
        return ASRResult(
            segments=[Segment(start=0.0, duration=5.0, text=f"chunk {index} text")],
            language=language or "en",
            cost_usd=0.01,
        )


def make_chunks(count: int, length: float = 600.0) -> list[AudioChunk]:
    return [
        AudioChunk(
            path=Path(f"/tmp/fake_{index}.flac"),
            index=index,
            start_s=index * length,
            duration_s=length,
            keep_from_s=index * length,
            keep_until_s=(index + 1) * length,
        )
        for index in range(count)
    ]


class TestChunkFailureTolerance:
    """One bad chunk must not cost 89 good minutes -- but a mostly-empty
    transcript must not be passed off as complete either."""

    @pytest.fixture
    def source(self) -> SpeechRecognitionSource:
        return SpeechRecognitionSource(Config())

    def test_a_single_failed_chunk_leaves_a_gap_but_keeps_the_run(self, source) -> None:
        backend = FakeBackend(ASRConfig(), fail_indices={3})
        transcript = source._transcribe_with(
            backend, make_chunks(10), VideoMetadata(video_id="abc"), 6000.0, "en"
        )
        assert len(transcript.segments) == 9
        assert transcript.cost_usd == pytest.approx(0.09)

    def test_a_rejected_key_stops_at_the_first_chunk(self, source) -> None:
        class RejectingBackend(FakeBackend):
            def transcribe(self, path, language, duration_s):
                self.calls += 1
                raise ASRKeyRejected("Acme rejected the API key. Check ACME_API_KEY in .env.")

        backend = RejectingBackend(ASRConfig())
        with pytest.raises(ASRKeyRejected):
            source._transcribe_with(
                backend, make_chunks(10), VideoMetadata(video_id="abc"), 6000.0, "en"
            )
        assert backend.calls == 1

    def test_every_chunk_failing_says_why(self, source) -> None:
        backend = FakeBackend(ASRConfig(), fail_all=True)
        with pytest.raises(TranscriptionFailed, match="chunk 2 refused"):
            source._transcribe_with(
                backend, make_chunks(3), VideoMetadata(video_id="abc"), 1800.0, "en"
            )

    def test_too_many_failed_chunks_fails_the_run(self, source) -> None:
        backend = FakeBackend(ASRConfig(), fail_indices={0, 1, 2, 3, 4})
        with pytest.raises(TranscriptionFailed, match="too many gaps"):
            source._transcribe_with(
                backend, make_chunks(10), VideoMetadata(video_id="abc"), 6000.0, "en"
            )

    def test_the_threshold_is_the_documented_one(self, source) -> None:
        """7 of 10 passes, 6 of 10 does not."""
        assert MIN_CHUNK_SUCCESS_RATIO == 0.7

        ok = FakeBackend(ASRConfig(), fail_indices={0, 1, 2})
        transcript = source._transcribe_with(
            ok, make_chunks(10), VideoMetadata(video_id="abc"), 6000.0, "en"
        )
        assert len(transcript.segments) == 7

        not_ok = FakeBackend(ASRConfig(), fail_indices={0, 1, 2, 3})
        with pytest.raises(TranscriptionFailed):
            source._transcribe_with(
                not_ok, make_chunks(10), VideoMetadata(video_id="abc"), 6000.0, "en"
            )

    def test_every_chunk_failing_is_reported_distinctly(self, source) -> None:
        backend = FakeBackend(ASRConfig(), fail_all=True)
        with pytest.raises(TranscriptionFailed, match="every chunk"):
            source._transcribe_with(
                backend, make_chunks(4), VideoMetadata(video_id="abc"), 2400.0, "en"
            )

    def test_segments_are_placed_on_the_absolute_timeline(self, source) -> None:
        backend = FakeBackend(ASRConfig())
        transcript = source._transcribe_with(
            backend, make_chunks(3), VideoMetadata(video_id="abc"), 1800.0, "en"
        )
        assert [s.start for s in transcript.segments] == [0.0, 600.0, 1200.0]

    def test_cost_accumulates_across_chunks(self, source) -> None:
        backend = FakeBackend(ASRConfig())
        transcript = source._transcribe_with(
            backend, make_chunks(12), VideoMetadata(video_id="abc"), 7200.0, "en"
        )
        assert transcript.cost_usd == pytest.approx(0.12)
        assert transcript.billed_audio_s == 7200.0


class TestEmptyIsNotFailure:
    """A backend that ran fine and heard nothing is reporting a speechless
    video, not a provider outage. Conflating the two produces either a
    fabricated summary or a misleading "all sources failed"."""

    @pytest.fixture
    def source(self) -> SpeechRecognitionSource:
        return SpeechRecognitionSource(Config())

    def test_all_chunks_empty_is_a_no_speech_verdict(self, source) -> None:
        backend = FakeBackend(ASRConfig(), empty_all=True)
        with pytest.raises(NoSpeechDetected, match="No speech was detected"):
            source._transcribe_with(
                backend, make_chunks(5), VideoMetadata(video_id="abc"), 3000.0, "en"
            )

    def test_no_speech_is_fatal_so_other_backends_are_not_tried(self, source) -> None:
        """Silence is a property of the audio; a second model costs time to agree."""
        from youtube_summarizer.errors import FatalVideoError, SourceUnavailable

        assert issubclass(NoSpeechDetected, FatalVideoError)
        assert not issubclass(NoSpeechDetected, SourceUnavailable)

    def test_partial_silence_is_fine(self, source) -> None:
        """A talk with a long silent intro is still a talk."""
        backend = FakeBackend(ASRConfig(), empty_indices={0, 1})
        transcript = source._transcribe_with(
            backend, make_chunks(5), VideoMetadata(video_id="abc"), 3000.0, "en"
        )
        assert len(transcript.segments) == 3

    def test_empty_chunks_still_count_as_processed_for_the_gap_ratio(self, source) -> None:
        """Silence is not a gap: 3 empty + 2 real is complete coverage, not 40%."""
        backend = FakeBackend(ASRConfig(), empty_indices={0, 1, 2})
        transcript = source._transcribe_with(
            backend, make_chunks(5), VideoMetadata(video_id="abc"), 3000.0, "en"
        )
        assert len(transcript.segments) == 2

    def test_errors_and_silence_are_distinguished(self, source) -> None:
        """All-erroring reports a backend failure, all-empty reports no speech."""
        with pytest.raises(TranscriptionFailed):
            source._transcribe_with(
                FakeBackend(ASRConfig(), fail_all=True),
                make_chunks(3),
                VideoMetadata(video_id="abc"),
                1800.0,
                "en",
            )
        with pytest.raises(NoSpeechDetected):
            source._transcribe_with(
                FakeBackend(ASRConfig(), empty_all=True),
                make_chunks(3),
                VideoMetadata(video_id="abc"),
                1800.0,
                "en",
            )


class TestBackendSelection:
    def test_unconfigured_backends_are_filtered_out(self) -> None:
        """No keys set, so only the local backend can be a candidate."""
        config = Config()
        config.asr.groq_api_key = None
        config.asr.elevenlabs_api_key = None
        source = SpeechRecognitionSource(config)
        candidates = source._candidate_backends("en")
        assert all(b.backend_id.startswith("local:") for b in candidates)

    def test_a_configured_key_makes_its_backend_a_candidate(self) -> None:
        config = Config()
        config.asr.groq_api_key = "test-key"
        source = SpeechRecognitionSource(config)
        ids = [b.backend_id for b in source._candidate_backends("en")]
        assert "groq:whisper-large-v3-turbo" in ids

    def test_unknown_backend_ids_are_skipped_not_fatal(self) -> None:
        config = Config()
        config.asr.backends = ["acme:nope", "local:faster-whisper"]
        source = SpeechRecognitionSource(config)
        # Should not raise; the bad id is logged and dropped.
        source._candidate_backends("en")

    def test_the_tier_is_off_when_disabled(self) -> None:
        config = Config()
        config.asr.enabled = False
        source = SpeechRecognitionSource(config)
        assert not source.available
        assert "ENABLE_SPEECH_RECOGNITION" in source.unavailable_reason


class TestScribeWordGrouping:
    """Scribe returns words, not segments; grouping them is on us."""

    def test_spacing_tokens_become_separators_not_text(self) -> None:
        words = [
            {"text": "hello", "start": 0.0, "end": 0.5, "type": "word"},
            {"text": " ", "start": 0.5, "end": 0.6, "type": "spacing"},
            {"text": "world", "start": 0.6, "end": 1.0, "type": "word"},
        ]
        segments = _group_words(words)
        assert len(segments) == 1
        assert segments[0].text == "hello world"

    def test_a_sentence_ending_closes_the_segment(self) -> None:
        words = [
            {"text": "One.", "start": 0.0, "end": 0.5, "type": "word"},
            {"text": "Two.", "start": 0.6, "end": 1.0, "type": "word"},
        ]
        assert len(_group_words(words)) == 2

    def test_arabic_sentence_punctuation_closes_the_segment(self) -> None:
        words = [
            {"text": "مرحبا؟", "start": 0.0, "end": 0.5, "type": "word"},
            {"text": "نعم", "start": 0.6, "end": 1.0, "type": "word"},
        ]
        assert len(_group_words(words)) == 2

    def test_a_long_pause_closes_the_segment(self) -> None:
        words = [
            {"text": "before", "start": 0.0, "end": 0.5, "type": "word"},
            {"text": "after", "start": 5.0, "end": 5.5, "type": "word"},
        ]
        segments = _group_words(words)
        assert [s.text for s in segments] == ["before", "after"]

    def test_segment_timings_span_their_words(self) -> None:
        words = [
            {"text": "a", "start": 2.0, "end": 2.5, "type": "word"},
            {"text": "b", "start": 2.5, "end": 4.0, "type": "word"},
        ]
        segment = _group_words(words)[0]
        assert segment.start == pytest.approx(2.0)
        assert segment.end == pytest.approx(4.0)

    def test_audio_events_are_kept_so_music_stays_visible(self) -> None:
        """A music-only video must still trip the speechless check downstream."""
        words = [{"text": "(music)", "start": 0.0, "end": 9.0, "type": "audio_event"}]
        assert _group_words(words)[0].text == "(music)"

    def test_an_empty_word_list_yields_nothing(self) -> None:
        assert _group_words([]) == []

    def test_adjacent_words_are_separated_without_spacing_tokens(self) -> None:
        """Arabic carries no visual word break, so a missing separator turns the
        whole line into one unreadable run of joined letters."""
        words = [
            {"text": "ولكن", "start": 0.0, "end": 0.2, "type": "word"},
            {"text": "لو", "start": 0.2, "end": 0.4, "type": "word"},
            {"text": "كنت", "start": 0.4, "end": 0.6, "type": "word"},
        ]
        assert _group_words(words)[0].text == "ولكن لو كنت"

    def test_latin_words_are_separated_without_spacing_tokens(self) -> None:
        words = [
            {"text": "hello", "start": 0.0, "end": 0.2, "type": "word"},
            {"text": "world", "start": 0.2, "end": 0.4, "type": "word"},
        ]
        assert _group_words(words)[0].text == "hello world"

    @pytest.mark.parametrize("mark", [",", ".", "؟", "،", "؛"])
    def test_punctuation_attaches_to_the_previous_word(self, mark: str) -> None:
        words = [
            {"text": "نعم", "start": 0.0, "end": 0.2, "type": "word"},
            {"text": mark, "start": 0.2, "end": 0.3, "type": "word"},
        ]
        assert _group_words(words)[0].text == f"نعم{mark}"

    def test_repeated_spacing_tokens_do_not_double_the_separator(self) -> None:
        words = [
            {"text": "a", "start": 0.0, "end": 0.1, "type": "word"},
            {"text": " ", "start": 0.1, "end": 0.1, "type": "spacing"},
            {"text": " ", "start": 0.1, "end": 0.2, "type": "spacing"},
            {"text": "b", "start": 0.2, "end": 0.3, "type": "word"},
        ]
        assert _group_words(words)[0].text == "a b"
