"""The UI only offers methods and models that can actually run."""

from web.server import (
    append_log,
    available_options,
    friendly_error,
    friendly_step,
    load_logs,
    method_used,
    run_job,
)
from youtube_summarizer.config import Config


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
    assert method_used({"ok": False, "cache_hit": True, "error": "This video has no usable speech."}) == (
        "From cache: This video has no usable speech."
    )


def test_logs_are_appended_and_never_replaced(tmp_path) -> None:
    path = tmp_path / "runs.json"
    append_log({"ok": True, "elapsed_s": 1.2, "cost_usd": 0.0, "attempts": []}, {"url": "a"}, path)
    append_log({"ok": False, "error": "nope", "attempts": []}, {"url": "b"}, path)
    logs = load_logs(path)
    assert [entry["url"] for entry in logs] == ["a", "b"]
