# Recommended Paid API Providers

Deliverable 4 of the brief: which third-party services this pipeline needs or
would benefit from, what they cost, and why.

All figures were checked in December 2026 and are list prices for the
self-serve tiers. They live in
[`pricing.py`](../youtube_summarizer/pricing.py), which the runtime uses to
report cost per run, so this page and the software cannot disagree. Fuller
reasoning is in [ARCHITECTURE.md](ARCHITECTURE.md), sections 3 and 4.

**Nothing here is required to run the proof of concept.** Tier 1 captions and
`local:faster-whisper` are free and need no key, and the test results in
`output/comparison.md` were produced with no paid transcript API at all. These
are the services a production deployment would buy.

---

## Recommended: buy

### Supadata — third-party transcript API

- **Price:** credit-metered. 100 free credits/month; Basic $5/mo (300 credits);
  Pro $17/mo (3,000); Mega $47/mo (30,000). A native transcript from an
  existing caption track costs 1 credit; one Supadata generates itself by
  speech recognition costs 2 credits per audio-minute.
- **Effective cost:** ~$0.006 per video on Pro, ~$0.0016 on Mega.
- **Limitations:** videos over ~20 minutes return an async job that must be
  polled to completion. Cost is plan-stepped rather than linear, so the
  marginal rate falls sharply with volume. No caption track means no result —
  it cannot invent one.
- **Why it is worth paying for:** this is the only line item that buys a
  capability we cannot build. YouTube answers datacenter IP ranges with "Sign
  in to confirm you're not a bot" instead of the caption track; independent
  testing in October 2026 found `youtube-transcript-api` blocked 9 times out of
  9 from a cloud server and successful 9 of 9 through a residential exit. A
  hosted provider runs that residential infrastructure for us for well under a
  cent per video. The alternative — operating our own proxy pool — costs more
  than $47/month and moves a compliance problem in-house.
- **Replaceable:** yes. The tier-2 interface accepts any provider that returns
  timestamped captions; switching is a new module plus a registry entry.

### TranscriptYT — second hosted transcript API

- **Price:** credit-metered. 100 free transcripts once, no card. Micro $3/mo
  (1,000); Starter $9/mo (4,000); Growth $29/mo (20,000); Scale $79/mo
  (60,000); Business $249/mo (300,000). One-time packs start at $5 for 1,000
  and last 6 months. A caption transcript costs 1 credit. AI transcription,
  used only when captions are missing, costs 1 credit per started minute.
  Failed requests are free.
- **Effective cost:** $0.003 per video on Micro, $0.00225 on Starter,
  $0.00083 on Business.
- **Limitations:** the free plan reads captions only, apart from one free
  10-minute AI transcription. `TRANSCRIPTYT_MODE=captions` (the default) never
  uses their speech recognition, so a video with no captions falls through to
  tier 3.
- **Why it is here:** same job as Supadata, at about half the Pro-plan price
  of a caption transcript. The pipeline tries Supadata first, then TranscriptYT,
  so one provider being down or out of credits does not skip straight to
  speech recognition.
- **Key:** `TRANSCRIPTYT_API_KEY` in `.env`. https://transcript-yt.com/api

### Groq — speech recognition, English

- **Price:** `whisper-large-v3-turbo` $0.04/audio-hour;
  `whisper-large-v3` $0.111/audio-hour.
- **Free tier:** yes, rate-limited.
- **Limitations:** 25 MB upload on the free tier, 100 MB on dev — which is why
  long audio is chunked. Bills a 10-second minimum per request, so many tiny
  chunks cost more than the audio length implies. Weak on Arabic.
- **Why:** the cheapest credible hosted ASR. Nine times cheaper than OpenAI for
  the same underlying model.

### ElevenLabs Scribe — speech recognition, Arabic

- **Price:** $0.20/audio-hour batch, $0.22/hour realtime.
- **Limitations:** silence is billed. Returns word-level timings rather than
  segments, so the backend regroups words into caption-like segments.
- **Why:** accuracy, not price. Whisper large-v3 averages **36.9% WER** across
  the Open Universal Arabic ASR leaderboard and 44.4% on Gulf call-centre
  audio; Scribe reports **13.1% WER** on Egyptian Arabic. At 5× Groq's turbo
  model this is a sound trade on Arabic and a poor one on English, which is why
  the two languages route to different backends.

### OpenRouter — summary, key points, Q&A and translation

- **Price:** varies by upstream model; ~$0.0017 for a 90-minute Arabic video.
  Measured in `output/comparison.md`: $0.00316, $0.00124 and $0.00104 for the
  three samples that produced transcripts.
- **Limitations:** rate limits and availability follow the upstream model.
- **Why:** one call produces the summary, key points, Q&A *and* the
  translation, and the provider can be changed without touching the pipeline.
  Observed falling back from `qwen/qwen4-35b-a3b` to `deepseek-v4.1-flash`
  mid-run when the first model returned malformed JSON.

---

## Evaluated and rejected

| Provider | Price | Why not |
|---|---|---|
| OpenAI `whisper-1` | $0.36/audio-hour | Nine times Groq's price for the same model. Priced here only as a reference point. |
| Self-hosted residential proxy pool | $30–50/mo + operational cost | Replaces a $47/month provider with a compliance and maintenance burden. Still needed in reduced form for tier-3 audio, but not as a substitute for tier 2. |
| YouTube Data API (official) | Free within quota | **Does not serve captions for third-party videos.** There is no sanctioned API path to the product as specified; this is stated plainly in ARCHITECTURE.md §7. |

---

## What it costs at the target volume

500 videos/day = 15,000/month, assuming 85% have a usable caption track,
20-minute average length, and tier-3 traffic split evenly Arabic/English:

| Line | Basis | $/month |
|---|---|---|
| Supadata | 12,750 native transcripts; Mega plan covers 30,000 credits | 47 |
| TranscriptYT, if used instead of Supadata | 12,750 caption transcripts; Growth covers 20,000 | 29 |
| Groq (English ASR) | 375 audio-hours × $0.04 | 15 |
| ElevenLabs Scribe (Arabic ASR) | 375 audio-hours × $0.20 | 75 |
| OpenRouter (summaries) | 15,000 × ~$0.0017 | 26 |
| **Third-party APIs** | | **≈ 163** |

Infrastructure adds roughly $140–270 on top; the full build is in
ARCHITECTURE.md §6. Two things drive this number: **ASR dominates**, at $90 of
$163 on 15% of traffic, so every percentage point of caption hit rate is worth
real money; and **Arabic costs 5× English per audio-hour**, making the Arabic
share of tier-3 traffic the most price-sensitive assumption in the model.
