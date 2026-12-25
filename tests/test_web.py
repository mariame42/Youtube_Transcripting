"""The UI only offers methods and models that can actually run."""

from web.server import append_log, available_options, load_logs, run_job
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
    assert "URL" in report["error"]


def test_logs_are_appended_and_never_replaced(tmp_path) -> None:
    path = tmp_path / "runs.json"
    append_log({"ok": True, "elapsed_s": 1.2, "cost_usd": 0.0, "attempts": []}, {"url": "a"}, path)
    append_log({"ok": False, "error": "nope", "attempts": []}, {"url": "b"}, path)
    logs = load_logs(path)
    assert [entry["url"] for entry in logs] == ["a", "b"]
