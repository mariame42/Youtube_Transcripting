"""Summarisation via OpenRouter.

OpenRouter is a gateway, not a model: one key reaches Gemini, Qwen, DeepSeek and
others behind an OpenAI-compatible endpoint. That matters here because Arabic
summary quality is an open question on this project -- published benchmarks put
Gemini ahead on Modern Standard Arabic and Qwen ahead on dialects -- and a
gateway lets the model be a config value that can be A/B tested on real samples
rather than a dependency baked into the code.

The provider is kept behind :class:`~.base.SummarizerBase` so swapping in a
first-party SDK later is a sibling module, not a rewrite.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable

import requests

from ..errors import ConfigurationError, SummarizationFailed
from ..models import KeyPoint, QuestionAnswer, Segment, Summary, VideoMetadata
from .base import SummarizerBase, SummaryEventCallback
from .grounding import verify
from .partial_json import parse_partial
from .prompts import (
    SUMMARY_SCHEMA,
    build_system_prompt,
    build_user_message,
    normalise_language,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class OpenRouterSummarizer(SummarizerBase):
    """Generates summary, key points and Q&A in a single request.

    One call rather than three: the model already holds the transcript in
    context, and splitting the work would re-send it per request -- paying input
    tokens two extra times for no quality gain. Translation rides along in the
    same call for the same reason.
    """

    name = "openrouter"

    @property
    def available(self) -> bool:
        return bool(self.config.summary.enabled and self.config.summary.api_key)

    @property
    def unavailable_reason(self) -> str:
        if not self.config.summary.enabled:
            return "Disabled via ENABLE_SUMMARY"
        return "OPENROUTER_API_KEY is not set"

    def summarize(
        self,
        segments: list[Segment],
        target_language: str,
        metadata: VideoMetadata | None = None,
        source_language: str | None = None,
        on_event: SummaryEventCallback | None = None,
    ) -> Summary:
        cfg = self.config.summary
        if not cfg.api_key:
            raise ConfigurationError("OPENROUTER_API_KEY is not set")
        if not segments:
            raise SummarizationFailed("Cannot summarise an empty transcript")

        user_message = build_user_message(
            segments,
            title=metadata.title if metadata else None,
            duration_s=metadata.duration_s if metadata else None,
            source_language=source_language,
            max_chars=cfg.max_transcript_chars,
        )
        truncated = "[transcript truncated]" in user_message

        started = time.monotonic()
        last_error = "unknown error"

        # Model preference order, not a load balancer: the first entry is the
        # quality choice and later ones exist for when it is rate-limited or
        # down. A failure here is reported, never silently downgraded.
        for model in cfg.models:
            logger.info("Trying summary model %s", model)
            shown = False

            def on_partial(fields: dict, model: str = model) -> None:
                nonlocal shown
                shown = True
                on_event("summary_partial", {"model": model, **fields})

            try:
                if on_event is None:
                    payload, usage = self._request(model, target_language, user_message)
                else:
                    payload, usage = self._request_streaming(
                        model, target_language, user_message, on_partial
                    )
            except SummarizationFailed as exc:
                logger.warning("Summary model %s failed: %s", model, exc)
                last_error = str(exc)
                if shown:
                    on_event("summary_reset", {"model": model, "reason": last_error})
                continue

            summary = _parse(payload, provider=f"openrouter:{model}")
            summary.input_tokens = usage.get("prompt_tokens", 0)
            summary.output_tokens = usage.get("completion_tokens", 0)
            summary.cost_usd = float(usage.get("cost", 0.0) or 0.0)
            summary.elapsed_s = time.monotonic() - started
            summary.transcript_truncated = truncated

            # The prompt asks the model not to invent timestamps; this checks.
            written = list(summary.key_points)
            summary, report = verify(summary, segments)
            summary.grounding = report.as_dict()
            kept = {point.point for point in summary.key_points}
            summary.removed = [
                {
                    "timestamp": point.timestamp,
                    "point": point.point,
                    "reason": f"timestamp {point.timestamp} is not in the transcript",
                }
                for point in written
                if point.point not in kept
            ]

            logger.info(
                "Summarised with %s in %.1fs: %d key points, %d questions, "
                "%.0f%% citations verified ($%.5f)",
                model,
                summary.elapsed_s,
                len(summary.key_points),
                len(summary.questions),
                report.grounded_ratio * 100,
                summary.cost_usd,
            )
            return summary

        raise SummarizationFailed(f"Every summary model failed: {last_error}")

    # ----------------------------------------------------------------- #

    def _request_streaming(
        self,
        model: str,
        target_language: str,
        user_message: str,
        on_partial: Callable[[dict], None],
    ) -> tuple[dict, dict]:
        """Like :meth:`_request`, reporting the summary while it is written.

        Falls back to one non-streamed call when the provider refuses to
        stream, so streaming never costs a summary that would have worked.
        """
        try:
            return self._request(model, target_language, user_message, on_partial=on_partial)
        except _StreamingRefused as exc:
            logger.info("%s would not stream (%s); asking without streaming", model, exc)
            return self._request(model, target_language, user_message)

    def _request(
        self,
        model: str,
        target_language: str,
        user_message: str,
        on_partial: Callable[[dict], None] | None = None,
    ) -> tuple[dict, dict]:
        """One chat completion, returning the parsed JSON payload and usage."""
        cfg = self.config.summary
        url = f"{cfg.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
            # OpenRouter attributes traffic by these; harmless but polite.
            "HTTP-Referer": "https://github.com/mariame42/Youtube_Transcripting",
            "X-Title": "YouTube Transcript Pipeline",
        }
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": build_system_prompt(target_language)},
                {"role": "user", "content": user_message},
            ],
            "max_tokens": cfg.max_output_tokens,
            "temperature": cfg.temperature,
            # Constrain the shape at the decoder rather than hoping for valid
            # JSON and repairing it afterwards.
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "video_summary", "strict": True, "schema": SUMMARY_SCHEMA},
            },
            # Ask OpenRouter to report what the call actually cost, so the run
            # reports measured spend instead of a rate-card estimate.
            "usage": {"include": True},
        }
        streaming = on_partial is not None
        if streaming:
            body["stream"] = True

        for attempt in range(cfg.max_retries + 1):
            try:
                response = requests.post(
                    url,
                    headers=headers,
                    json=body,
                    timeout=cfg.request_timeout_s,
                    stream=streaming,
                )
            except requests.RequestException as exc:
                last = f"could not reach OpenRouter: {exc}"
            else:
                if response.status_code == 200:
                    if streaming and "text/event-stream" in response.headers.get(
                        "content-type", ""
                    ):
                        return _read_stream(response, on_partial)
                    return _extract(response.json())
                last = f"HTTP {response.status_code}: {response.text[:300]}"
                if streaming and response.status_code == 400:
                    raise _StreamingRefused(last)
                if response.status_code in (401, 403):
                    raise ConfigurationError(f"OpenRouter rejected the API key: {last}")
                if response.status_code == 402:
                    raise SummarizationFailed(f"OpenRouter credit exhausted: {last}")
                if response.status_code not in _RETRYABLE_STATUS:
                    break
                wait = float(response.headers.get("retry-after", 2**attempt))
                logger.warning("OpenRouter %s; retrying in %.0fs", last, wait)
                time.sleep(min(wait, 30.0))
                continue

            if attempt < cfg.max_retries:
                time.sleep(2**attempt)

        raise SummarizationFailed(last)


class _StreamingRefused(Exception):
    """The provider rejected a streamed request it might accept unstreamed."""


#: Re-parsing the growing JSON on every token is cheap, but sending each one
#: to the page is not; this caps updates at roughly ten a second.
_PARTIAL_INTERVAL_S = 0.1


def _read_stream(
    response: requests.Response, on_partial: Callable[[dict], None]
) -> tuple[dict, dict]:
    """Collect a server-sent chat-completion stream, reporting it as it grows.

    The JSON is assembled from ``delta.content`` pieces; OpenRouter sends the
    usage (with cost) in the final chunk, and errors that happen after the
    response started arrive as a chunk with an ``error`` field rather than an
    HTTP status.
    """
    content = ""
    usage: dict = {}
    finish_reason = None
    last_sent: dict = {}
    last_time = 0.0

    def report(force: bool = False) -> None:
        nonlocal last_sent, last_time
        now = time.monotonic()
        if not force and now - last_time < _PARTIAL_INTERVAL_S:
            return
        fields = {k: v for k, v in parse_partial(content).items() if k in _SHOWN_FIELDS}
        if fields and fields != last_sent:
            on_partial(fields)
            last_sent, last_time = fields, now

    try:
        # Split bytes, then decode: requests would decode text/event-stream as
        # Latin-1 and split on Unicode line breaks, and UTF-8 Arabic contains
        # bytes (0x85) that Latin-1 reads as one, cutting chunks in half.
        for raw in response.iter_lines():
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            if not line or not line.startswith("data:"):
                continue  # blank separators and ": OPENROUTER PROCESSING" keep-alives
            data = line[len("data:") :].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("error"):
                error = chunk["error"]
                message = error.get("message") if isinstance(error, dict) else error
                raise SummarizationFailed(f"OpenRouter stream error: {message}")
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                piece = (choice.get("delta") or {}).get("content")
                if piece:
                    content += piece
                    report()
                finish_reason = choice.get("finish_reason") or finish_reason
    except requests.RequestException as exc:
        raise SummarizationFailed(f"OpenRouter stream broke off: {exc}") from exc
    finally:
        response.close()

    report(force=True)
    return _extract(
        {
            "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
            "usage": usage,
        }
    )


_SHOWN_FIELDS = ("title", "summary", "key_points", "questions")


def _extract(response: dict) -> tuple[dict, dict]:
    """Pull the JSON object and usage out of a chat-completion response."""
    choices = response.get("choices") or []
    if not choices:
        raise SummarizationFailed("OpenRouter returned no choices")

    message = choices[0].get("message") or {}
    content = (message.get("content") or "").strip()
    if not content:
        reason = choices[0].get("finish_reason")
        raise SummarizationFailed(f"OpenRouter returned empty content (finish_reason={reason})")

    # Structured outputs should make this exact, but some providers still wrap
    # the object in a markdown fence. Strip it rather than fail the run.
    if content.startswith("```"):
        content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

    try:
        payload = json.loads(content)
    except ValueError as exc:
        raise SummarizationFailed(f"Model did not return valid JSON: {content[:200]}") from exc

    return payload, response.get("usage") or {}


def _parse(payload: dict, provider: str) -> Summary:
    """Build a :class:`Summary`, tolerating missing optional fields."""
    key_points = [
        KeyPoint(timestamp=str(item.get("timestamp", "")), point=str(item.get("point", "")).strip())
        for item in payload.get("key_points") or []
        if str(item.get("point", "")).strip()
    ]
    questions = [
        QuestionAnswer(
            question=str(item.get("question", "")).strip(),
            answer=str(item.get("answer", "")).strip(),
            timestamps=[str(t) for t in (item.get("timestamps") or [])],
        )
        for item in payload.get("questions") or []
        if str(item.get("question", "")).strip()
    ]

    summary_text = str(payload.get("summary", "")).strip()
    if not summary_text and not key_points:
        raise SummarizationFailed("Model returned neither a summary nor any key points")

    return Summary(
        language=normalise_language(str(payload.get("language", ""))),
        title=str(payload.get("title", "")).strip(),
        summary=summary_text,
        key_points=key_points,
        questions=questions,
        coverage_note=str(payload.get("coverage_note", "")).strip(),
        provider=provider,
    )
