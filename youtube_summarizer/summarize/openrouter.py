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

import requests

from ..errors import ConfigurationError, SummarizationFailed
from ..models import KeyPoint, QuestionAnswer, Segment, Summary, VideoMetadata
from .base import SummarizerBase
from .grounding import verify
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
            try:
                payload, usage = self._request(model, target_language, user_message)
            except SummarizationFailed as exc:
                logger.warning("Summary model %s failed: %s", model, exc)
                last_error = str(exc)
                continue

            summary = _parse(payload, provider=f"openrouter:{model}")
            summary.input_tokens = usage.get("prompt_tokens", 0)
            summary.output_tokens = usage.get("completion_tokens", 0)
            summary.cost_usd = float(usage.get("cost", 0.0) or 0.0)
            summary.elapsed_s = time.monotonic() - started
            summary.transcript_truncated = truncated

            # The prompt asks the model not to invent timestamps; this checks.
            summary, report = verify(summary, segments)
            summary.grounding = report.as_dict()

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

    def _request(self, model: str, target_language: str, user_message: str) -> tuple[dict, dict]:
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

        for attempt in range(cfg.max_retries + 1):
            try:
                response = requests.post(
                    url, headers=headers, json=body, timeout=cfg.request_timeout_s
                )
            except requests.RequestException as exc:
                last = f"could not reach OpenRouter: {exc}"
            else:
                if response.status_code == 200:
                    return _extract(response.json())
                last = f"HTTP {response.status_code}: {response.text[:300]}"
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
