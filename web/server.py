"""Minimal local UI for the transcript and summary pipeline.

    make ui
    # then open http://127.0.0.1:8765
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from youtube_summarizer.config import PROJECT_ROOT, Config
from youtube_summarizer.errors import PipelineError
from youtube_summarizer.pipeline import TranscriptPipeline
from youtube_summarizer.sources import build_chain

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
PORT = 8765
UI_FILE = Path(__file__).with_name("ui.html")
LOG_FILE = PROJECT_ROOT / "logs" / "runs.json"
_LOG_LOCK = threading.Lock()

METHOD_LABELS = {
    "auto": "Auto: try methods in order",
    "youtube_captions": "YouTube captions via youtube-transcript-api",
    "ytdlp_captions": "YouTube captions via yt-dlp",
    "supadata": "Supadata transcript API",
    "speech_recognition": "Speech recognition (audio to text)",
}


def available_options(config: Config | None = None) -> dict:
    """Methods and summary models that can actually run on this machine."""
    config = config or Config.from_env()
    methods = [{"id": "auto", "label": METHOD_LABELS["auto"]}]
    for source in build_chain(config):
        if source.available:
            methods.append(
                {
                    "id": source.name,
                    "label": METHOD_LABELS.get(source.name, source.name),
                }
            )

    models: list[str] = []
    if config.summary.enabled and config.summary.configured:
        models = list(config.summary.models)

    return {
        "languages": ["en", "ar"],
        "methods": methods,
        "models": models,
        "summary_available": bool(models),
    }


def run_job(payload: dict) -> dict:
    """Run one UI request and always return a JSON-serialisable report."""
    url = str(payload.get("url") or "").strip()
    language = str(payload.get("lang") or "en").lower()
    method = str(payload.get("method") or "auto")
    model = str(payload.get("model") or "").strip()

    if not url:
        return {"ok": False, "error": "A YouTube URL is required", "attempts": []}
    if language not in {"en", "ar"}:
        return {"ok": False, "error": "Language must be en or ar", "attempts": []}

    config = Config.from_env()
    options = available_options(config)
    allowed_methods = {item["id"] for item in options["methods"]}
    if method not in allowed_methods:
        return {"ok": False, "error": f"Transcript method {method!r} is not available", "attempts": []}
    if model and model != "auto" and model not in options["models"]:
        return {"ok": False, "error": f"Summary model {model!r} is not available", "attempts": []}
    if model and model != "auto":
        config.summary.models = [model]

    sources = build_chain(config)
    if method != "auto":
        sources = [source for source in sources if source.name == method]

    started = time.monotonic()
    pipeline = TranscriptPipeline(config=config, sources=sources)
    try:
        result = pipeline.run(
            url,
            language,
            summarize=True,
            use_cache=(method == "auto"),
        )
    except PipelineError as exc:
        attempts = [a.as_dict() for a in getattr(exc, "attempts", [])]
        return {
            "ok": False,
            "error": str(exc),
            "error_code": getattr(exc, "code", "error"),
            "elapsed_s": round(time.monotonic() - started, 2),
            "cost_usd": round(sum(a.get("cost_usd", 0.0) for a in attempts), 6),
            "attempts": attempts,
        }

    data = result.as_dict(include_segments=True, include_summary=True)
    data["ok"] = True
    data["error"] = None
    return data


def load_logs(path: Path | None = None) -> list[dict]:
    """Return every saved run. Missing or unreadable files count as empty."""
    log_file = path or LOG_FILE
    if not log_file.exists():
        return []
    try:
        payload = json.loads(log_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read %s", log_file)
        return []
    return payload if isinstance(payload, list) else []


def append_log(report: dict, request: dict, path: Path | None = None) -> dict:
    """Append one run to the JSON log. Existing entries are never removed."""
    log_file = path or LOG_FILE
    summary = report.get("summary") or {}
    transcript = report.get("transcript") or {}
    entry = {
        "saved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "url": request.get("url"),
        "lang": request.get("lang"),
        "method": request.get("method") or "auto",
        "model": request.get("model") or "auto",
        "ok": bool(report.get("ok")),
        "error": report.get("error"),
        "elapsed_s": report.get("elapsed_s"),
        "cost_usd": report.get("cost_usd"),
        "source": transcript.get("provider") or transcript.get("source"),
        "summary_provider": summary.get("provider"),
        "summary_cost_usd": summary.get("cost_usd"),
        "summary_elapsed_s": summary.get("elapsed_s"),
        "attempts": report.get("attempts") or [],
    }
    with _LOG_LOCK:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        entries = load_logs(log_file)
        entries.append(entry)
        log_file.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return entry


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A003
        logger.info("%s - %s", self.address_string(), format % args)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/api/options":
            self._json(200, available_options())
            return
        if path == "/api/logs":
            self._json(200, {"logs": load_logs()})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path != "/api/run":
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"ok": False, "error": "Invalid JSON", "attempts": []})
            return
        try:
            report = run_job(payload)
            if payload.get("url"):
                append_log(report, payload)
            self._json(200, report)
        except Exception as exc:  # noqa: BLE001 - UI must report, not crash
            logger.exception("UI run failed")
            report = {"ok": False, "error": str(exc), "attempts": []}
            if payload.get("url"):
                append_log(report, payload)
            self._json(500, report)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"UI: http://{HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
