"""Grade transcripts and summaries with a stronger model.

There is no reference transcript to score against, so the judge compares the
candidates with each other and with what is known about the video. It sees
them under neutral letters (A, B, C...) rather than method names, so a name
like "ElevenLabs" or "Supadata" cannot sway the grade.
"""

from __future__ import annotations

import json
import logging
import string

import requests

from youtube_summarizer.config import SummaryConfig
from youtube_summarizer.errors import PipelineError
from youtube_summarizer.models import Segment, VideoMetadata
from youtube_summarizer.summarize.openrouter import _extract
from youtube_summarizer.summarize.prompts import render_transcript

logger = logging.getLogger(__name__)

#: Every transcript is cut to the same length so each one gets an equal
#: reading and a long video cannot run the judge's bill up unbounded.
TRANSCRIPT_CHARS = 15_000
#: The summaries are judged against one transcript, so it can be longer.
SOURCE_CHARS = 40_000

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class JudgeFailed(Exception):
    """The judge could not return a usable grade."""


def _ranking_schema(name_key: str, criteria: tuple[str, ...]) -> dict:
    item = {
        "type": "object",
        "properties": {
            name_key: {"type": "string"},
            "score": {"type": "integer"},
            **{c: {"type": "integer"} for c in criteria},
            "reasons": {"type": "string"},
        },
        "required": [name_key, "score", *criteria, "reasons"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "ranking": {"type": "array", "items": item},
            "best": {"type": "string"},
            "verdict": {"type": "string"},
        },
        "required": ["ranking", "best", "verdict"],
        "additionalProperties": False,
    }


TRANSCRIPT_CRITERIA = ("accuracy", "completeness", "readability")
SUMMARY_CRITERIA = ("faithfulness", "coverage", "language")

TRANSCRIPT_PROMPT = """You grade speech transcripts of one YouTube video.
Several systems transcribed the same video. You get each transcript under a
letter. There is no reference transcript: judge them against each other and
against the title and length of the video.

Score each from 1 (unusable) to 10 (flawless):
- accuracy: words that look misheard, invented, or garbled; names and numbers
  that disagree with the other transcripts
- completeness: missing passages, gaps in the timestamps, cut-off endings
- readability: punctuation, sentence breaks, tags like [Music] mixed into speech
- score: your overall grade, not an average

Give two or three short sentences of reasons per transcript, quoting a specific
example where you can. "best" is the letter of the transcript you would trust
most. "verdict" is one sentence on how they differ overall.
Write the reasons and verdict in English."""

SUMMARY_PROMPT = """You grade summaries of one YouTube video.
Several models summarised the same transcript. You get the transcript, then each
summary under a letter.

Score each from 1 (unusable) to 10 (flawless):
- faithfulness: every claim is supported by the transcript; nothing invented;
  cited timestamps point at the right moment
- coverage: the main points, key points and questions a viewer would need
- language: written clearly and naturally in the summary's language
- score: your overall grade, not an average

Give two or three short sentences of reasons per summary, quoting a specific
example where you can. "best" is the letter of the summary you would hand to a
viewer. "verdict" is one sentence on how they differ overall.
Write the reasons and verdict in English."""


class Judge:
    """Calls the judge model on OpenRouter with a strict JSON schema."""

    def __init__(self, config: SummaryConfig) -> None:
        self.config = config
        self.model = config.judge_model

    @property
    def available(self) -> bool:
        return bool(self.config.enabled and self.config.api_key)

    @property
    def unavailable_reason(self) -> str:
        if not self.config.enabled:
            return "Summaries are turned off (ENABLE_SUMMARY), so the judge is too"
        return "OPENROUTER_API_KEY is not set, so there is no judge"

    def judge_transcripts(
        self, metadata: VideoMetadata, transcripts: dict[str, list[Segment]]
    ) -> dict:
        letters = _letters(transcripts)
        about = [f"Video id: {metadata.video_id}"]
        if metadata.title:
            about.append(f"Title: {metadata.title}")
        if metadata.duration_s:
            about.append(f"Length: {metadata.duration_s / 60:.1f} minutes")
        parts = ["\n".join(about)]
        for letter, method in letters.items():
            text = render_transcript(transcripts[method], max_chars=TRANSCRIPT_CHARS)
            parts.append(f"=== Transcript {letter} ===\n{text}")
        payload, cost = self._ask(
            TRANSCRIPT_PROMPT,
            "\n\n".join(parts),
            _ranking_schema("transcript", TRANSCRIPT_CRITERIA),
        )
        return _named(payload, letters, "transcript", "method", TRANSCRIPT_CRITERIA, cost)

    def judge_summaries(self, segments: list[Segment], summaries: dict[str, dict]) -> dict:
        letters = _letters(summaries)
        parts = [f"=== Transcript ===\n{render_transcript(segments, max_chars=SOURCE_CHARS)}"]
        for letter, model in letters.items():
            shown = {
                key: summaries[model].get(key)
                for key in ("language", "title", "summary", "key_points", "questions")
            }
            parts.append(f"=== Summary {letter} ===\n{json.dumps(shown, ensure_ascii=False)}")
        payload, cost = self._ask(
            SUMMARY_PROMPT, "\n\n".join(parts), _ranking_schema("summary", SUMMARY_CRITERIA)
        )
        return _named(payload, letters, "summary", "model", SUMMARY_CRITERIA, cost)

    def _ask(self, system: str, user: str, schema: dict) -> tuple[dict, float]:
        if not self.available:
            raise JudgeFailed(self.unavailable_reason)
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            # Reasoning models spend part of this budget thinking before the
            # JSON, so it is well above what the answer itself needs.
            "max_tokens": 16_000,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "ranking", "strict": True, "schema": schema},
            },
            "usage": {"include": True},
        }
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "X-Title": "YouTube Transcript Pipeline",
        }
        last = "unknown error"
        for attempt in range(self.config.max_retries + 1):
            try:
                response = requests.post(
                    f"{self.config.base_url}/chat/completions",
                    headers=headers,
                    json=body,
                    timeout=self.config.request_timeout_s,
                )
            except requests.RequestException as exc:
                last = f"could not reach OpenRouter: {exc}"
                continue
            if response.status_code == 200:
                try:
                    payload, usage = _extract(response.json())
                except PipelineError as exc:
                    raise JudgeFailed(f"{self.model} gave an unusable answer: {exc}") from exc
                return payload, float(usage.get("cost", 0.0) or 0.0)
            last = f"HTTP {response.status_code}: {response.text[:200]}"
            if response.status_code not in _RETRYABLE_STATUS:
                break
            logger.warning("Judge %s failed (%s), attempt %d", self.model, last, attempt + 1)
        raise JudgeFailed(f"{self.model} failed: {last}")


def _letters(items: dict) -> dict[str, str]:
    return dict(zip(string.ascii_uppercase, items, strict=False))


def _named(
    payload: dict,
    letters: dict[str, str],
    name_key: str,
    out_key: str,
    criteria: tuple[str, ...],
    cost: float,
) -> dict:
    """Map the judge's letters back to names, best first, with scores kept in 1-10."""

    def letter_of(value: str) -> str:
        return str(value).strip().upper().removeprefix(name_key.upper()).strip()[:1]

    ranking = []
    for item in payload.get("ranking") or []:
        name = letters.get(letter_of(item.get(name_key, "")))
        if name is None or any(r[out_key] == name for r in ranking):
            continue
        ranking.append(
            {
                out_key: name,
                "score": _clamp(item.get("score")),
                **{c: _clamp(item.get(c)) for c in criteria},
                "reasons": str(item.get("reasons", "")).strip(),
            }
        )
    if not ranking:
        raise JudgeFailed("The judge's answer did not grade any of the candidates")
    ranking.sort(key=lambda r: r["score"], reverse=True)
    best = letters.get(letter_of(payload.get("best", "")))
    if best is None or all(r[out_key] != best for r in ranking):
        best = ranking[0][out_key]
    return {
        "ranking": ranking,
        "best": best,
        "verdict": str(payload.get("verdict", "")).strip(),
        "cost_usd": round(cost, 6),
    }


def _clamp(value) -> int:
    try:
        return max(1, min(10, int(value)))
    except (TypeError, ValueError):
        return 1
