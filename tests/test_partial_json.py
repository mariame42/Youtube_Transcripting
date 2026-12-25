import json

from youtube_summarizer.summarize.partial_json import parse_partial

FULL = json.dumps(
    {
        "language": "en",
        "title": "Dates and brine",
        "summary": 'Two pitches, one "quoted" word.',
        "key_points": [
            {"timestamp": "0:05", "point": "First"},
            {"timestamp": "1:10", "point": "Second"},
        ],
        "questions": [{"question": "Why?", "answer": "Because", "timestamps": ["0:05"]}],
        "coverage_note": "",
    }
)


def test_complete_object_parses_exactly():
    assert parse_partial(FULL) == json.loads(FULL)


def test_nothing_yet():
    assert parse_partial("") == {}
    assert parse_partial("```json\n") == {}
    assert parse_partial("{") == {}


def test_open_string_value_is_shown_so_far():
    assert parse_partial('{"title": "Dates and br') == {"title": "Dates and br"}


def test_half_written_key_is_cut_back():
    assert parse_partial('{"title": "Dates", "summ') == {"title": "Dates"}
    assert parse_partial('{"title": "Dates", "summary": ') == {"title": "Dates"}
    assert parse_partial('{"title": "Dates", "ok": tru') == {"title": "Dates"}


def test_only_finished_list_items_appear():
    text = '{"key_points": [{"timestamp": "0:05", "point": "First"}, {"timestamp": "1:10", "poi'
    assert parse_partial(text) == {"key_points": [{"timestamp": "0:05", "point": "First"}]}
    assert parse_partial(text, whole_items=False)["key_points"][1] == {"timestamp": "1:10"}


def test_every_prefix_parses_to_a_dict():
    for end in range(len(FULL) + 1):
        assert isinstance(parse_partial(FULL[:end]), dict)


def test_fenced_output():
    assert parse_partial("```json\n" + FULL + "\n```") == json.loads(FULL)
