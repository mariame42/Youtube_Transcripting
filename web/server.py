"""Minimal local UI for the transcript and summary pipeline.

make ui
# then open http://127.0.0.1:8765
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from youtube_summarizer.asr import build_backend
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
_PROGRESS_LOCK = threading.Lock()
_PROGRESS = {"running": False, "step": "", "started": 0.0}

MODEL_LABELS = {
    "qwen/qwen4-35b-a3b": "Qwen",
    "deepseek/deepseek-v4.1-flash-1214": "DeepSeek",
    "google/gemini-2.5-flash-lite": "Gemini Flash Lite",
}

METHOD_LABELS = {
    "auto": "Auto: try methods in order",
    "youtube_captions": "YouTube captions via youtube-transcript-api",
    "ytdlp_captions": "YouTube captions via yt-dlp",
    "supadata": "Supadata transcript API",
    "transcriptyt": "TranscriptYT transcript API",
    "speech_recognition": "Speech recognition (audio to text)",
    "elevenlabs": "Speech recognition with ElevenLabs Scribe",
    "local_whisper": "Speech recognition with local Whisper",
}

#: Methods that are the speech-recognition tier pinned to one engine, so the
#: page can offer a single engine instead of the configured preference order.
SPEECH_ENGINES = {"elevenlabs": "elevenlabs", "local_whisper": "local"}
_DEFAULT_ENGINE_IDS = {"elevenlabs": "elevenlabs:scribe_v2", "local": "local:faster-whisper"}


def speech_engine_id(config: Config, provider: str) -> str:
    """The configured ``provider:model`` id for ``provider``, or its default."""
    for backend_id in [*config.asr.arabic_backends, *config.asr.backends]:
        if backend_id.split(":", 1)[0] == provider:
            return backend_id
    return _DEFAULT_ENGINE_IDS[provider]


def method_sources(config: Config, method: str) -> list:
    """The sources that run for ``method``; pins the speech engine in ``config``."""
    if method in SPEECH_ENGINES:
        engine = speech_engine_id(config, SPEECH_ENGINES[method])
        config.asr.backends = [engine]
        config.asr.arabic_backends = [engine]
    sources = build_chain(config)
    if method == "auto":
        return sources
    source_name = "speech_recognition" if method in SPEECH_ENGINES else method
    return [source for source in sources if source.name == source_name]


def how_to_enable(reason: str) -> str:
    """A setup reason plus the step that fixes it."""
    if reason.endswith("is not set"):
        return f"{reason}. Add it to the .env file, then restart the server (make ui)."
    if reason.startswith("Disabled via "):
        flag = reason.removeprefix("Disabled via ")
        return f"It is turned off. Set {flag}=true in .env, then restart the server (make ui)."
    if "not installed" in reason:
        return f"{reason}. Run make install-asr, then restart the server (make ui)."
    return reason


def available_options(config: Config | None = None) -> dict:
    """Methods and summary models that can actually run on this machine."""
    config = config or Config.from_env()
    methods = [{"id": "auto", "label": METHOD_LABELS["auto"], "available": True, "reason": ""}]

    def add(method: str, available: bool, reason: str) -> None:
        methods.append(
            {
                "id": method,
                "label": METHOD_LABELS.get(method, method),
                "available": available,
                "reason": "" if available else how_to_enable(reason),
            }
        )

    for source in build_chain(config):
        add(source.name, source.available, source.unavailable_reason)
        if source.name == "speech_recognition":
            for method, provider in SPEECH_ENGINES.items():
                backend = build_backend(speech_engine_id(config, provider), config.asr)
                if not source.available:
                    add(method, False, source.unavailable_reason)
                else:
                    add(method, backend.available, backend.unavailable_reason)

    models: list[str] = []
    if config.summary.enabled and config.summary.configured:
        models = list(config.summary.models)

    return {
        "languages": ["en", "ar"],
        "methods": methods,
        "models": models,
        "summary_available": bool(models),
        "judge_available": bool(models),
        "judge_model": config.summary.judge_model,
    }


def set_progress(step: str, running: bool | None = None) -> None:
    """Record the step the current UI run is on."""
    with _PROGRESS_LOCK:
        if running is not None:
            _PROGRESS["running"] = running
            if running:
                _PROGRESS["started"] = time.monotonic()
        if step:
            _PROGRESS["step"] = step


def current_progress() -> dict:
    """Return the live step for the page to poll while a run is in flight."""
    with _PROGRESS_LOCK:
        started = float(_PROGRESS["started"] or 0.0)
        elapsed = round(time.monotonic() - started, 1) if _PROGRESS["running"] and started else 0.0
        return {
            "running": bool(_PROGRESS["running"]),
            "step": str(_PROGRESS["step"] or ""),
            "elapsed_s": elapsed,
        }


def friendly_step(message: str) -> str | None:
    """Turn a pipeline log line into a short status the page can show."""
    text = message.strip()
    if text.startswith("Processing "):
        return "Looking up the video"
    if text.startswith("Cache hit"):
        return "Loaded transcript from cache"
    if text.startswith("Summary cache hit"):
        return "Loaded summary from cache"
    if text.startswith("Trying summary model "):
        model = text.removeprefix("Trying summary model ").strip()
        return f"Trying summary model {MODEL_LABELS.get(model, model)}"
    if text.startswith("Trying "):
        name = text.removeprefix("Trying ").strip()
        return f"Trying {METHOD_LABELS.get(name, name)}"
    if text.startswith("Skipping "):
        name, _, reason = text.removeprefix("Skipping ").partition(":")
        label = METHOD_LABELS.get(name.strip(), name.strip())
        return f"Skipping {label}" + (f": {reason.strip()}" if reason.strip() else "")
    if " did not deliver:" in text:
        name = text.split(" did not deliver:", 1)[0]
        return f"{METHOD_LABELS.get(name, name)} did not work, trying the next method"
    if text.startswith("Downloading audio"):
        return "Downloading audio for speech recognition"
    if text.startswith("Transcribing "):
        return "Transcribing audio with speech recognition"
    if text.startswith("Summarising with "):
        model = text.removeprefix("Summarising with ").strip()
        return f"Writing the summary with {MODEL_LABELS.get(model, model)}"
    if " resolved via " in text:
        return "Transcript ready"
    if text.startswith("Summary model ") and " failed:" in text:
        model = text.removeprefix("Summary model ").split(" failed:", 1)[0]
        return f"{MODEL_LABELS.get(model, model)} failed, trying the next summary model"
    return None


class _ProgressLogHandler(logging.Handler):
    def __init__(self, on_step: Callable[[str], None] | None = None) -> None:
        super().__init__()
        self.on_step = on_step

    def emit(self, record: logging.LogRecord) -> None:
        step = friendly_step(record.getMessage())
        if step:
            set_progress(step)
            if self.on_step is not None:
                self.on_step(step)


#: Event that stamps each timing, and the timing it stamps. The first matching
#: event wins, so "first shown" means the first segment, not the latest.
_TIMING_EVENTS = {
    "segment": "transcript_first_s",
    "transcript_done": "transcript_done_s",
    "summary_start": "summary_start_s",
    "summary_partial": "summary_first_s",
    "summary_done": "summary_end_s",
    "summary_failed": "summary_end_s",
}

TIMING_KEYS = (
    "transcript_first_s",
    "transcript_done_s",
    "summary_start_s",
    "summary_first_s",
    "summary_end_s",
)


class Timeline:
    """Seconds since the request started at which each stage was reached."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.marks: dict[str, float] = {}

    def record(self, kind: str) -> None:
        key = _TIMING_EVENTS.get(kind)
        if key and key not in self.marks:
            self.marks[key] = round(time.monotonic() - self.started, 2)
        # A summary that arrives whole (cache hit, non-streaming model) has its
        # first text at the same moment it ends.
        if kind == "summary_done" and "summary_first_s" not in self.marks:
            self.marks["summary_first_s"] = self.marks["summary_end_s"]

    def as_dict(self) -> dict:
        return {key: self.marks.get(key) for key in TIMING_KEYS}


ERROR_MESSAGES = {
    "invalid_url": "That is not a valid YouTube link.",
    "video_private": "This video is private.",
    "video_removed": "This video was removed or does not exist.",
    "video_age_restricted": "This video is age-restricted.",
    "video_region_blocked": "This video is blocked in this country.",
    "video_is_live": "This video is live, so there is no finished transcript yet.",
    "no_speech": "This video has no usable speech, so no summary was made.",
    "network_unavailable": "No internet connection. Check the network and try again.",
    "youtube_blocked": "YouTube blocked this computer. Try another network, or use Auto so Supadata can fetch the captions.",
    "summarization_failed": "The transcript worked, but the summary failed. Try another summary model.",
    "configuration_error": "A required setting or API key is missing.",
    "dependency_missing": "A required program is not installed. Run make install-asr for speech-to-text.",
}


def short_attempt_detail(attempt: dict) -> str:
    """One short line for why a method failed or was skipped."""
    code = attempt.get("error_code") or ""
    detail = str(attempt.get("detail") or "")
    outcome = attempt.get("outcome") or ""
    lowered = detail.lower()
    if outcome == "success":
        return "Worked"
    if code == "blocked_by_youtube" and outcome == "skipped":
        return "Skipped because YouTube blocked this computer"
    if code == "blocked_by_youtube":
        return "YouTube blocked this computer"
    if "rejected the api key" in lowered:
        return "API key rejected"
    if "timed out" in lowered or "timeout" in lowered:
        return "Timed out"
    if "could not reach" in lowered:
        return "Could not connect"
    if "unavailable" in lowered or "206" in lowered:
        return "No transcript available"
    if code == "captions_unavailable" or "no caption" in lowered:
        return "No captions found"
    if outcome == "skipped":
        return "Skipped"
    if detail:
        return "Did not work"
    return outcome or "Did not work"


_KEY_REJECTED = re.compile(r"(\w+ rejected the API key)\. (Check \w+ in \.env)")


def _speech_failure_reason(detail: str) -> str:
    """The part of a speech-to-text failure a person can act on."""
    rejected = _KEY_REJECTED.search(detail)
    if rejected:
        return f"{rejected.group(1)}. {rejected.group(2)}"
    if "out of credit" in detail.lower() or "quota" in detail.lower():
        return "the speech-to-text service is out of credit"
    return "speech-to-text failed"


def relabel_speech_attempts(attempts: list[dict], method: str) -> list[dict]:
    """Name the engine the user picked instead of the generic speech tier."""
    if method in SPEECH_ENGINES:
        for attempt in attempts:
            if attempt.get("source") == "speech_recognition":
                attempt["source"] = method
    return attempts


def friendly_error(
    code: str | None, message: str | None, attempts: list[dict] | None = None
) -> str:
    """Turn a pipeline failure into a short message for the page."""
    attempts = attempts or []
    if code in ERROR_MESSAGES:
        return ERROR_MESSAGES[code]
    if code == "all_sources_failed":
        reasons: list[str] = []
        if any(a.get("error_code") == "blocked_by_youtube" for a in attempts):
            reasons.append("YouTube blocked this computer")
        if any("timed out" in str(a.get("detail") or "").lower() for a in attempts):
            reasons.append("Supadata timed out")
        elif any(a.get("source") == "supadata" and a.get("outcome") == "failed" for a in attempts):
            reasons.append("Supadata did not return a transcript")
        speech_failures = [
            str(a.get("detail") or "")
            for a in attempts
            if a.get("source") in ("speech_recognition", *SPEECH_ENGINES)
            and a.get("outcome") == "failed"
        ]
        if speech_failures:
            reasons.append(_speech_failure_reason(speech_failures[-1]))
        if reasons:
            return "Could not get a transcript. " + ". ".join(reasons) + "."
        return "Could not get a transcript from any method."
    text = str(message or "Failed")
    if len(text) > 160:
        return "Could not finish this run. Try again, or pick another method."
    return text


def method_used(report: dict) -> str:
    """Name the method that produced the result, even when the run failed."""
    attempts = report.get("attempts") or []
    win = next((a for a in attempts if a.get("outcome") == "success"), None)
    if report.get("ok"):
        label = METHOD_LABELS.get((win or {}).get("source", ""), "")
        if not label:
            transcript = report.get("transcript") or {}
            label = transcript.get("provider") or transcript.get("source") or "Unknown method"
        return label
    if report.get("cache_hit"):
        return f"From cache: {report.get('error') or 'this run failed earlier'}"
    if win:
        return METHOD_LABELS.get(win.get("source", ""), win.get("source") or "Unknown method")
    tried = [
        METHOD_LABELS.get(a.get("source", ""), a.get("source") or "Unknown method")
        for a in attempts
        if a.get("outcome") != "skipped"
    ]
    if tried:
        return "None succeeded. Tried: " + ", ".join(tried)
    return report.get("error") or "Failed"


def run_job(payload: dict, send: Callable[[str, dict], None] | None = None) -> dict:
    """Run one UI request and always return a JSON-serialisable report.

    With ``send``, every pipeline event is forwarded as it happens, and the
    report carries the timings of each stage.
    """
    timeline = Timeline()

    def on_event(kind: str, data: dict) -> None:
        timeline.record(kind)
        if send is not None:
            send(kind, data)

    report = _run_job(payload, on_event, send)
    report["timings"] = timeline.as_dict()
    return report


def run_job_stream(payload: dict, send: Callable[[str, dict], None]) -> dict:
    """Stream one run through ``send``, ending with a ``done`` event."""
    report = run_job(payload, send)
    send("done", report)
    return report


def _run_job(
    payload: dict,
    on_event: Callable[[str, dict], None],
    send: Callable[[str, dict], None] | None,
) -> dict:
    url = str(payload.get("url") or "").strip()
    language = str(payload.get("lang") or "en").lower()
    method = str(payload.get("method") or "auto")
    model = str(payload.get("model") or "").strip()

    if not url:
        return {"ok": False, "error": "Paste a YouTube link.", "attempts": []}
    if language not in {"en", "ar"}:
        return {"ok": False, "error": "Language must be en or ar", "attempts": []}

    config = Config.from_env()
    options = available_options(config)
    offered = {item["id"]: item for item in options["methods"]}
    if method not in offered:
        return {"ok": False, "error": f"Unknown transcript method {method!r}", "attempts": []}
    if not offered[method]["available"]:
        return {
            "ok": False,
            "error": f"{offered[method]['label']} can't be used. {offered[method]['reason']}",
            "attempts": [],
        }
    if model and model != "auto" and model not in options["models"]:
        return {"ok": False, "error": f"Summary model {model!r} is not available", "attempts": []}
    if model and model != "auto":
        config.summary.models = [model]

    sources = method_sources(config, method)

    started = time.monotonic()
    pipeline = TranscriptPipeline(config=config, sources=sources)
    on_step = (lambda step: send("step", {"step": step})) if send is not None else None
    handler = _ProgressLogHandler(on_step)
    pipeline_logger = logging.getLogger("youtube_summarizer")
    pipeline_logger.addHandler(handler)
    set_progress("Looking up the video", running=True)
    try:
        try:
            result = pipeline.run(
                url,
                language,
                summarize=True,
                use_cache=(method == "auto"),
                on_event=on_event,
            )
        except PipelineError as exc:
            attempts = relabel_speech_attempts(
                [a.as_dict() for a in getattr(exc, "attempts", [])], method
            )
            code = getattr(exc, "code", "error")
            report = {
                "ok": False,
                "error": friendly_error(code, str(exc), attempts),
                "error_code": code,
                "elapsed_s": round(time.monotonic() - started, 2),
                "cost_usd": round(sum(a.get("cost_usd", 0.0) for a in attempts), 6),
                "attempts": attempts,
                "cache_hit": bool(getattr(exc, "cache_hit", False)),
            }
            report["method_used"] = method_used(report)
            return report

        data = result.as_dict(include_segments=True, include_summary=True)
        relabel_speech_attempts(data.get("attempts") or [], method)
        data["ok"] = True
        data["error"] = None
        if data.get("summary_error"):
            data["summary_error"] = friendly_error("summarization_failed", data["summary_error"])
        data["method_used"] = method_used(data)
        return data
    finally:
        pipeline_logger.removeHandler(handler)
        set_progress("", running=False)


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
        "cache_hit": bool(report.get("cache_hit")),
        "method_used": report.get("method_used") or method_used(report),
        "timings": report.get("timings") or {},
    }
    with _LOG_LOCK:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        entries = load_logs(log_file)
        entries.append(entry)
        log_file.write_text(
            json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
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
        if path == "/api/progress":
            self._json(200, current_progress())
            return
        if path == "/api/analyses":
            from analysis import store

            self._json(200, {"analyses": store.list_reports()})
            return
        if path.startswith("/api/analyses/"):
            from analysis import store

            report = store.load(path.removeprefix("/api/analyses/"))
            if report is None:
                self._json(404, {"error": "No saved analysis with that id"})
            else:
                self._json(200, report)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in {"/api/run", "/api/run/stream", "/api/analyze/stream"}:
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"ok": False, "error": "Invalid JSON", "attempts": []})
            return
        if path == "/api/run/stream":
            self._stream(payload)
            return
        if path == "/api/analyze/stream":
            self._analyze(payload)
            return
        try:
            report = run_job(payload)
            if payload.get("url"):
                append_log(report, payload)
            self._json(200, report)
        except Exception:  # noqa: BLE001 - UI must report, not crash
            logger.exception("UI run failed")
            report = {"ok": False, "error": "Could not finish this run. Try again.", "attempts": []}
            if payload.get("url"):
                append_log(report, payload)
            self._json(500, report)

    def _stream(self, payload: dict) -> None:
        send = self._open_event_stream()
        try:
            report = run_job_stream(payload, send)
        except Exception:  # noqa: BLE001 - UI must report, not crash
            logger.exception("UI stream run failed")
            report = {"ok": False, "error": "Could not finish this run. Try again.", "attempts": []}
            send("done", report)
        if payload.get("url"):
            append_log(report, payload)

    def _analyze(self, payload: dict) -> None:
        from analysis.runner import run_analysis

        send = self._open_event_stream()
        try:
            run_analysis(payload, send)
        except Exception:  # noqa: BLE001 - UI must report, not crash
            logger.exception("Analysis failed")
            send("done", {"error": "Could not finish this analysis. Try again."})

    def _open_event_stream(self) -> Callable[[str, dict], None]:
        """Server-sent events: one ``data:`` line per event, sent at once."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        lock = threading.Lock()
        connected = True

        def send(kind: str, data: dict) -> None:
            nonlocal connected
            if not connected:
                return
            body = json.dumps({"type": kind, **data}, ensure_ascii=False)
            with lock:
                try:
                    self.wfile.write(f"data: {body}\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    # The page went away; finish the run so it is still saved.
                    connected = False

        return send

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
