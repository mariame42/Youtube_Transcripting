"""Groq-hosted Whisper. The cheapest credible ASR on the market.

``whisper-large-v3-turbo`` at $0.04 per audio hour is roughly 9x cheaper than
OpenAI's own Whisper endpoint and 5x cheaper than ElevenLabs Scribe, with a
quoted 12% WER against large-v3's 10.3%. For English that trade is clearly
worth it. For Arabic it is not: Whisper large-v3 scores a 36.9% average WER on
the Open Universal Arabic ASR leaderboard, so ``ASRConfig.arabic_backends``
routes Arabic elsewhere first and only falls back here.

Uses the OpenAI-compatible ``/audio/transcriptions`` endpoint over plain HTTP so
the package does not need the ``groq`` or ``openai`` SDK as a dependency.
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

#: Free tier caps direct uploads at 25 MB; dev tier at 100 MB. Chunking should
#: keep us well under either, but check before paying for an upload that fails.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class GroqWhisperBackend(ASRBackend):
    @property
    def available(self) -> bool:
        return bool(self.config.groq_api_key)

    @property
    def unavailable_reason(self) -> str:
        return "GROQ_API_KEY is not set"

    def transcribe(self, path: Path, language: str | None, duration_s: float) -> ASRResult:
        size = path.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            raise TranscriptionFailed(
                f"{path.name} is {size / 1e6:.1f} MB, over Groq's {MAX_UPLOAD_BYTES / 1e6:.0f} MB "
                "upload limit. Lower AUDIO_CHUNK_SECONDS."
            )

        url = f"{self.config.groq_base_url}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self.config.groq_api_key}"}
        data = {
            "model": self.model,
            # verbose_json is the only format that carries segment timings.
            "response_format": "verbose_json",
            "timestamp_granularities[]": "segment",
            "temperature": "0",
        }
        if language:
            data["language"] = language

        payload = self._post_with_retries(url, headers, data, path)
        # An empty result is returned, not raised: a successful call that found
        # no speech is a fact about the audio, and the caller turns an all-empty
        # run into a no-speech verdict rather than retrying another provider.
        segments = _parse_segments(payload)

        return ASRResult(
            segments=segments,
            language=payload.get("language") or language,
            cost_usd=asr_cost_usd(self.backend_id, duration_s),
        )

    def _post_with_retries(self, url: str, headers: dict, data: dict, path: Path) -> dict:
        last_error: str = "unknown error"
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
                        f"Groq rejected the API key. Check GROQ_API_KEY in .env. ({last_error})"
                    )
                if response.status_code not in _RETRYABLE_STATUS:
                    break
                # Honour Retry-After on 429 rather than guessing.
                wait = float(response.headers.get("retry-after", 2**attempt))
                logger.warning(
                    "Groq transcription of %s failed (%s); retrying in %.0fs",
                    path.name,
                    last_error,
                    wait,
                )
                time.sleep(min(wait, 30.0))
                continue

            if attempt < self.config.max_retries:
                time.sleep(2**attempt)

        raise TranscriptionFailed(f"Groq transcription of {path.name} failed: {last_error}")


def _parse_segments(payload: dict) -> list[Segment]:
    """Read ``verbose_json`` segments; fall back to the untimed ``text`` field."""
    raw_segments = payload.get("segments") or []
    segments: list[Segment] = []
    for item in raw_segments:
        text = (item.get("text") or "").strip()
        if not text:
            continue
        start = float(item.get("start", 0.0))
        end = float(item.get("end", start))
        segments.append(Segment(start=start, duration=max(end - start, 0.0), text=text))

    if segments:
        return segments

    text = (payload.get("text") or "").strip()
    return [Segment(start=0.0, duration=0.0, text=text)] if text else []
