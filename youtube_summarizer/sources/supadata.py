"""Tier 2: a hosted third-party transcript API (Supadata).

This tier exists because tier 1 fails for an infrastructure reason, not a video
reason: YouTube blocks datacenter IPs. A hosted provider runs its own residential
fetching infrastructure, so it reaches caption tracks that our own servers
cannot, for about $0.006 per transcript on the Pro plan -- far cheaper than
speech recognition and far faster.

API shape (verified December 2026, https://docs.supadata.ai/youtube/get-transcript):

* ``GET /v1/transcript?url=...&mode=native`` with an ``x-api-key`` header.
* ``200`` returns ``{"content": [{"text", "offset", "duration", "lang"}],
  "lang", "availableLangs"}``, where ``offset`` and ``duration`` are
  **milliseconds**.
* ``202`` returns ``{"jobId": ...}`` -- videos over roughly 20 minutes are
  processed asynchronously and must be polled at ``GET /v1/transcript/{jobId}``.
  Handling this is what makes the tier work for the 60+ minute videos the brief
  requires.
* An empty ``content`` array means no speech was detected, and is still billed.

The class is written against this one provider but kept behind
``TranscriptSourceBase``; swapping in youtube-transcript.io, TranscriptAPI or
Dumpling AI means writing a sibling module, not touching the chain.
"""

from __future__ import annotations

import logging
import time

import requests

from ..errors import (
    ConfigurationError,
    NoSpeechDetected,
    ProviderError,
    ProviderQuotaExceeded,
)
from ..models import Segment, TextSource, Transcript, VideoMetadata
from ..pricing import supadata_cost_usd
from .base import TranscriptSourceBase

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class SupadataSource(TranscriptSourceBase):
    name = "supadata"
    kind = TextSource.THIRD_PARTY_API
    #: The whole point of this tier: the provider reaches YouTube, we do not.
    reaches_youtube_directly = False

    @property
    def available(self) -> bool:
        return self.config.supadata.enabled and self.config.supadata.configured

    @property
    def unavailable_reason(self) -> str:
        if not self.config.supadata.enabled:
            return "Disabled via ENABLE_THIRD_PARTY_API"
        return "SUPADATA_API_KEY is not set"

    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        cfg = self.config.supadata
        if not cfg.api_key:
            raise ConfigurationError("SUPADATA_API_KEY is not set")

        session = requests.Session()
        session.headers.update({"x-api-key": cfg.api_key})

        params = {
            "url": metadata.url,
            "mode": cfg.mode,
            # text=false gives timestamped chunks, which is the whole point.
            "text": "false",
            "lang": target_language,
        }

        response = self._request(session, f"{cfg.base_url}/transcript", params)

        if response.status_code == 202:
            payload = self._poll_job(session, response.json().get("jobId"))
        else:
            payload = response.json()

        content = payload.get("content")
        if content is None:
            raise ProviderError("Supadata returned a payload with no transcript content")

        # Documented behaviour: an empty content array means no speech was
        # detected. Treat it as the fatal "speechless video" case rather than
        # burning the speech recognition tier on silence -- the provider already
        # looked at the audio.
        if isinstance(content, list) and not content:
            raise NoSpeechDetected(
                "No speech was detected in this video (the transcript provider "
                "returned an empty transcript)."
            )

        segments = self._to_segments(content)
        if not segments:
            raise NoSpeechDetected("No speech was detected in this video.")

        language = payload.get("lang") or target_language
        # Supadata's response carries no manual/auto distinction for existing
        # caption tracks, so only `generate` mode lets us state provenance --
        # there we know their own ASR produced it. `native` is genuinely
        # unknown, and reporting False would assert human-written captions we
        # never verified.
        generated: bool | None = True if cfg.mode == "generate" else None
        audio_seconds = metadata.duration_s or max(s.end for s in segments)

        logger.info(
            "Supadata returned %d segments in %s for %s",
            len(segments),
            language,
            metadata.video_id,
        )
        self.emit_segments(segments)
        return Transcript(
            video_id=metadata.video_id,
            segments=segments,
            language=language,
            source=self.kind,
            provider=f"supadata:{cfg.mode}",
            is_generated=generated,
            cost_usd=supadata_cost_usd(audio_seconds, generated=bool(generated), plan=cfg.plan),
            billed_audio_s=audio_seconds if generated else 0.0,
        )

    # ----------------------------------------------------------------- #

    def _request(self, session: requests.Session, url: str, params: dict):
        cfg = self.config.supadata
        try:
            response = session.get(url, params=params, timeout=cfg.request_timeout_s)
        except requests.RequestException as exc:
            raise ProviderError(f"Could not reach Supadata: {exc}") from exc

        if response.status_code in (200, 202):
            return response

        detail = _error_detail(response)
        if response.status_code in (401, 403):
            raise ConfigurationError(f"Supadata rejected the API key: {detail}")
        if response.status_code == 402 or response.status_code == 429:
            raise ProviderQuotaExceeded(f"Supadata quota or rate limit hit: {detail}")
        if response.status_code == 404:
            raise ProviderError(f"Supadata has no transcript for this video: {detail}")
        if response.status_code in _RETRYABLE_STATUS:
            raise ProviderError(f"Supadata is unavailable ({response.status_code}): {detail}")
        raise ProviderError(f"Supadata error {response.status_code}: {detail}")

    def _poll_job(self, session: requests.Session, job_id: str | None) -> dict:
        """Wait for an async job (videos over ~20 minutes) to finish."""
        cfg = self.config.supadata
        if not job_id:
            raise ProviderError("Supadata accepted the job but returned no jobId")

        logger.info("Supadata queued job %s; polling for the result", job_id)
        deadline = time.monotonic() + cfg.poll_timeout_s
        url = f"{cfg.base_url}/transcript/{job_id}"

        while time.monotonic() < deadline:
            time.sleep(cfg.poll_interval_s)
            try:
                response = session.get(url, timeout=cfg.request_timeout_s)
            except requests.RequestException as exc:
                raise ProviderError(f"Lost contact with Supadata job {job_id}: {exc}") from exc

            if response.status_code in _RETRYABLE_STATUS:
                continue
            if response.status_code != 200:
                raise ProviderError(
                    f"Supadata job {job_id} failed ({response.status_code}): "
                    f"{_error_detail(response)}"
                )

            payload = response.json()
            status = payload.get("status")
            if status == "completed":
                return payload
            if status == "failed":
                raise ProviderError(
                    f"Supadata job {job_id} failed: {payload.get('error') or 'no detail'}"
                )
            # queued / active: keep waiting

        raise ProviderError(
            f"Supadata job {job_id} did not finish within {cfg.poll_timeout_s:.0f}s"
        )

    @staticmethod
    def _to_segments(content) -> list[Segment]:
        """Convert Supadata chunks to segments. Their units are milliseconds."""
        if isinstance(content, str):
            # Defensive: only reachable if text=true were ever set. A single
            # untimed block is still better than nothing, but it has no offsets.
            text = content.strip()
            return [Segment(start=0.0, duration=0.0, text=text)] if text else []

        segments: list[Segment] = []
        for chunk in content:
            text = (chunk.get("text") or "").strip()
            if not text:
                continue
            segments.append(
                Segment(
                    start=float(chunk.get("offset", 0)) / 1000.0,
                    duration=float(chunk.get("duration", 0)) / 1000.0,
                    text=text,
                )
            )
        segments.sort(key=lambda s: s.start)
        return segments


def _error_detail(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, dict):
        return str(
            payload.get("message") or payload.get("error") or payload.get("detail") or payload
        )[:300]
    return str(payload)[:300]
