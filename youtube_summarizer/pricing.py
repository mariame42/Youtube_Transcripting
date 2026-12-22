"""Per-provider rate card, used to estimate the cost of a single run.

All figures were checked in December 2026 and are list prices for the
pay-as-you-go / self-serve tiers. They are deliberately kept in one place so
the architecture document and the runtime cost estimate cannot drift apart.

Sources
-------
* Groq speech-to-text: ``whisper-large-v3-turbo`` $0.04/audio-hour,
  ``whisper-large-v3`` $0.111/audio-hour, 10 s minimum billed per request,
  25 MB upload limit on the free tier / 100 MB on dev.
  https://console.groq.com/docs/speech-to-text
* ElevenLabs Scribe: $0.20/audio-hour batch, $0.22/hour realtime; silence is
  billed. https://elevenlabs.io/pricing
* OpenAI ``whisper-1``: $0.006/minute = $0.36/audio-hour.
* Supadata: credit-metered. 100 free credits/month; Basic $5/mo for 300
  credits; Pro $17/mo for 3,000 credits; Mega $47/mo for 30,000 credits.
  A native (existing-caption) transcript costs 1 credit; a generated
  (ASR) transcript costs 2 credits per minute of audio.
  https://supadata.ai/pricing
* YouTube caption tracks and local ``faster-whisper`` have no per-call price;
  local inference is charged in wall-clock compute, not API spend.
"""

from __future__ import annotations

SECONDS_PER_HOUR = 3600.0

#: USD per hour of audio, by ASR backend identifier.
ASR_USD_PER_AUDIO_HOUR: dict[str, float] = {
    "groq:whisper-large-v3-turbo": 0.04,
    "groq:whisper-large-v3": 0.111,
    "elevenlabs:scribe_v3": 0.20,
    "elevenlabs:scribe_v2": 0.20,
    "openai:whisper-1": 0.36,
    "local:faster-whisper": 0.0,
}

#: Groq bills a 10 second minimum per transcription request.
GROQ_MINIMUM_BILLED_S = 10.0

#: Effective USD per Supadata credit on each plan. Default to Pro, the tier a
#: 500 videos/day service would realistically sit on or above.
SUPADATA_USD_PER_CREDIT: dict[str, float] = {
    "free": 0.0,
    "basic": 5.0 / 300,
    "pro": 17.0 / 3000,
    "mega": 47.0 / 30000,
}

SUPADATA_CREDITS_NATIVE = 1
SUPADATA_CREDITS_GENERATED_PER_MINUTE = 2


def asr_cost_usd(backend_id: str, audio_seconds: float) -> float:
    """Estimated spend for transcribing ``audio_seconds`` with ``backend_id``.

    Unknown backends cost 0.0 rather than raising: a missing rate should not
    break a run, it should just show up as an unpriced line in the report.
    """
    rate = ASR_USD_PER_AUDIO_HOUR.get(backend_id)
    if not rate:
        return 0.0
    billed = audio_seconds
    if backend_id.startswith("groq:"):
        billed = max(billed, GROQ_MINIMUM_BILLED_S)
    return rate * billed / SECONDS_PER_HOUR


def supadata_cost_usd(
    audio_seconds: float,
    *,
    generated: bool,
    plan: str = "pro",
) -> float:
    """Estimated spend for one Supadata transcript call.

    ``generated=True`` means Supadata had to run speech recognition itself
    (``mode=generate``), which is metered per minute rather than per call.
    """
    per_credit = SUPADATA_USD_PER_CREDIT.get(plan, SUPADATA_USD_PER_CREDIT["pro"])
    if generated:
        minutes = max(audio_seconds, 0.0) / 60.0
        credits = SUPADATA_CREDITS_GENERATED_PER_MINUTE * minutes
    else:
        credits = float(SUPADATA_CREDITS_NATIVE)
    return credits * per_credit
