# YouTube Video Summary Pipeline — Submission

Technical assignment for X14 Media. Where each deliverable lives, and what it
says.

**Repository:** https://github.com/mariame42/Youtube_Transcripting

**Actual time spent: 7–8 hours**, against the 10–15 the brief allows.

---

## The five deliverables

| # | Deliverable | Where |
|---|---|---|
| 1 | Source code + README with setup and execution instructions | Repository — `README.md` (what it does and why) and `DEVELOPER.md` (setup, commands, configuration) |
| 2 | Architecture document | `Architecture.pdf` here; `docs/ARCHITECTURE.md` in the repository |
| 3 | Test results — processing time, cost, limitations | `Test-Results.pdf` here; `output/comparison.md` in the repository |
| 4 | Recommended paid API providers, pricing and justification | `Paid-API-Providers.pdf` here; `docs/PAID_API_PROVIDERS.md` in the repository |
| 5 | Actual time spent | This page, and the top of `README.md` |

The repository is the source of truth. The PDFs here are exports of files in
it, provided so the documents can be read without cloning.

---

## What was built

A pipeline that takes a YouTube URL and an output language (English or Arabic)
and returns a timestamped transcript, a translation, and a summary with key
points and Q&A.

**Four fallback tiers, switching automatically** — YouTube captions, the same
captions via yt-dlp, a third-party transcript API, then speech recognition over
downloaded audio. The brief asks for at least two. All four have been observed
firing on real videos.

**No fabricated summaries.** A transcript with no real speech never reaches the
summary stage. Every claim in a summary carries a timestamp that is verified
against the transcript in code; unverifiable citations are removed and counted.
All three samples that produced transcripts verified 100% of their citations.

**Videos over 60 minutes** are the normal case, not an edge case: a 106-minute
Arabic video returns 1,724 timestamped segments.

**Caching by video id**, with one rule enforced in code — a fact about the
*video* may be cached, a fact about our *infrastructure* may not. "This video
has no speech" is durable; "YouTube blocked us" is not.

## Results summary

Seven videos, covering Arabic and English, with and without captions, and one
over an hour. Full detail in `Test-Results.pdf`.

| Sample | Result | Time | Cost |
|---|---|---|---|
| Arabic, 106 minutes | transcript + summary | 45.5s | $0.00316 |
| English, with captions | transcript + summary | 12.7s | $0.00124 |
| No captions | transcript + summary | 12.5s | $0.00104 |
| No sound | refused, no speech | 28.8s | $0 |
| Birdsong only | refused, no speech | 34.3s | $0 |
| Music only | refused, no speech | 5.8s | $0 |
| "Hi" only | refused, no speech | 2.5s | $0 |

The four refusals are the intended outcome. YouSumm summarised the music-only
and "Hi only" videos anyway; the brief forbids that, so this pipeline reports
`no_speech` and generates nothing.

## Stated limitations

Listed in full at the end of `README.md`. The ones that matter most:

- **Tier 3 is proven on one video, not at scale.** It transcribed a video with
  no caption track end to end, but the hosted ASR backends are written against
  verified API specs rather than exercised, and no long video has been through
  tier 3's chunking path for real.
- **"Captions not ready yet" is unhandled.** The chain falls through to speech
  recognition instead of waiting. This was observed live: the no-captions
  sample had auto-generated captions published by YouTube about 40 minutes
  later, and the next run served it free from tier 1. We paid for speech
  recognition that waiting would have made unnecessary.
- **Non-speech filtering is heuristic**, keyed on bracketed tags and music
  glyphs rather than on the audio.
- **No concurrency.** Tier-3 chunks are transcribed serially.

## Cost at production volume

Roughly **$300–430/month** for 500 videos/day — about $0.02–0.03 per video,
with third-party APIs around $163 of it. Speech recognition dominates: $90 of
that $163, on 15% of traffic. Workings and assumptions are in
`Architecture.pdf` §6 and `Paid-API-Providers.pdf`.
