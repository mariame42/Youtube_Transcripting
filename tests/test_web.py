"""The UI only offers methods and models that can actually run."""

from web.server import (
    TIMING_KEYS,
    Timeline,
    append_log,
    available_options,
    friendly_error,
    friendly_step,
    load_logs,
    method_used,
    relabel_speech_attempts,
    run_job,
    run_job_stream,
    speech_engine_id,
)
from youtube_summarizer.config import Config


def test_timeline_keeps_the_first_time_each_stage_is_reached() -> None:
    timeline = Timeline()
    for kind in ("step", "segment", "segment", "transcript_done", "summary_start"):
        timeline.record(kind)
    timeline.record("summary_partial")
    first = timeline.marks["summary_first_s"]
    timeline.record("summary_partial")
    timeline.record("summary_done")

    marks = timeline.as_dict()
    assert list(marks) == list(TIMING_KEYS)
    assert all(marks[key] is not None for key in TIMING_KEYS)
    assert marks["summary_first_s"] == first
    assert marks["transcript_first_s"] <= marks["transcript_done_s"] <= marks["summary_end_s"]


def test_a_summary_that_arrives_whole_starts_and_ends_together() -> None:
    timeline = Timeline()
    timeline.record("summary_done")
    assert timeline.marks["summary_first_s"] == timeline.marks["summary_end_s"]


def test_stream_always_ends_with_done_and_timings() -> None:
    sent: list[tuple[str, dict]] = []
    report = run_job_stream({"url": "", "lang": "en"}, lambda kind, data: sent.append((kind, data)))
    assert sent[-1] == ("done", report)
    assert report["ok"] is False
    assert set(report["timings"]) == set(TIMING_KEYS)


def test_options_always_include_automatic_fallback() -> None:
    options = available_options(Config())
    assert options["methods"][0]["id"] == "auto"
    assert "en" in options["languages"]
    assert "ar" in options["languages"]


def test_unavailable_summary_models_are_hidden() -> None:
    config = Config()
    config.summary.api_key = None
    options = available_options(config)
    assert options["models"] == []
    assert options["summary_available"] is False


def test_methods_that_are_not_set_up_are_listed_with_the_fix() -> None:
    config = Config()
    config.asr.elevenlabs_api_key = None
    methods = {m["id"]: m for m in available_options(config)["methods"]}
    assert methods["elevenlabs"]["available"] is False
    assert "ELEVENLABS_API_KEY is not set" in methods["elevenlabs"]["reason"]
    assert ".env" in methods["elevenlabs"]["reason"]

    config.asr.elevenlabs_api_key = "sk-test"
    methods = {m["id"]: m for m in available_options(config)["methods"]}
    assert methods["elevenlabs"] == {
        "id": "elevenlabs",
        "label": "Speech recognition with ElevenLabs Scribe",
        "available": True,
        "reason": "",
    }


def test_engines_follow_the_speech_recognition_switch() -> None:
    config = Config()
    config.asr.enabled = False
    methods = {m["id"]: m for m in available_options(config)["methods"]}
    assert methods["local_whisper"]["available"] is False
    assert "ENABLE_SPEECH_RECOGNITION=true" in methods["local_whisper"]["reason"]


def test_running_a_method_that_is_not_set_up_explains_why(monkeypatch) -> None:
    monkeypatch.setenv("SUPADATA_API_KEY", "")
    report = run_job({"url": "https://youtu.be/dQw4w9WgXcQ", "lang": "en", "method": "supadata"})
    assert report["ok"] is False
    assert report["error"].startswith("Supadata transcript API can't be used.")
    assert "SUPADATA_API_KEY" in report["error"]


def test_speech_engine_uses_the_configured_model() -> None:
    config = Config()
    config.asr.arabic_backends = ["elevenlabs:scribe_custom"]
    assert speech_engine_id(config, "elevenlabs") == "elevenlabs:scribe_custom"
    config.asr.arabic_backends = []
    config.asr.backends = []
    assert speech_engine_id(config, "local") == "local:faster-whisper"


def test_a_rejected_speech_key_is_named_with_the_fix() -> None:
    detail = (
        "Every ASR backend failed for X: ElevenLabs rejected the API key. "
        'Check ELEVENLABS_API_KEY in .env. (HTTP 401: {"detail": "Invalid API key"})'
    )
    attempts = relabel_speech_attempts(
        [{"source": "speech_recognition", "outcome": "failed", "detail": detail}], "elevenlabs"
    )
    assert attempts[0]["source"] == "elevenlabs"
    assert friendly_error("all_sources_failed", "x", attempts) == (
        "Could not get a transcript. ElevenLabs rejected the API key. "
        "Check ELEVENLABS_API_KEY in .env."
    )
    assert method_used({"ok": False, "attempts": attempts}) == (
        "None succeeded. Tried: Speech recognition with ElevenLabs Scribe"
    )


def test_run_job_requires_a_url() -> None:
    report = run_job({"url": "", "lang": "en"})
    assert report["ok"] is False
    assert "YouTube" in report["error"]


def test_progress_names_the_current_step() -> None:
    assert friendly_step("Trying youtube_captions") == (
        "Trying YouTube captions via youtube-transcript-api"
    )
    assert friendly_step("Trying summary model qwen/qwen4-35b-a3b") == "Trying summary model Qwen"
    assert friendly_step("Downloading audio for abc (budget 900s)") == (
        "Downloading audio for speech recognition"
    )


def test_failed_run_uses_a_short_error() -> None:
    message = friendly_error(
        "all_sources_failed",
        "No transcript source succeeded for ocH1NEPn17E (youtube_captions: blocked...)",
        [
            {"source": "youtube_captions", "outcome": "failed", "error_code": "blocked_by_youtube"},
            {"source": "ytdlp_captions", "outcome": "skipped", "error_code": "blocked_by_youtube"},
            {
                "source": "supadata",
                "outcome": "failed",
                "detail": "Could not reach Supadata: Read timed out.",
            },
            {
                "source": "speech_recognition",
                "outcome": "skipped",
                "error_code": "blocked_by_youtube",
            },
        ],
    )
    assert (
        message == "Could not get a transcript. YouTube blocked this computer. Supadata timed out."
    )
    assert "WEBSHARE" not in message
    assert "HTTPSConnectionPool" not in message


def test_method_used_mentions_cache_and_failures() -> None:
    assert (
        method_used(
            {
                "ok": True,
                "cache_hit": True,
                "attempts": [{"source": "youtube_captions", "outcome": "success"}],
            }
        )
        == "YouTube captions via youtube-transcript-api"
    )
    failed = method_used(
        {
            "ok": False,
            "error": "Could not get a transcript.",
            "attempts": [
                {"source": "youtube_captions", "outcome": "failed"},
                {"source": "supadata", "outcome": "failed"},
            ],
        }
    )
    assert failed.startswith("None succeeded.")
    assert "YouTube captions via youtube-transcript-api" in failed
    assert method_used(
        {"ok": False, "cache_hit": True, "error": "This video has no usable speech."}
    ) == ("From cache: This video has no usable speech.")


def test_logs_are_appended_and_never_replaced(tmp_path) -> None:
    path = tmp_path / "runs.json"
    append_log({"ok": True, "elapsed_s": 1.2, "cost_usd": 0.0, "attempts": []}, {"url": "a"}, path)
    append_log({"ok": False, "error": "nope", "attempts": []}, {"url": "b"}, path)
    logs = load_logs(path)
    assert [entry["url"] for entry in logs] == ["a", "b"]
