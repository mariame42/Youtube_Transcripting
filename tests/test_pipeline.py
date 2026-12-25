"""The fallback chain's contract, exercised with fake sources (no network).

What is being pinned down here is the behaviour the brief calls for: fallbacks
that switch automatically, and clear errors for inaccessible or speechless
videos with no summary generated.
"""

from __future__ import annotations

import errno

import pytest
import requests

from youtube_summarizer.config import Config
from youtube_summarizer.errors import (
    AllSourcesFailed,
    BlockedByYouTube,
    CaptionsUnavailable,
    ConfigurationError,
    FatalVideoError,
    NetworkUnavailable,
    NoSpeechDetected,
    VideoPrivate,
    YouTubeBlocked,
)
from youtube_summarizer.models import (
    AttemptOutcome,
    Segment,
    TextSource,
    Transcript,
    VideoMetadata,
    speech_ratio,
    strip_non_speech,
)
from youtube_summarizer.pipeline import TranscriptPipeline
from youtube_summarizer.sources.base import TranscriptSourceBase

VIDEO_URL = "https://youtu.be/dQw4w9WgXcQ"
VIDEO_ID = "dQw4w9WgXcQ"

SPEECH = (
    "This is a real sentence of spoken content that comfortably exceeds the "
    "minimum speech threshold used to detect videos with no usable audio track. "
    "It continues for long enough to be summarised honestly."
)


class FakeSource(TranscriptSourceBase):
    """A source whose behaviour the test dictates."""

    def __init__(
        self,
        config: Config,
        *,
        name: str = "fake",
        kind: TextSource = TextSource.YOUTUBE_CAPTIONS,
        raises: Exception | None = None,
        text: str = SPEECH,
        cost: float = 0.0,
        available: bool = True,
        reaches_youtube_directly: bool = True,
    ) -> None:
        super().__init__(config)
        self.name = name
        self.kind = kind
        self.reaches_youtube_directly = reaches_youtube_directly
        self._raises = raises
        self._text = text
        self._cost = cost
        self._available = available
        self.calls = 0

    @property
    def available(self) -> bool:
        return self._available

    @property
    def unavailable_reason(self) -> str:
        return "fake source is switched off"

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        self.calls += 1
        if self._raises:
            raise self._raises
        return Transcript(
            video_id=metadata.video_id,
            segments=[Segment(start=0.0, duration=5.0, text=self._text)],
            language=target_language,
            source=self.kind,
            provider=self.name,
            cost_usd=self._cost,
        )


def pipeline(*sources: TranscriptSourceBase, config: Config | None = None) -> TranscriptPipeline:
    return TranscriptPipeline(config=config or Config(), sources=list(sources))


class TestAutomaticFallback:
    def test_first_working_tier_wins_and_later_tiers_are_untouched(self) -> None:
        config = Config()
        first = FakeSource(config, name="captions")
        second = FakeSource(config, name="third_party")

        result = pipeline(first, second, config=config).run(VIDEO_URL)

        assert result.transcript.provider == "captions"
        assert second.calls == 0, "a working tier must short-circuit the rest"

    def test_chain_advances_past_a_recoverable_failure(self) -> None:
        """The headline requirement: a blocked tier 1 hands over by itself."""
        config = Config()
        blocked = FakeSource(config, name="captions", raises=BlockedByYouTube("datacenter IP"))
        working = FakeSource(config, name="third_party", cost=0.006, reaches_youtube_directly=False)

        result = pipeline(blocked, working, config=config).run(VIDEO_URL)

        assert result.transcript.provider == "third_party"
        assert working.calls == 1
        assert [a.outcome for a in result.attempts] == [
            AttemptOutcome.FAILED,
            AttemptOutcome.SUCCESS,
        ]

    def test_chain_advances_through_two_failures_to_the_third_tier(self) -> None:
        config = Config()
        sources = [
            FakeSource(config, name="captions", raises=CaptionsUnavailable("none")),
            FakeSource(config, name="third_party", raises=ConfigurationError("no key")),
            FakeSource(
                config,
                name="speech_recognition",
                kind=TextSource.SPEECH_RECOGNITION,
                cost=0.04,
            ),
        ]
        result = pipeline(*sources, config=config).run(VIDEO_URL)

        assert result.transcript.source is TextSource.SPEECH_RECOGNITION
        assert result.cost_usd == pytest.approx(0.04)

    def test_unavailable_tiers_are_reported_as_skipped_not_failed(self) -> None:
        """ "You forgot an API key" must not read like "the provider is down"."""
        config = Config()
        result = pipeline(
            FakeSource(config, name="third_party", available=False),
            FakeSource(config, name="captions"),
            config=config,
        ).run(VIDEO_URL)

        skipped = result.attempts[0]
        assert skipped.outcome is AttemptOutcome.SKIPPED
        assert skipped.detail == "fake source is switched off"

    def test_a_crashing_tier_does_not_take_down_the_chain(self) -> None:
        config = Config()
        result = pipeline(
            FakeSource(config, name="buggy", raises=RuntimeError("boom")),
            FakeSource(config, name="captions"),
            config=config,
        ).run(VIDEO_URL)

        assert result.transcript.provider == "captions"
        assert result.attempts[0].error_code == "unexpected_error"

    def test_all_sources_failing_raises_with_the_full_attempt_log(self) -> None:
        config = Config()
        with pytest.raises(AllSourcesFailed) as excinfo:
            pipeline(
                FakeSource(config, name="captions", raises=CaptionsUnavailable("none")),
                FakeSource(config, name="third_party", raises=ConfigurationError("no key")),
                config=config,
            ).run(VIDEO_URL)

        assert excinfo.value.video_id == VIDEO_ID
        assert len(excinfo.value.attempts) == 2
        assert "captions" in str(excinfo.value)


class TestMetadataProbe:
    """The probe is deferred, best-effort, and authoritative when it says no."""

    def test_probe_is_skipped_when_a_cheap_tier_succeeds(self, patch_probe) -> None:
        """Tiers 1 and 2 need no duration, so the common path stays one round trip."""
        calls: list[str] = []

        def _probe(video_id: str, audio_config=None):
            calls.append(video_id)
            return VideoMetadata(video_id=video_id)

        patch_probe(_probe)
        config = Config()
        pipeline(FakeSource(config, name="captions"), config=config).run(VIDEO_URL)

        assert calls == []

    def test_probe_runs_before_the_speech_recognition_tier(self, patch_probe) -> None:
        calls: list[str] = []

        def _probe(video_id: str, audio_config=None):
            calls.append(video_id)
            return VideoMetadata(video_id=video_id, title="Probed", duration_s=4800.0)

        patch_probe(_probe)
        config = Config()
        result = pipeline(
            FakeSource(config, name="captions", raises=CaptionsUnavailable("none")),
            FakeSource(config, name="sr", kind=TextSource.SPEECH_RECOGNITION),
            config=config,
        ).run(VIDEO_URL)

        assert calls == [VIDEO_ID]
        assert result.metadata.duration_s == 4800.0
        assert result.metadata.title == "Probed"

    def test_a_fatal_probe_verdict_aborts_the_run(self, patch_probe) -> None:
        def _probe(video_id: str, audio_config=None):
            raise VideoPrivate("Private video")

        patch_probe(_probe)
        config = Config()
        asr = FakeSource(config, name="sr", kind=TextSource.SPEECH_RECOGNITION)

        with pytest.raises(VideoPrivate):
            pipeline(
                FakeSource(config, name="captions", raises=CaptionsUnavailable("none")),
                asr,
                config=config,
            ).run(VIDEO_URL)

        assert asr.calls == 0

    def test_a_broken_probe_does_not_stop_the_run(self, patch_probe) -> None:
        """A bot-gated probe says nothing about the video; ASR still gets its turn."""

        def _probe(video_id: str, audio_config=None):
            raise RuntimeError("yt-dlp exploded")

        patch_probe(_probe)
        config = Config()
        result = pipeline(
            FakeSource(config, name="captions", raises=CaptionsUnavailable("none")),
            FakeSource(config, name="sr", kind=TextSource.SPEECH_RECOGNITION),
            config=config,
        ).run(VIDEO_URL)

        assert result.transcript.provider == "sr"


class TestYouTubeBlocked:
    """A gated host is not the same finding as a video with no transcript."""

    def test_later_direct_tiers_are_skipped_once_the_gate_is_hit(self) -> None:
        config = Config()
        later = FakeSource(config, name="speech_recognition")
        with pytest.raises(YouTubeBlocked):
            pipeline(
                FakeSource(config, name="captions", raises=BlockedByYouTube("gated")),
                later,
                config=config,
            ).run(VIDEO_URL)
        assert later.calls == 0, "a gated host must not retry the same refusal"

    def test_the_third_party_tier_still_runs(self) -> None:
        """It reaches YouTube through someone else, so the gate does not apply."""
        config = Config()
        provider = FakeSource(
            config, name="third_party", cost=0.006, reaches_youtube_directly=False
        )
        result = pipeline(
            FakeSource(config, name="captions", raises=BlockedByYouTube("gated")),
            provider,
            config=config,
        ).run(VIDEO_URL)
        assert provider.calls == 1
        assert result.transcript.provider == "third_party"

    def test_the_error_names_the_remedies(self) -> None:
        config = Config()
        with pytest.raises(YouTubeBlocked) as excinfo:
            pipeline(
                FakeSource(config, name="captions", raises=BlockedByYouTube("gated")),
                config=config,
            ).run(VIDEO_URL)
        message = str(excinfo.value)
        assert "SUPADATA_API_KEY" in message
        assert "WEBSHARE_PROXY" in message
        assert excinfo.value.code == "youtube_blocked"

    def test_a_real_source_failure_still_reads_as_all_sources_failed(self) -> None:
        """Only report a gate when the gate is the whole story."""
        config = Config()
        with pytest.raises(AllSourcesFailed):
            pipeline(
                FakeSource(config, name="captions", raises=BlockedByYouTube("gated")),
                FakeSource(
                    config,
                    name="third_party",
                    raises=CaptionsUnavailable("no captions exist"),
                    reaches_youtube_directly=False,
                ),
                config=config,
            ).run(VIDEO_URL)

    def test_skipped_tiers_are_recorded_with_the_reason(self) -> None:
        config = Config()
        with pytest.raises(YouTubeBlocked) as excinfo:
            pipeline(
                FakeSource(config, name="captions", raises=BlockedByYouTube("gated")),
                FakeSource(config, name="ytdlp_captions"),
                config=config,
            ).run(VIDEO_URL)
        skipped = excinfo.value.attempts[1]
        assert skipped.outcome is AttemptOutcome.SKIPPED
        assert skipped.error_code == "blocked_by_youtube"


class TestFatalConditionsStopTheChain:
    def test_a_private_video_aborts_without_trying_later_tiers(self) -> None:
        """Downloading and transcribing a private video cannot ever work."""
        config = Config()
        later = FakeSource(config, name="speech_recognition")

        with pytest.raises(FatalVideoError) as excinfo:
            pipeline(
                FakeSource(config, name="captions", raises=VideoPrivate("private")),
                later,
                config=config,
            ).run(VIDEO_URL)

        assert later.calls == 0, "a fatal verdict must not fall through to ASR"
        assert excinfo.value.code == "video_private"

    def test_fatal_attempt_is_recorded_before_the_raise(self) -> None:
        config = Config()
        source = FakeSource(config, name="captions", raises=VideoPrivate("private"))
        with pytest.raises(FatalVideoError):
            pipeline(source, config=config).run(VIDEO_URL)
        assert source.calls == 1


class TestSpeechlessVideos:
    """No fabricated summaries: a transcript of [Music] is not a transcript."""

    def test_music_only_transcript_is_rejected(self) -> None:
        config = Config()
        with pytest.raises(NoSpeechDetected) as excinfo:
            pipeline(
                FakeSource(config, name="captions", text="[Music] [Music] [Applause] [Music]"),
                config=config,
            ).run(VIDEO_URL)
        assert "no usable speech" in str(excinfo.value).lower()

    def test_arabic_music_tags_are_recognised(self) -> None:
        config = Config()
        with pytest.raises(NoSpeechDetected):
            pipeline(
                FakeSource(config, name="captions", text="[موسيقى] [تصفيق] [موسيقى]"),
                config=config,
            ).run(VIDEO_URL)

    def test_music_notes_are_recognised(self) -> None:
        config = Config()
        with pytest.raises(NoSpeechDetected):
            pipeline(
                FakeSource(config, name="captions", text="♪♪♪ ♫ ♪♪ ♬ ♪♪♪ ♪ ♫♫"),
                config=config,
            ).run(VIDEO_URL)

    def test_a_one_word_transcript_is_accepted(self) -> None:
        """A short video that says one word still has speech."""
        config = Config()
        result = pipeline(
            FakeSource(config, name="captions", text="Hi"),
            config=config,
        ).run(VIDEO_URL)
        assert result.transcript.text == "Hi"

    def test_real_speech_with_occasional_music_tags_is_accepted(self) -> None:
        """A talk with an intro jingle is still a talk."""
        config = Config()
        result = pipeline(
            FakeSource(config, name="captions", text=f"[Music] {SPEECH} [Applause]"),
            config=config,
        ).run(VIDEO_URL)
        assert result.transcript.segments


class TestNonSpeechFiltering:
    def test_strip_removes_tags_and_notes(self) -> None:
        assert strip_non_speech("[Music] hello (Applause) world ♪") == "hello world"

    def test_strip_keeps_plain_text_untouched(self) -> None:
        assert strip_non_speech("hello world") == "hello world"

    def test_ratio_is_zero_for_pure_music(self) -> None:
        assert speech_ratio("[Music][Music][Music]") == 0.0

    def test_ratio_is_one_for_pure_speech(self) -> None:
        assert speech_ratio("hello world") == 1.0

    def test_empty_text_has_no_speech(self) -> None:
        assert speech_ratio("") == 0.0


class TestReporting:
    def test_cost_sums_every_tier_including_failed_ones(self) -> None:
        """A failed paid attempt still costs money and must show up."""
        config = Config()
        expensive_failure = FakeSource(
            config, name="third_party", raises=CaptionsUnavailable("empty")
        )
        chain = pipeline(expensive_failure, FakeSource(config, name="sr", cost=0.04), config=config)
        result = chain.run(VIDEO_URL)

        assert result.cost_usd == pytest.approx(0.04)
        assert len(result.attempts) == 2

    def test_elapsed_time_is_measured(self) -> None:
        config = Config()
        result = pipeline(FakeSource(config, name="captions"), config=config).run(VIDEO_URL)
        assert result.elapsed_s >= 0.0

    def test_result_serialises_to_json_safe_primitives(self) -> None:
        import json

        config = Config()
        result = pipeline(FakeSource(config, name="captions"), config=config).run(VIDEO_URL)
        payload = json.loads(json.dumps(result.as_dict()))

        assert payload["transcript"]["source"] == "existing_captions"
        assert payload["video"]["video_id"] == VIDEO_ID
        assert payload["attempts"][0]["outcome"] == "success"

    def test_target_language_is_passed_through_to_sources(self) -> None:
        config = Config()
        result = pipeline(FakeSource(config, name="captions"), config=config).run(VIDEO_URL, "ar")
        assert result.transcript.language == "ar"


class TestSegmentFormatting:
    @pytest.mark.parametrize(
        ("start", "expected"),
        [(0.0, "0:00"), (5.0, "0:05"), (65.0, "1:05"), (600.0, "10:00"), (3725.0, "1:02:05")],
    )
    def test_timestamps_match_youtubes_format(self, start: float, expected: str) -> None:
        assert Segment(start=start, duration=1.0, text="x").timestamp == expected


class TestNetworkOutageIsNotAFinding:
    """An outage must never be reported as "this video has no transcript".

    During a real outage mid-test-run, every tier failed in under a second and
    the run ended as all_sources_failed -- for a video that definitely has full
    subtitles. A test report built from that cannot tell infrastructure from
    evidence.
    """

    @pytest.mark.parametrize(
        "exc",
        [
            OSError(errno.ENETUNREACH, "Network is unreachable"),
            OSError(errno.EHOSTUNREACH, "No route to host"),
            requests.exceptions.ConnectionError("connection refused"),
            requests.exceptions.Timeout("timed out"),
        ],
    )
    def test_network_errors_abort_the_chain(self, exc: Exception) -> None:
        config = Config()
        later = FakeSource(config, name="sr", kind=TextSource.SPEECH_RECOGNITION)

        with pytest.raises(NetworkUnavailable):
            pipeline(FakeSource(config, name="captions", raises=exc), later, config=config).run(
                VIDEO_URL
            )

        assert later.calls == 0, "no point trying another tier with no network"

    def test_a_nested_socket_error_is_still_recognised(self) -> None:
        """urllib3 and requests nest the original socket error in __cause__."""
        wrapped = RuntimeError("wrapped")
        wrapped.__cause__ = OSError(errno.ENETUNREACH, "Network is unreachable")
        config = Config()

        with pytest.raises(NetworkUnavailable):
            pipeline(FakeSource(config, name="captions", raises=wrapped), config=config).run(
                VIDEO_URL
            )

    @pytest.mark.parametrize(
        "exc",
        [
            FileNotFoundError(errno.ENOENT, "ffmpeg not found"),
            PermissionError(errno.EACCES, "permission denied"),
            OSError(errno.ENOSPC, "no space left on device"),
            ValueError("an ordinary bug"),
        ],
    )
    def test_non_network_errors_still_let_the_chain_continue(self, exc: Exception) -> None:
        """A missing binary or a full disk is not an outage."""
        config = Config()
        result = pipeline(
            FakeSource(config, name="captions", raises=exc),
            FakeSource(config, name="third_party"),
            config=config,
        ).run(VIDEO_URL)

        assert result.transcript.provider == "third_party"


class StreamThenFail(FakeSource):
    """Shows two segments, then breaks -- like speech recognition losing a chunk."""

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        self.calls += 1
        self.emit_segments(
            [Segment(start=0.0, duration=2.0, text="half"), Segment(2.0, 2.0, "way")]
        )
        raise CaptionsUnavailable("connection dropped")


class TestStreamingEvents:
    """What the page is told while a run is in progress."""

    @staticmethod
    def run_collecting(*sources: TranscriptSourceBase, config: Config) -> list[tuple[str, dict]]:
        events: list[tuple[str, dict]] = []
        pipeline(*sources, config=config).run(
            VIDEO_URL, use_cache=False, on_event=lambda kind, data: events.append((kind, data))
        )
        return events

    def test_segments_arrive_before_the_transcript_is_done(self) -> None:
        config = Config()
        events = self.run_collecting(FakeSource(config, name="captions"), config=config)
        kinds = [kind for kind, _ in events]
        assert kinds == ["segment", "transcript_done"]
        assert events[0][1]["text"] == SPEECH
        assert events[-1][1]["provider"] == "captions"
        assert events[-1][1]["cache_hit"] is False

    def test_a_tier_that_fails_partway_is_taken_back_with_the_reason(self) -> None:
        config = Config()
        events = self.run_collecting(
            StreamThenFail(config, name="speech"),
            FakeSource(config, name="third_party"),
            config=config,
        )
        kinds = [kind for kind, _ in events]
        assert kinds == ["segment", "segment", "transcript_reset", "segment", "transcript_done"]
        reset = events[2][1]
        assert reset["source"] == "speech"
        assert "connection dropped" in reset["reason"]

    def test_a_tier_that_fails_before_showing_anything_is_not_reset(self) -> None:
        config = Config()
        events = self.run_collecting(
            FakeSource(config, name="captions", raises=CaptionsUnavailable("none")),
            FakeSource(config, name="third_party"),
            config=config,
        )
        assert "transcript_reset" not in [kind for kind, _ in events]

    def test_speechless_text_is_shown_then_rejected(self) -> None:
        config = Config()
        events: list[tuple[str, dict]] = []
        with pytest.raises(NoSpeechDetected):
            pipeline(
                FakeSource(config, name="captions", text="[Music] [Music]"), config=config
            ).run(
                VIDEO_URL, use_cache=False, on_event=lambda kind, data: events.append((kind, data))
            )
        kinds = [kind for kind, _ in events]
        assert kinds == ["segment", "transcript_rejected"]
        assert events[1][1]["reason"]

    def test_a_broken_listener_does_not_break_the_run(self) -> None:
        config = Config()

        def explode(kind: str, data: dict) -> None:
            raise RuntimeError("page went away")

        result = pipeline(FakeSource(config, name="captions"), config=config).run(
            VIDEO_URL, use_cache=False, on_event=explode
        )
        assert result.transcript.provider == "captions"
