"""Summary stage: prompt construction and timestamp grounding.

Grounding is the part worth testing hardest. The brief forbids fabricated
summaries, and a fabricated *citation* is the quiet version of that -- an
unsourced claim that looks sourced.
"""

from __future__ import annotations

import pytest

from youtube_summarizer.config import Config
from youtube_summarizer.models import KeyPoint, QuestionAnswer, Segment, Summary, TextSource
from youtube_summarizer.summarize.grounding import (
    SNAP_TOLERANCE_S,
    GroundingReport,
    parse_timestamp,
    verify,
)
from youtube_summarizer.summarize.openrouter import OpenRouterSummarizer, _parse
from youtube_summarizer.summarize.prompts import (
    build_system_prompt,
    build_user_message,
    language_name,
    render_transcript,
)


def segments(*starts: float) -> list[Segment]:
    return [Segment(start=s, duration=3.0, text=f"line at {s}") for s in starts]


def summary_with(points=(), questions=()) -> Summary:
    return Summary(
        language="en",
        title="t",
        summary="s",
        key_points=[KeyPoint(timestamp=t, point=p) for t, p in points],
        questions=[
            QuestionAnswer(question=q, answer="a", timestamps=list(ts)) for q, ts in questions
        ],
    )


class TestParseTimestamp:
    @pytest.mark.parametrize(
        ("label", "expected"),
        [("0:00", 0), ("0:05", 5), ("1:05", 65), ("10:00", 600), ("1:02:05", 3725)],
    )
    def test_parses_both_formats(self, label: str, expected: int) -> None:
        assert parse_timestamp(label) == expected

    @pytest.mark.parametrize("label", ["", "abc", "5", "0:5", "twelve", "1:2:3:4", "−1:00"])
    def test_rejects_non_timestamps(self, label: str) -> None:
        assert parse_timestamp(label) is None


class TestGrounding:
    def test_exact_citations_pass_through(self) -> None:
        segs = segments(0, 60, 120)
        result, report = verify(summary_with(points=[("1:00", "p")]), segs)
        assert report.exact == 1
        assert report.dropped == 0
        assert result.key_points[0].timestamp == "1:00"

    def test_near_miss_snaps_to_the_real_segment(self) -> None:
        """Measured behaviour: models cite 26:21 where the transcript says 26:19."""
        segs = segments(0, 1579, 1583)  # 26:19 and 26:23
        result, report = verify(summary_with(points=[("26:21", "p")]), segs)
        assert report.snapped == 1
        assert result.key_points[0].timestamp in {"26:19", "26:23"}

    def test_fabricated_timestamp_drops_the_key_point(self) -> None:
        """A key point is a claim about a moment; without the moment it is unsourced."""
        segs = segments(0, 60)
        result, report = verify(summary_with(points=[("45:00", "invented")]), segs)
        assert report.dropped == 1
        assert result.key_points == []
        assert "45:00" in report.dropped_values

    def test_fabricated_citation_keeps_the_answer_but_drops_the_citation(self) -> None:
        segs = segments(0, 60)
        result, report = verify(summary_with(questions=[("q", ["1:00", "45:00"])]), segs)
        assert report.dropped == 1
        assert result.questions[0].answer == "a", "the answer text survives"
        assert result.questions[0].timestamps == ["1:00"]

    def test_an_answer_losing_every_citation_reports_as_unanswered(self) -> None:
        segs = segments(0, 60)
        result, _ = verify(summary_with(questions=[("q", ["45:00"])]), segs)
        assert result.questions[0].timestamps == []
        assert not result.questions[0].answered

    @pytest.mark.parametrize("drift", [0, 1, SNAP_TOLERANCE_S])
    def test_drift_inside_tolerance_is_repaired(self, drift: int) -> None:
        segs = segments(0, 600)
        _, report = verify(summary_with(points=[(f"10:{drift:02d}", "p")]), segs)
        assert report.dropped == 0

    def test_drift_beyond_tolerance_is_dropped(self) -> None:
        segs = segments(0, 600)
        _, report = verify(summary_with(points=[(f"10:{SNAP_TOLERANCE_S + 1:02d}", "p")]), segs)
        assert report.dropped == 1

    def test_key_points_are_sorted_chronologically(self) -> None:
        """The model returned these out of order in testing; code fixes it."""
        segs = segments(0, 60, 120, 3725)
        result, _ = verify(
            summary_with(points=[("2:00", "c"), ("1:02:05", "d"), ("0:00", "a"), ("1:00", "b")]),
            segs,
        )
        assert [k.point for k in result.key_points] == ["a", "b", "c", "d"]

    def test_unparseable_timestamp_is_dropped_not_crashed(self) -> None:
        segs = segments(0, 60)
        _, report = verify(summary_with(points=[("sometime", "p")]), segs)
        assert report.dropped == 1

    def test_empty_transcript_verifies_nothing(self) -> None:
        result, report = verify(summary_with(points=[("1:00", "p")]), [])
        assert report.checked == 0
        assert result.key_points, "nothing to check against, so nothing is dropped"

    def test_grounded_ratio_is_reported(self) -> None:
        segs = segments(0, 60)
        _, report = verify(
            summary_with(points=[("1:00", "ok")], questions=[("q", ["45:00"])]), segs
        )
        assert report.grounded_ratio == pytest.approx(0.5)

    def test_ratio_is_one_when_nothing_was_checked(self) -> None:
        assert GroundingReport().grounded_ratio == 1.0


class TestPrompt:
    def test_transcript_renders_with_citable_timestamps(self) -> None:
        rendered = render_transcript(segments(0, 65))
        assert "[0:00] line at 0" in rendered
        assert "[1:05] line at 65" in rendered

    def test_empty_segments_are_skipped(self) -> None:
        segs = [Segment(start=0, duration=1, text="  "), Segment(start=5, duration=1, text="real")]
        assert render_transcript(segs).splitlines() == ["[0:05] real"]

    def test_truncation_is_marked_so_the_caller_can_report_it(self) -> None:
        rendered = render_transcript(segments(*range(0, 600, 3)), max_chars=120)
        assert "[transcript truncated]" in rendered

    @pytest.mark.parametrize(
        ("code", "name"), [("ar", "Arabic"), ("en", "English"), ("ar-EG", "Arabic")]
    )
    def test_language_names_are_spelled_out_for_the_model(self, code: str, name: str) -> None:
        assert language_name(code) == name

    def test_system_prompt_names_the_output_language(self) -> None:
        assert "Arabic" in build_system_prompt("ar")
        assert "English" in build_system_prompt("en")

    def test_system_prompt_states_the_grounding_rule(self) -> None:
        prompt = build_system_prompt("en")
        assert "Never invent a timestamp" in prompt
        assert "does not answer" in prompt

    def test_user_message_flags_the_title_as_unreliable(self) -> None:
        """A YouTube title is written for clicks and often misdescribes the video."""
        message = build_user_message(segments(0), title="YOU WON'T BELIEVE THIS")
        assert "clickbait" in message
        assert "<transcript>" in message

    def test_user_message_omits_absent_metadata(self) -> None:
        message = build_user_message(segments(0))
        assert "Title as published" not in message


class TestResponseParsing:
    def test_valid_payload_parses(self) -> None:
        summary = _parse(
            {
                "language": "en",
                "title": "T",
                "summary": "S",
                "key_points": [{"timestamp": "0:00", "point": "p"}],
                "questions": [{"question": "q", "answer": "a", "timestamps": ["0:00"]}],
                "coverage_note": "",
            },
            provider="test",
        )
        assert summary.key_points[0].point == "p"
        assert summary.questions[0].answered

    def test_blank_entries_are_discarded(self) -> None:
        summary = _parse(
            {
                "summary": "S",
                "key_points": [{"timestamp": "0:00", "point": "   "}],
                "questions": [{"question": "", "answer": "a", "timestamps": []}],
            },
            provider="test",
        )
        assert summary.key_points == []
        assert summary.questions == []

    def test_an_empty_result_is_an_error_not_an_empty_summary(self) -> None:
        from youtube_summarizer.errors import SummarizationFailed

        with pytest.raises(SummarizationFailed):
            _parse({"summary": "", "key_points": []}, provider="test")


class TestAvailability:
    def test_needs_an_api_key(self) -> None:
        config = Config()
        config.summary.api_key = None
        source = OpenRouterSummarizer(config)
        assert not source.available
        assert "OPENROUTER_API_KEY" in source.unavailable_reason

    def test_available_with_a_key(self) -> None:
        config = Config()
        config.summary.api_key = "sk-or-test"
        assert OpenRouterSummarizer(config).available

    def test_can_be_switched_off(self) -> None:
        config = Config()
        config.summary.api_key = "sk-or-test"
        config.summary.enabled = False
        source = OpenRouterSummarizer(config)
        assert not source.available
        assert "ENABLE_SUMMARY" in source.unavailable_reason


def test_summary_serialises_to_json_safe_primitives() -> None:
    import json

    summary = summary_with(points=[("0:00", "p")], questions=[("q", ["0:00"])])
    summary.grounding = GroundingReport(checked=2, exact=2).as_dict()
    payload = json.loads(json.dumps(summary.as_dict(), ensure_ascii=False))
    assert payload["key_points"][0]["timestamp"] == "0:00"
    assert payload["grounding"]["grounded_ratio"] == 1.0
    assert TextSource.YOUTUBE_CAPTIONS  # import is used


class TestLanguageNormalisation:
    """Models answer the ISO-code field with the language name often enough to handle."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("en", "en"),
            ("English", "en"),
            ("english", "en"),
            ("Arabic", "ar"),
            ("ar", "ar"),
            ("ar-EG", "ar"),
            ("", ""),
            ("  en  ", "en"),
        ],
    )
    def test_normalises_names_and_regional_variants(self, raw: str, expected: str) -> None:
        from youtube_summarizer.summarize.prompts import normalise_language

        assert normalise_language(raw) == expected

    def test_unknown_language_is_left_alone(self) -> None:
        from youtube_summarizer.summarize.prompts import normalise_language

        assert normalise_language("Klingon") == "Klingon"
