"""Loading a saved run back off disk, so summarising is separable from fetching."""

from __future__ import annotations

import json

import pytest

from youtube_summarizer.models import TextSource
from youtube_summarizer.store import TranscriptFileError, load_result

RUN = {
    "video": {"video_id": "abc12345678", "title": "T", "duration_s": 300.0},
    "transcript": {
        "video_id": "abc12345678",
        "language": "ar",
        "source": "existing_captions",
        "provider": "supadata:native",
        "is_generated": None,
        "segments": [
            {"start": 0.0, "duration": 2.0, "text": "first"},
            {"start": 5.0, "duration": 2.0, "text": "second"},
        ],
    },
}


def write(tmp_path, payload, name="run.json"):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class TestLoadResult:
    def test_round_trips_a_saved_run(self, tmp_path) -> None:
        result = load_result(write(tmp_path, RUN))
        assert [s.text for s in result.transcript.segments] == ["first", "second"]
        assert result.transcript.language == "ar"
        assert result.metadata.title == "T"
        assert result.metadata.duration_s == 300.0

    def test_accepts_a_bare_transcript_object(self, tmp_path) -> None:
        result = load_result(write(tmp_path, RUN["transcript"]))
        assert len(result.transcript.segments) == 2

    def test_cost_is_not_recharged_to_this_run(self, tmp_path) -> None:
        """The transcript was already paid for; a re-summarise must not double-count."""
        assert load_result(write(tmp_path, RUN)).transcript.cost_usd == 0.0

    def test_blank_segments_are_dropped(self, tmp_path) -> None:
        payload = {
            "transcript": {
                "segments": [
                    {"start": 0, "duration": 1, "text": "  "},
                    {"start": 1, "duration": 1, "text": "real"},
                ]
            }
        }
        assert len(load_result(write(tmp_path, payload)).transcript.segments) == 1

    def test_unknown_source_does_not_block_a_resummarise(self, tmp_path) -> None:
        payload = {"transcript": {**RUN["transcript"], "source": "something_new"}}
        assert (
            load_result(write(tmp_path, payload)).transcript.source is TextSource.YOUTUBE_CAPTIONS
        )

    def test_missing_file_is_reported_clearly(self, tmp_path) -> None:
        with pytest.raises(TranscriptFileError, match="No such file"):
            load_result(tmp_path / "nope.json")

    def test_invalid_json_is_reported_clearly(self, tmp_path) -> None:
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(TranscriptFileError, match="not valid JSON"):
            load_result(path)

    def test_a_no_segments_export_explains_itself(self, tmp_path) -> None:
        """--no-segments output cannot be summarised; say why rather than crash."""
        payload = {"video": {}, "transcript": {"language": "en", "segment_count": 10}}
        with pytest.raises(TranscriptFileError, match="no transcript segments"):
            load_result(write(tmp_path, payload))

    def test_all_empty_segments_is_an_error(self, tmp_path) -> None:
        payload = {"transcript": {"segments": [{"start": 0, "duration": 1, "text": "   "}]}}
        with pytest.raises(TranscriptFileError, match="only empty segments"):
            load_result(write(tmp_path, payload))

    def test_video_id_falls_back_to_the_filename(self, tmp_path) -> None:
        payload = {"transcript": {"segments": [{"start": 0, "duration": 1, "text": "x"}]}}
        result = load_result(write(tmp_path, payload, name="N6fadxTRTBY.json"))
        assert result.transcript.video_id == "N6fadxTRTBY"
