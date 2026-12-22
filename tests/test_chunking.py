"""Chunk planning and overlap stitching.

This is the arithmetic that makes 60+ minute videos work. If the keep-windows
do not tile the timeline exactly once, a long transcript either loses a sentence
at every seam or says everything twice -- and both failures look like a bad ASR
model rather than bad bookkeeping.
"""

from __future__ import annotations

from itertools import pairwise

import pytest

from youtube_summarizer.audio import AudioChunk, plan_chunks
from youtube_summarizer.config import AudioConfig
from youtube_summarizer.models import Segment
from youtube_summarizer.sources.speech_recognition import _place_on_timeline


def config(chunk: float = 600.0, overlap: float = 6.0) -> AudioConfig:
    return AudioConfig(chunk_seconds=chunk, overlap_seconds=overlap)


class TestPlanChunks:
    def test_short_audio_is_one_chunk(self) -> None:
        plan = plan_chunks(300.0, config())
        assert plan == [(0.0, 300.0, 0.0, 300.0)]

    def test_audio_exactly_one_chunk_long_is_not_split(self) -> None:
        assert len(plan_chunks(600.0, config())) == 1

    @pytest.mark.parametrize("duration", [601.0, 1800.0, 3600.0, 5400.0, 7200.0])
    def test_keep_windows_tile_the_timeline_exactly_once(self, duration: float) -> None:
        """No gaps and no double-coverage, for every length we care about."""
        plan = plan_chunks(duration, config())

        assert plan[0][2] == pytest.approx(0.0)
        assert plan[-1][3] == pytest.approx(duration)

        for (_, _, _, prev_until), (_, _, next_from, _) in pairwise(plan):
            assert next_from == pytest.approx(prev_until), "seam is not flush"

    @pytest.mark.parametrize("duration", [601.0, 3600.0, 5400.0])
    def test_every_keep_window_sits_inside_its_chunk_audio(self, duration: float) -> None:
        """A chunk can only be trusted for audio it actually contains."""
        for start, length, keep_from, keep_until in plan_chunks(duration, config()):
            assert keep_from >= start - 1e-6
            assert keep_until <= start + length + 1e-6

    def test_a_90_minute_video_splits_into_the_expected_chunk_count(self) -> None:
        # 5400 s with a 600 s chunk and 6 s overlap => 594 s stride.
        plan = plan_chunks(5400.0, config())
        assert len(plan) == 10
        assert all(length <= 600.0 + 1e-6 for _, length, _, _ in plan)

    def test_overlap_is_clamped_so_it_cannot_exceed_the_chunk(self) -> None:
        """A misconfigured overlap must not produce negative or zero stride."""
        plan = plan_chunks(1800.0, config(chunk=60.0, overlap=600.0))
        starts = [start for start, _, _, _ in plan]
        assert starts == sorted(starts)
        assert len(set(starts)) == len(starts), "chunks must advance"

    def test_tiny_chunk_setting_is_floored(self) -> None:
        plan = plan_chunks(300.0, config(chunk=1.0, overlap=0.0))
        assert all(length <= 30.0 + 1e-6 for _, length, _, _ in plan)


class TestPlaceOnTimeline:
    def test_segments_are_shifted_to_absolute_time(self) -> None:
        chunk = AudioChunk(
            path=None,  # type: ignore[arg-type]
            index=1,
            start_s=594.0,
            duration_s=600.0,
            keep_from_s=597.0,
            keep_until_s=1191.0,
        )
        segments = [Segment(start=10.0, duration=4.0, text="hello")]
        placed = _place_on_timeline(segments, chunk)
        assert placed[0].start == pytest.approx(604.0)
        assert placed[0].text == "hello"

    def test_overlap_duplicates_are_dropped(self) -> None:
        """Audio before keep_from belongs to the previous chunk."""
        chunk = AudioChunk(
            path=None,  # type: ignore[arg-type]
            index=1,
            start_s=594.0,
            duration_s=600.0,
            keep_from_s=597.0,
            keep_until_s=1191.0,
        )
        segments = [
            Segment(start=0.0, duration=2.0, text="already said by chunk 0"),
            Segment(start=10.0, duration=2.0, text="mine"),
        ]
        placed = _place_on_timeline(segments, chunk)
        assert [s.text for s in placed] == ["mine"]

    def test_straddling_segment_goes_to_the_chunk_holding_most_of_it(self) -> None:
        chunk = AudioChunk(
            path=None,  # type: ignore[arg-type]
            index=1,
            start_s=594.0,
            duration_s=600.0,
            keep_from_s=600.0,
            keep_until_s=1191.0,
        )
        # Absolute 598-604, midpoint 601 -> inside this chunk's window.
        mostly_mine = [Segment(start=4.0, duration=6.0, text="mostly mine")]
        # Absolute 595-599, midpoint 597 -> before the window, so not mine.
        mostly_theirs = [Segment(start=1.0, duration=4.0, text="mostly theirs")]

        assert [s.text for s in _place_on_timeline(mostly_mine, chunk)] == ["mostly mine"]
        assert _place_on_timeline(mostly_theirs, chunk) == []

    def test_full_round_trip_covers_the_whole_timeline_without_duplicates(self) -> None:
        """Simulate a 1 h video: one segment per second, stitched back together."""
        duration = 3600.0
        plan = plan_chunks(duration, config())
        recovered: list[str] = []

        for index, (start, length, keep_from, keep_until) in enumerate(plan):
            chunk = AudioChunk(
                path=None,  # type: ignore[arg-type]
                index=index,
                start_s=start,
                duration_s=length,
                keep_from_s=keep_from,
                keep_until_s=keep_until,
            )
            # Chunk-relative segments, as an ASR backend would return them.
            local = [
                Segment(start=float(offset), duration=1.0, text=f"s{int(start) + offset}")
                for offset in range(int(length))
            ]
            recovered.extend(s.text for s in _place_on_timeline(local, chunk))

        expected = [f"s{second}" for second in range(int(duration))]
        assert recovered == expected
