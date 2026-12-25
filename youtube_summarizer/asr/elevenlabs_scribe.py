"""ElevenLabs Scribe. The Arabic answer.

The reason this backend exists is Arabic accuracy. On code-switched Arabic
speech, Scribe v2 reports 13.1% WER on Egyptian Arabic, roughly a 3.5x margin
over the next system tested; Whisper large-v3 averages 36.9% WER across the Open
Universal Arabic ASR leaderboard and 44.4% on Gulf call-centre audio. At
$0.20/audio-hour it is 5x the price of Groq's turbo Whisper, which is a sane
trade for Arabic and a bad one for English -- hence the split preference lists
in :class:`~youtube_summarizer.config.ASRConfig`.

Scribe returns *word-level* timings rather than segments, so this module groups
words into readable, timestamped segments itself (see :func:`_group_words`).
Words tagged ``audio_event`` -- laughter, music, applause -- are kept verbatim in
the text so the speechless-video check downstream can see them.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import requests

from ..errors import ASRKeyRejected, TranscriptionFailed
from ..models import Segment
from ..pricing import asr_cost_usd
from .base import ASRBackend, ASRResult

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}

#: Segment-building limits. Scribe gives words; these turn them into lines that
#: read like captions instead of a wall of text.
_MAX_SEGMENT_SECONDS = 12.0
_MAX_SEGMENT_CHARS = 180
#: A pause longer than this is treated as a natural segment break.
_PAUSE_BREAK_SECONDS = 0.8
_SENTENCE_END = (".", "!", "?", "۔", "؟", "…")


class ElevenLabsScribeBackend(ASRBackend):
    @property
    def available(self) -> bool:
        return bool(self.config.elevenlabs_api_key)

    @property
    def unavailable_reason(self) -> str:
        return "ELEVENLABS_API_KEY is not set"

    def transcribe(self, path: Path, language: str | None, duration_s: float) -> ASRResult:
        url = f"{self.config.elevenlabs_base_url}/speech-to-text"
        headers = {"xi-api-key": self.config.elevenlabs_api_key or ""}
        data = {
            "model_id": self.model,
            "timestamps_granularity": "word",
            "diarize": "false",
        }
        if language:
            data["language_code"] = language

        payload = self._post_with_retries(url, headers, data, path)

        words = payload.get("words") or []
        segments = _group_words(words)
        if not segments:
            # Fall back to the untimed text field, and if that is empty too,
            # return an empty result rather than raising: a successful call that
            # found no speech is a fact about the audio, which the caller turns
            # into a no-speech verdict.
            text = (payload.get("text") or "").strip()
            if text:
                segments = [Segment(start=0.0, duration=duration_s, text=text)]

        # Scribe reports the audio it actually billed; prefer it over our estimate.
        billed = float(payload.get("audio_duration_secs") or duration_s)

        return ASRResult(
            segments=segments,
            language=payload.get("language_code") or language,
            cost_usd=asr_cost_usd(self.backend_id, billed),
        )

    def _post_with_retries(self, url: str, headers: dict, data: dict, path: Path) -> dict:
        last_error = "unknown error"
        for attempt in range(self.config.max_retries + 1):
            try:
                with path.open("rb") as handle:
                    response = requests.post(
                        url,
                        headers=headers,
                        data=data,
                        files={"file": (path.name, handle, "application/octet-stream")},
                        timeout=self.config.request_timeout_s,
                    )
            except requests.RequestException as exc:
                last_error = str(exc)
            else:
                if response.status_code == 200:
                    return response.json()
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                if response.status_code in (401, 403):
                    raise ASRKeyRejected(
                        f"ElevenLabs rejected the API key. Check ELEVENLABS_API_KEY in .env. "
                        f"({last_error})"
                    )
                if response.status_code not in _RETRYABLE_STATUS:
                    break
                wait = float(response.headers.get("retry-after", 2**attempt))
                logger.warning(
                    "Scribe transcription of %s failed (%s); retrying in %.0fs",
                    path.name,
                    last_error,
                    wait,
                )
                time.sleep(min(wait, 30.0))
                continue

            if attempt < self.config.max_retries:
                time.sleep(2**attempt)

        raise TranscriptionFailed(f"Scribe transcription of {path.name} failed: {last_error}")


#: Punctuation that attaches to the preceding word rather than starting a new
#: one, so no separator is inserted before it. Includes Arabic comma, semicolon,
#: question mark and full stop.
_CLITIC_PUNCTUATION = ".,!?;:'\")]}…،؛؟۔»"


def _group_words(words: list[dict]) -> list[Segment]:
    """Turn Scribe's word stream into timestamped segments.

    A segment is closed at the first of: a sentence-ending punctuation mark, a
    pause longer than ``_PAUSE_BREAK_SECONDS``, ``_MAX_SEGMENT_SECONDS``, or
    ``_MAX_SEGMENT_CHARS``. ``audio_event`` tokens are kept so non-speech audio
    stays visible.

    Word separation does not rely on ``spacing`` tokens being present. Scribe
    normally emits them, but a stream of bare ``word`` tokens would otherwise be
    concatenated without separators -- which in Latin script looks like a typo
    and in Arabic, where words carry no visual break of their own, produces an
    unreadable run of joined letters.
    """
    segments: list[Segment] = []
    buffer: list[str] = []
    start: float | None = None
    end: float = 0.0

    def flush() -> None:
        nonlocal buffer, start
        if buffer and start is not None:
            text = "".join(buffer).strip()
            if text:
                segments.append(Segment(start=start, duration=max(end - start, 0.0), text=text))
        buffer = []
        start = None

    for word in words:
        kind = word.get("type", "word")
        if kind == "spacing":
            if buffer and not buffer[-1].endswith(" "):
                buffer.append(" ")
            continue

        text = word.get("text") or ""
        if not text.strip():
            continue

        word_start = float(word.get("start", end))
        word_end = float(word.get("end", word_start))

        if start is not None and (word_start - end) > _PAUSE_BREAK_SECONDS:
            flush()

        if start is None:
            start = word_start
        elif (
            buffer
            and not buffer[-1].endswith(" ")
            and not text[:1].isspace()
            and text[:1] not in _CLITIC_PUNCTUATION
        ):
            # Two adjacent word tokens with no spacing token between them.
            buffer.append(" ")
        buffer.append(text)
        end = word_end

        joined = "".join(buffer)
        if (
            text.strip().endswith(_SENTENCE_END)
            or (end - start) >= _MAX_SEGMENT_SECONDS
            or len(joined) >= _MAX_SEGMENT_CHARS
        ):
            flush()

    flush()
    return segments
