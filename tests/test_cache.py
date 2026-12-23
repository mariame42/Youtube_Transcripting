"""Caching by video id.

The storage is trivial; what is tested hard is *what may be cached*. Caching an
infrastructure failure turns a transient outage into a permanent wrong answer
for that video, which is the same mistake the comparison harness made before its
result ranking was fixed.
"""

from __future__ import annotations

import json
import time

import pytest

from youtube_summarizer.cache import SCHEMA_VERSION, Cache, is_cacheable_failure
from youtube_summarizer.errors import (
    AllSourcesFailed,
    BlockedByYouTube,
    FatalVideoError,
    InvalidYouTubeURL,
    NetworkUnavailable,
    NoSpeechDetected,
    VideoIsLive,
    VideoPrivate,
    VideoRemoved,
    YouTubeBlocked,
)
from youtube_summarizer.models import (
    KeyPoint,
    QuestionAnswer,
    Segment,
    Summary,
    TextSource,
    Transcript,
    TranscriptResult,
    VideoMetadata,
)

VIDEO_ID = "dQw4w9WgXcQ"


@pytest.fixture
def cache(tmp_path) -> Cache:
    return Cache(tmp_path / "cache")


def make_result(video_id: str = VIDEO_ID, cost: float = 0.0057) -> TranscriptResult:
    from youtube_summarizer.models import AttemptOutcome, SourceAttempt

    return TranscriptResult(
        metadata=VideoMetadata(video_id=video_id, title="T", duration_s=120.0),
        transcript=Transcript(
            video_id=video_id,
            segments=[Segment(start=0.0, duration=2.0, text="hello")],
            language="en",
            source=TextSource.THIRD_PARTY_API,
            provider="supadata:native",
        ),
        attempts=[SourceAttempt(source="supadata", outcome=AttemptOutcome.SUCCESS, cost_usd=cost)],
    )


def make_summary() -> Summary:
    return Summary(
        language="en",
        title="T",
        summary="S",
        key_points=[KeyPoint(timestamp="0:00", point="p")],
        questions=[QuestionAnswer(question="q", answer="a", timestamps=["0:00"])],
        cost_usd=0.002,
        grounding={"grounded_ratio": 1.0},
    )


class TestWhatMayBeCached:
    """The whole design question: a fact about the video, not about our host."""

    @pytest.mark.parametrize(
        "exc",
        [
            NoSpeechDetected("no speech"),
            VideoPrivate("private"),
            VideoRemoved("removed"),
            VideoIsLive("live"),
        ],
    )
    def test_facts_about_the_video_are_cacheable(self, exc: Exception) -> None:
        assert is_cacheable_failure(exc)

    @pytest.mark.parametrize(
        "exc",
        [
            YouTubeBlocked(VIDEO_ID, []),
            NetworkUnavailable("no route"),
            AllSourcesFailed(VIDEO_ID, []),
            InvalidYouTubeURL("bad url"),
            BlockedByYouTube("gated"),
        ],
    )
    def test_facts_about_our_host_are_not(self, exc: Exception) -> None:
        """Caching these would make a transient outage permanent for that video."""
        assert not is_cacheable_failure(exc)

    def test_a_blocked_run_writes_nothing(self, cache: Cache) -> None:
        cache.put_failure(VIDEO_ID, "en", YouTubeBlocked(VIDEO_ID, []))
        assert cache.get_transcript(VIDEO_ID, "en") is None

    def test_a_speechless_verdict_is_remembered_and_raised(self, cache: Cache) -> None:
        cache.put_failure(VIDEO_ID, "en", NoSpeechDetected("only music"))
        with pytest.raises(FatalVideoError) as excinfo:
            cache.get_transcript(VIDEO_ID, "en")
        assert excinfo.value.code == "no_speech"
        assert "only music" in str(excinfo.value)


class TestTranscriptCache:
    def test_round_trips_a_result(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        hit = cache.get_transcript(VIDEO_ID, "en")
        assert hit is not None
        assert hit.transcript.segments[0].text == "hello"
        assert hit.metadata.title == "T"

    def test_a_hit_is_flagged_and_free(self, cache: Cache) -> None:
        """Re-reporting the original spend would inflate the total every request."""
        cache.put_transcript(make_result(cost=0.0057), "en")
        hit = cache.get_transcript(VIDEO_ID, "en")
        assert hit.cache_hit is True
        assert hit.cost_usd == 0.0

    def test_language_is_part_of_the_key(self, cache: Cache) -> None:
        """Language selects which caption track wins, so it cannot be shared."""
        cache.put_transcript(make_result(), "en")
        assert cache.get_transcript(VIDEO_ID, "ar") is None

    def test_a_different_video_is_a_miss(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        assert cache.get_transcript("otherVideo1", "en") is None

    def test_the_summary_is_not_stored_with_the_transcript(self, cache: Cache) -> None:
        """Summaries are keyed by model and prompt; bundling would bypass that."""
        result = make_result()
        result.summary = make_summary()
        cache.put_transcript(result, "en")
        assert cache.get_transcript(VIDEO_ID, "en").summary is None


class TestSummaryCache:
    def test_round_trips_a_summary(self, cache: Cache) -> None:
        cache.put_summary(VIDEO_ID, "en", "qwen/x", "PROMPT", make_summary())
        hit = cache.get_summary(VIDEO_ID, "en", "qwen/x", "PROMPT")
        assert hit is not None
        assert hit.key_points[0].point == "p"
        assert hit.questions[0].answered
        assert hit.grounding["grounded_ratio"] == 1.0

    def test_a_hit_costs_nothing(self, cache: Cache) -> None:
        cache.put_summary(VIDEO_ID, "en", "qwen/x", "PROMPT", make_summary())
        assert cache.get_summary(VIDEO_ID, "en", "qwen/x", "PROMPT").cost_usd == 0.0

    def test_changing_the_model_invalidates(self, cache: Cache) -> None:
        cache.put_summary(VIDEO_ID, "en", "qwen/x", "PROMPT", make_summary())
        assert cache.get_summary(VIDEO_ID, "en", "gemini/y", "PROMPT") is None

    def test_editing_the_prompt_invalidates(self, cache: Cache) -> None:
        """Otherwise a prompt edit silently keeps serving the old instructions."""
        cache.put_summary(VIDEO_ID, "en", "qwen/x", "PROMPT", make_summary())
        assert cache.get_summary(VIDEO_ID, "en", "qwen/x", "PROMPT v2") is None

    def test_output_language_invalidates(self, cache: Cache) -> None:
        cache.put_summary(VIDEO_ID, "en", "qwen/x", "PROMPT", make_summary())
        assert cache.get_summary(VIDEO_ID, "ar", "qwen/x", "PROMPT") is None


class TestExpiryAndRobustness:
    def test_an_expired_entry_is_a_miss(self, tmp_path) -> None:
        cache = Cache(tmp_path / "c", ttl_days=1.0)
        cache.put_transcript(make_result(), "en")
        path = cache._path("transcripts", cache.transcript_key(VIDEO_ID, "en"))
        payload = json.loads(path.read_text())
        payload["stored_at"] = time.time() - 2 * 86400
        path.write_text(json.dumps(payload))
        assert cache.get_transcript(VIDEO_ID, "en") is None

    def test_fatal_verdicts_expire_sooner_than_successes(self) -> None:
        """A private video can be made public; a transcript rarely changes."""
        cache = Cache("unused")
        assert cache.negative_ttl_s < cache.ttl_s

    def test_a_corrupt_entry_is_a_miss_not_a_crash(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        path = cache._path("transcripts", cache.transcript_key(VIDEO_ID, "en"))
        path.write_text("{ truncated")
        assert cache.get_transcript(VIDEO_ID, "en") is None
        assert not path.exists(), "the bad entry is removed so it misses once, not forever"

    def test_an_older_schema_is_discarded(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        path = cache._path("transcripts", cache.transcript_key(VIDEO_ID, "en"))
        payload = json.loads(path.read_text())
        payload["schema"] = SCHEMA_VERSION - 1
        path.write_text(json.dumps(payload))
        assert cache.get_transcript(VIDEO_ID, "en") is None

    def test_an_entry_with_no_segments_is_a_miss(self, cache: Cache) -> None:
        path = cache._path("transcripts", cache.transcript_key(VIDEO_ID, "en"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "stored_at": time.time(),
                    "result": {"transcript": {"segments": []}},
                }
            )
        )
        assert cache.get_transcript(VIDEO_ID, "en") is None

    def test_no_temp_files_are_left_behind(self, cache: Cache) -> None:
        """Writes go via rename so a crash leaves the old entry, not a stub."""
        cache.put_transcript(make_result(), "en")
        assert not list((cache.directory / "transcripts").glob("*.tmp"))


class TestDisabled:
    def test_a_disabled_cache_never_hits_or_writes(self, tmp_path) -> None:
        cache = Cache(tmp_path / "c", enabled=False)
        cache.put_transcript(make_result(), "en")
        assert cache.get_transcript(VIDEO_ID, "en") is None
        assert not (tmp_path / "c").exists(), "nothing is written at all"

    def test_a_disabled_cache_does_not_raise_cached_verdicts(self, tmp_path) -> None:
        cache = Cache(tmp_path / "c", enabled=False)
        cache.put_failure(VIDEO_ID, "en", NoSpeechDetected("x"))
        assert cache.get_transcript(VIDEO_ID, "en") is None


class TestMaintenance:
    def test_clear_removes_one_video(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        cache.put_transcript(make_result(video_id="otherVideo1"), "en")
        assert cache.clear(VIDEO_ID) == 1
        assert cache.get_transcript(VIDEO_ID, "en") is None
        assert cache.get_transcript("otherVideo1", "en") is not None

    def test_clear_removes_everything(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        cache.put_summary(VIDEO_ID, "en", "m", "p", make_summary())
        assert cache.clear() == 2

    def test_clear_on_an_empty_cache_is_zero(self, cache: Cache) -> None:
        assert cache.clear() == 0

    def test_stats_report_what_is_cached(self, cache: Cache) -> None:
        cache.put_transcript(make_result(), "en")
        stats = cache.stats()
        assert stats["transcripts"] == 1
        assert stats["summaries"] == 0
        assert stats["enabled"] is True
