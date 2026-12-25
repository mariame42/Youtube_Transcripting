"""The compare-methods analysis: runner, judge and saved reports (no network)."""

from __future__ import annotations

import json

import pytest
import requests

import analysis.runner as runner
import youtube_summarizer.pipeline as pipeline_module
from analysis import judge as judge_module
from analysis import store
from analysis.judge import Judge, JudgeFailed, _named
from youtube_summarizer.config import Config, SummaryConfig
from youtube_summarizer.errors import CaptionsUnavailable, SummarizationFailed
from youtube_summarizer.models import (
    KeyPoint,
    Segment,
    Summary,
    TextSource,
    Transcript,
    VideoMetadata,
)
from youtube_summarizer.sources.base import TranscriptSourceBase

VIDEO_URL = "https://youtu.be/dQw4w9WgXcQ"
VIDEO_ID = "dQw4w9WgXcQ"
SPEECH = (
    "This is a real sentence of spoken content that comfortably exceeds the "
    "minimum speech threshold used to detect videos with no usable audio track."
)


class FakeSource(TranscriptSourceBase):
    kind = TextSource.YOUTUBE_CAPTIONS
    reaches_youtube_directly = True

    def __init__(self, config: Config, name: str, raises: Exception | None = None) -> None:
        super().__init__(config)
        self.name = name
        self._raises = raises

    @property
    def available(self) -> bool:
        return True

    @property
    def unavailable_reason(self) -> str:
        return ""

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        if self._raises:
            raise self._raises
        return Transcript(
            video_id=metadata.video_id,
            segments=[Segment(start=0.0, duration=5.0, text=f"{self.name}: {SPEECH}")],
            language=target_language,
            source=TextSource.YOUTUBE_CAPTIONS,
            provider=self.name,
            cost_usd=0.01,
        )


class FakeSummarizer:
    available = True
    unavailable_reason = ""
    seen: list[str] = []

    def __init__(self, config: Config) -> None:
        self.model = config.summary.models[0]

    def summarize(self, segments, language, **kwargs) -> Summary:
        FakeSummarizer.seen.append(segments[0].text)
        if self.model == "broken/model":
            raise SummarizationFailed("model fell over")
        return Summary(
            language=language,
            title="Title",
            summary="Summary",
            key_points=[KeyPoint(timestamp="00:00", point="A point")],
            questions=[],
            provider=self.model,
            cost_usd=0.002,
        )


class FakeJudge:
    model = "judge/model"

    def __init__(self, available: bool = True, fails: bool = False, best: str | None = None):
        self.available = available
        self.unavailable_reason = "no judge here"
        self.fails = fails
        self.best = best

    def _rank(self, names: list[str], key: str) -> dict:
        if self.fails:
            raise JudgeFailed("judge timed out")
        best = self.best if self.best in names else names[-1]
        ranking = [{key: n, "score": 9 if n == best else 5, "reasons": "r"} for n in names]
        return {"ranking": ranking, "best": best, "verdict": "v", "cost_usd": 0.05}

    def judge_transcripts(self, metadata, transcripts: dict) -> dict:
        return self._rank(list(transcripts), "method")

    def judge_summaries(self, segments, summaries: dict) -> dict:
        return self._rank(list(summaries), "model")


@pytest.fixture
def fake_world(monkeypatch: pytest.MonkeyPatch):
    """Two caption methods (one optionally broken) and two summary models."""
    broken: set[str] = set()

    def options(config):
        return {
            "methods": [
                {"id": "auto", "available": True},
                {"id": "youtube_captions", "available": True},
                {"id": "supadata", "available": True},
                {"id": "elevenlabs", "available": False},
            ],
            "models": ["good/model", "broken/model"],
        }

    def sources(config, method):
        raises = CaptionsUnavailable("none here") if method in broken else None
        return [FakeSource(config, method, raises)]

    monkeypatch.setattr(runner, "available_options", options)
    monkeypatch.setattr(runner, "method_sources", sources)
    monkeypatch.setattr(pipeline_module, "build_summarizer", FakeSummarizer)
    FakeSummarizer.seen = []
    return broken


def run(payload: dict | None = None, judge=None) -> tuple[dict, list[tuple[str, dict]]]:
    events: list[tuple[str, dict]] = []
    report = runner.run_analysis(
        {"url": VIDEO_URL, "lang": "en", **(payload or {})},
        lambda kind, data: events.append((kind, data)),
        judge=judge or FakeJudge(),
        config_factory=Config,
        save=False,
    )
    return report, events


class TestRunner:
    def test_every_available_method_runs_in_order_with_timings(self, fake_world) -> None:
        report, events = run()
        assert [m["method"] for m in report["methods"]] == ["youtube_captions", "supadata"]
        for entry in report["methods"]:
            assert entry["ok"] and entry["lines"] == 1
            assert entry["total_s"] >= 0 and entry["first_s"] is not None
            assert entry["streamed"] is False, "an instant fake shows everything at once"
        starts = [d["method"] for k, d in events if k == "method_start"]
        assert starts == ["youtube_captions", "supadata"]
        assert events[0][0] == "analysis_start" and events[-1][0] == "done"

    def test_only_ticked_methods_and_models_run(self, fake_world) -> None:
        report, _ = run({"methods": ["supadata", "elevenlabs"], "models": ["good/model"]})
        assert [m["method"] for m in report["methods"]] == ["supadata"]
        assert [s["model"] for s in report["summaries"]] == ["good/model"]

    def test_live_events_say_which_method_they_belong_to(self, fake_world) -> None:
        _, events = run()
        segments = [d for k, d in events if k == "segment"]
        assert [d["method"] for d in segments] == ["youtube_captions", "supadata"]

    def test_a_failed_method_stays_in_the_report(self, fake_world) -> None:
        fake_world.add("youtube_captions")
        report, _ = run()
        failed = report["methods"][0]
        assert failed["ok"] is False and failed["error"]
        assert report["best_method"] == "supadata"

    def test_the_judges_best_transcript_is_the_one_summarised(self, fake_world) -> None:
        report, events = run(judge=FakeJudge(best="youtube_captions"))
        assert report["best_method"] == "youtube_captions"
        assert report["best_chosen_by"] == "judge"
        assert FakeSummarizer.seen and all(
            t.startswith("youtube_captions:") for t in FakeSummarizer.seen
        )
        assert ("best_transcript", {"method": "youtube_captions", "chosen_by": "judge"}) in events

    def test_a_failed_judge_keeps_the_speed_results(self, fake_world) -> None:
        report, events = run(judge=FakeJudge(fails=True))
        assert report["transcript_judge_error"] == "judge timed out"
        assert report["best_method"] == "youtube_captions"
        assert report["best_chosen_by"] == "first that worked"
        assert all(m["ok"] for m in report["methods"])
        assert [d["stage"] for k, d in events if k == "judge_failed"] == [
            "transcripts",
            "summaries",
        ]

    def test_a_failed_summary_model_is_reported_and_not_judged(self, fake_world) -> None:
        report, _ = run()
        good, broken = report["summaries"]
        assert good["ok"] and good["key_points"] == 1
        assert broken["ok"] is False and broken["error"]
        assert [r["model"] for r in report["summary_ranking"]["ranking"]] == ["good/model"]

    def test_total_cost_adds_methods_summaries_and_judge(self, fake_world) -> None:
        report, _ = run({"models": ["good/model"]})
        assert report["cost_usd"] == pytest.approx(0.01 * 2 + 0.002 + 0.05 * 2)

    def test_a_bad_link_ends_at_once(self, fake_world) -> None:
        report, events = run({"url": "not a link"})
        assert report["error"] == "That is not a valid YouTube link."
        assert [k for k, _ in events] == ["done"]

    def test_no_working_method_is_an_error(self, fake_world) -> None:
        fake_world.update({"youtube_captions", "supadata"})
        report, _ = run()
        assert report["error"] == "No method produced a transcript."
        assert report["summaries"] == []

    def test_streamed_needs_a_real_gap(self) -> None:
        assert runner.streamed(1.0, 3.0) is True
        assert runner.streamed(1.0, 1.2) is False
        assert runner.streamed(None, 3.0) is False


class TestJudge:
    LETTERS = {"A": "youtube_captions", "B": "supadata"}

    def test_letters_map_back_to_names_best_first(self) -> None:
        payload = {
            "ranking": [
                {
                    "transcript": "A",
                    "score": 6,
                    "accuracy": 6,
                    "completeness": 7,
                    "readability": 5,
                    "reasons": "ok",
                },
                {
                    "transcript": "Transcript B",
                    "score": 9,
                    "accuracy": 9,
                    "completeness": 9,
                    "readability": 8,
                    "reasons": "good",
                },
            ],
            "best": "B",
            "verdict": "B is cleaner",
        }
        result = _named(
            payload,
            self.LETTERS,
            "transcript",
            "method",
            ("accuracy", "completeness", "readability"),
            0.1,
        )
        assert [r["method"] for r in result["ranking"]] == ["supadata", "youtube_captions"]
        assert result["best"] == "supadata"
        assert result["cost_usd"] == 0.1

    def test_scores_are_kept_between_1_and_10_and_duplicates_dropped(self) -> None:
        payload = {
            "ranking": [
                {"transcript": "A", "score": 14, "accuracy": -3, "reasons": ""},
                {"transcript": "A", "score": 2, "accuracy": 2, "reasons": ""},
                {"transcript": "Z", "score": 5, "accuracy": 5, "reasons": ""},
            ],
            "best": "Z",
        }
        result = _named(payload, self.LETTERS, "transcript", "method", ("accuracy",), 0.0)
        assert result["ranking"] == [
            {"method": "youtube_captions", "score": 10, "accuracy": 1, "reasons": ""}
        ]
        assert result["best"] == "youtube_captions", "an unknown best falls back to the top score"

    def test_an_answer_that_grades_nothing_fails(self) -> None:
        with pytest.raises(JudgeFailed):
            _named({"ranking": [], "best": "A"}, self.LETTERS, "transcript", "method", (), 0.0)

    def test_without_a_key_it_is_unavailable(self) -> None:
        judge = Judge(SummaryConfig(api_key=""))
        assert judge.available is False
        with pytest.raises(JudgeFailed):
            judge.judge_transcripts(VideoMetadata(video_id=VIDEO_ID), {"a": []})

    def test_request_is_blind_and_cut_to_length(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent: dict = {}
        answer = {
            "ranking": [
                {
                    "transcript": "A",
                    "score": 8,
                    "accuracy": 8,
                    "completeness": 8,
                    "readability": 8,
                    "reasons": "x",
                },
                {
                    "transcript": "B",
                    "score": 4,
                    "accuracy": 4,
                    "completeness": 4,
                    "readability": 4,
                    "reasons": "y",
                },
            ],
            "best": "A",
            "verdict": "A wins",
        }

        class Response:
            status_code = 200
            text = ""

            def json(self):
                return {
                    "choices": [{"message": {"content": json.dumps(answer)}}],
                    "usage": {"cost": 0.03},
                }

        def fake_post(url, headers, json, timeout):
            sent.update(json)
            return Response()

        monkeypatch.setattr(judge_module.requests, "post", fake_post)
        judge = Judge(SummaryConfig(api_key="test", judge_model="judge/model"))
        long_text = "word " * 10_000
        result = judge.judge_transcripts(
            VideoMetadata(video_id=VIDEO_ID, title="T"),
            {
                "elevenlabs": [Segment(0.0, 1.0, long_text)],
                "supadata": [Segment(0.0, 1.0, "short")],
            },
        )
        user = sent["messages"][1]["content"]
        assert sent["model"] == "judge/model"
        assert "elevenlabs" not in user and "supadata" not in user
        assert "Transcript A" in user and "Transcript B" in user
        assert len(user) < judge_module.TRANSCRIPT_CHARS * 2 + 1_000
        assert result["best"] == "elevenlabs" and result["cost_usd"] == 0.03

    def test_http_errors_become_judge_failed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class Response:
            status_code = 401
            text = "bad key"

        monkeypatch.setattr(judge_module.requests, "post", lambda *a, **k: Response())
        judge = Judge(SummaryConfig(api_key="test"))
        with pytest.raises(JudgeFailed, match="HTTP 401"):
            judge.judge_summaries([Segment(0.0, 1.0, "x")], {"m": {"summary": "s"}})

    def test_network_errors_are_retried_then_reported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = []

        def down(*args, **kwargs):
            calls.append(1)
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(judge_module.requests, "post", down)
        judge = Judge(SummaryConfig(api_key="test", max_retries=2))
        with pytest.raises(JudgeFailed, match="could not reach OpenRouter"):
            judge.judge_summaries([Segment(0.0, 1.0, "x")], {"m": {"summary": "s"}})
        assert len(calls) == 3


class TestStore:
    def test_save_list_and_load(self, tmp_path) -> None:
        report = {
            "video_id": VIDEO_ID,
            "url": VIDEO_URL,
            "best_method": "supadata",
            "cost_usd": 0.1,
        }
        report_id = store.save(report, tmp_path)
        assert report_id.startswith(f"{VIDEO_ID}-")
        listed = store.list_reports(tmp_path)
        assert [r["id"] for r in listed] == [report_id]
        assert listed[0]["best_method"] == "supadata"
        assert store.load(report_id, tmp_path)["url"] == VIDEO_URL

    def test_ids_that_could_leave_the_folder_are_refused(self, tmp_path) -> None:
        assert store.load("../../etc/passwd", tmp_path) is None
        assert store.load(f"{VIDEO_ID}-20260101-000000/../x", tmp_path) is None
        assert store.load(f"{VIDEO_ID}-20260101-000000", tmp_path) is None

    def test_an_unreadable_file_is_skipped(self, tmp_path) -> None:
        (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
        assert store.list_reports(tmp_path) == []
        assert store.list_reports(tmp_path / "missing") == []
