# From Proof of Concept to 500 Videos a Day

Architecture document for the YouTube Video Summary Pipeline. The PoC's
behaviour and rationale are in [../README.md](../README.md); this covers what
changes to run it in production, and why.

Prices come from [`pricing.py`](../youtube_summarizer/pricing.py), which carries
its sources inline and is the same rate card the runtime uses to report cost per
run — so this document and the code cannot drift apart.

---

## 0. What the load actually demands

500 videos/day is **≈21 per hour, ≈0.006 requests per second**. One worker
handles that comfortably. Throughput is not the problem, and optimising for it
would be solving the wrong one.

What the load does demand is tolerance for latency variance and for failures
that are not the video's fault. A tier-2 run returns in ~3 seconds; tier 3 on a
90-minute video takes minutes. Requests fail for reasons unrelated to the
request — YouTube bot-gating a datacenter IP, a provider quota, a caption track
that does not exist yet but will in six hours.

So: **a queue, a few workers, aggressive caching, and a durable "try again
later" state.** Almost nothing below is about scale.

---

## 1. Reverse-engineering YouSumm

Full black-box notes with per-claim evidence tags are in
[YouSumm_Observed_Behaviour.md](YouSumm_Observed_Behaviour.md). Three findings
drive our design:

**Captions-only, no speech-recognition fallback.** The App Store listing
advertises automatic speech-to-text **[Documented]**, but three videos without a
caption track — silent, birdsong, and Arabic speech — all returned "YouTube
doesn't provide subtitles for this video" **[Tested]**. A 1h27 video *with*
captions returned transcript and summary in ~15 seconds **[Tested]**, far too
fast for any audio pipeline **[Assumed]**. Marketing and behaviour do not match.

**A deferred-retry queue.** For captions not yet ready, the app promises
notification up to 24 hours later and holds the item in a waiting state
**[Tested]**, implying a background re-check job **[Assumed]**.

**No non-speech filtering.** A music-only video produced a transcript of
`[Music]`, `[Applause]` and stray letters, and was summarised from it anyway
**[Tested]**.

Also: an English video requested in Arabic returned "not available"
**[Tested]**, suggesting output language is bounded by the available caption
tracks rather than handled by translation **[Assumed]**.

**Where we differ:** we add real speech recognition, refuse to summarise
speechless audio, and decouple output language from transcript language. We lack
YouSumm's deferred-retry queue — the one place its design is ahead of ours, and
§8 adopts it.

---

## 2. The fallback chain

Cheapest and fastest first. Tiers 1, 1b and 2 read the *same* caption track and
differ only in how they reach it, so moving between them costs nothing in
quality. Order lives in
[`sources/__init__.py`](../youtube_summarizer/sources/__init__.py).

| # | Tier | Latency | Cost / video | Fails when |
|---|------|---------|--------------|------------|
| 1 | YouTube captions (`youtube-transcript-api`) | ~1–3 s | $0 | No captions, or our IP is bot-gated |
| 1b | Same captions via `yt-dlp` — supports cookies, proxies, client selection | ~1–3 s | $0 | Same causes, but fails independently |
| 2 | Third-party transcript API (Supadata) | ~2–30 s | ~$0.006 | No caption track exists at all |
| 3 | Speech recognition | minutes | $0.04–0.20/audio-hr | Audio cannot be downloaded |

**Tier 2 is not redundant with tier 1.** Tier 1 fails for an infrastructure
reason, not a video reason: YouTube answers datacenter IPs with "Sign in to
confirm you're not a bot" instead of the caption track. Independent testing in
October 2026 found `youtube-transcript-api` blocked 9 of 9 from a cloud server
and successful 9 of 9 through a residential exit. A provider runs that
residential infrastructure for us for under a cent. The trap: tier 1 works
perfectly on a laptop, so a locally-tested pipeline looks finished and then
fails on every production request. Our own runs reproduce this — every sample in
`output/ours/` shows `youtube_captions: blocked_by_youtube` before tier 2
succeeds.

**The error taxonomy is the control flow.** Sources raise either
`SourceUnavailable` (recoverable — the chain advances) or `FatalVideoError`
(private, removed, age-restricted, region-blocked, live, `no_speech` — the chain
stops) ([`errors.py`](../youtube_summarizer/errors.py)). Collapsing the two is
how summarisers fabricate output: spending four minutes transcribing a deleted
video to rediscover what tier 1 established in one second. Bot-gating is
classified **recoverable on purpose** — it is a fact about our IP, not the
video. In production this same taxonomy sets retry policy: recoverable errors
retry with backoff on different egress, fatal errors never retry and
short-circuit before spending money.

---

## 3. Speech recognition, Arabic, and getting the audio

Arabic and English route to different backends, because the accuracy gap is far
larger than the price gap.

| Backend | $/audio-hr | Arabic | Role |
|---|---|---|---|
| `groq:whisper-large-v3-turbo` | **$0.04** | weak | English default (12% WER) |
| `elevenlabs:scribe_v3` | $0.20 | **strong** | Arabic default |
| `openai:whisper-1` | $0.36 | weak | Reference only — 9× Groq, same model |
| `local:faster-whisper` | $0 | weak | Free-tier fallback, offline dev |

Whisper large-v3 averages **36.9% WER** across the Open Universal Arabic ASR
leaderboard and 44.4% on Gulf call-centre audio; ElevenLabs Scribe reports
**13.1% WER** on Egyptian Arabic. Scribe costs 5× Groq turbo — a sound trade on
Arabic, a poor one on English, hence `ASR_BACKENDS` and `ASR_BACKENDS_ARABIC` as
separate preference lists. Dialect is the real variable: MSA is tractable for
every model above, Gulf and Maghrebi are not. In production, sample ~20 Arabic
runs a week for human review and treat WER as a release gate — otherwise a model
swap or a provider's silent version bump degrades output with no signal.

**Audio acquisition is the weak link.** Tier 3 depends on `yt-dlp`, and YouTube
works against this from server IPs. As of 20 December 2026 a yt-dlp maintainer
stated the bot gate fires *before* proof-of-origin tokens are involved and that
PO-token plugins should be presumed broken for it. What gets through is
browser cookies or residential egress — and signed-in cookies risk the account,
a poor foundation for a paid product. This is why tier 3 is last rather than
second: paying ~$0.006 to reach a caption track beats maintaining a workaround
against an adversary who ships faster than we do.

Compliant ordering, as implemented: (1) prefer caption tracks the platform
already serves, via a provider carrying its own agreements; (2) where audio is
genuinely required, use a residential proxy pool with per-video rate limits and
**no account cookies**, accepting a lower tier-3 success rate as the price of
not impersonating a logged-in user; (3) treat any method requiring real-account
authentication as out of bounds.

---

## 4. Provider evaluation

| Provider | Price | Free tier | Hard limits | Verdict |
|---|---|---|---|---|
| **Supadata** (transcripts) | 1 credit native; 2/audio-min generated. Mega $47/mo ≈ $0.0016/credit | 100 credits/mo | Videos >~20 min return an async job to poll; cost is plan-stepped, not linear | **Buy** — primary path; reaches captions from server IPs, the one thing we cannot do ourselves |
| **TranscriptYT** (transcripts) | 1 credit per caption transcript. Micro $3/mo = $0.003; Growth $29/mo for 20,000 | 100 transcripts once | Free plan is captions only, apart from one 10-minute AI preview | **Buy as backup** — same job as Supadata, cheaper on the entry plan; tried after Supadata |
| **Groq** (ASR) | $0.04/hr turbo, $0.111/hr large-v3 | Yes, rate-limited | 25 MB upload free tier / 100 MB dev; 10 s minimum billed | **Buy** — English tier 3 |
| **ElevenLabs Scribe** | $0.20/hr batch | Limited | Silence is billed; word-level timings need re-segmentation | **Buy** — Arabic tier 3 |
| **OpenAI `whisper-1`** | $0.36/hr | No | — | **Reject** — 9× Groq for the same model |
| **`faster-whisper`** (local) | $0, compute only | n/a | ~real-time on CPU; weak Arabic | Keep as free fallback |
| **OpenRouter** (summaries) | ~$0.0017 / 90-min video | — | Varies by upstream model | **Buy** — small line item; swaps models without a code change |

Supadata is replaceable: the tier-2 interface accepts any provider returning
timestamped captions, so switching is a new module plus a registry entry. We
would re-evaluate at Mega saturation (~30,000 credits/month, roughly double
current volume). Running our own residential proxy pool *instead* of tier 2 was
rejected — it brings a provider's compliance problem in-house to save ~$47/month.

---

## 5. Architecture

The README diagrams the *decision* flow (which tier runs when). This is the
deployment topology.

```
   iOS app / HTTP client
            |
            v
   +--------------------+       cache hit (video_id)
   |   API (stateless)  |-----------------------------> 200, ~0.2 s, $0
   +---------+----------+
             | enqueue
             v
   +--------------------+        +---------------------------+
   |   Job queue        |<-------|  Deferred-retry queue     |
   |   (fast tiers      |        |  "captions not ready yet"  |
   |    prioritised)    |        |  re-check, backoff <= 24 h |
   +---------+----------+        +------------+--------------+
             |                                ^
   +---------v----------+   recoverable error, retryable later
   |   Worker pool      |----------------------+
   |   (2-4 processes)  |
   |  +--------------+  |     +------------------------------+
   |  | tier 1 / 1b  |--|---->| YouTube (direct / proxy)      |
   |  | tier 2       |--|---->| Supadata (residential)        |
   |  | tier 3       |--|---->| yt-dlp -> object store -> ASR |
   |  +------+-------+  |     +------------------------------+
   |         v          |
   |  +--------------+  |     fatal error -> terminal status,
   |  | speech check |  |     no summary, no spend
   |  +------+-------+  |
   |         v          |     +------------------------------+
   |  | summary +    |--|---->| OpenRouter                    |
   |  | translation  |  |     +------------------------------+
   |  +------+-------+  |
   |         v          |
   |  | citation     |  |  unverifiable timestamps removed
   |  | grounding    |  |  and counted
   |  +------+-------+  |
   +---------|----------+
             v
   +----------------------+   +--------------------+  +------------------+
   |  Result store (PG)   |   |  Object store      |  | Dead-letter queue|
   |  transcript: video_id|   |  audio, raw ASR;   |  | + alert          |
   |  summary:   video_id |   |  audio deleted     |  +------------------+
   |    + model + prompt  |   |  after the run     |
   |      fingerprint     |   +--------------------+
   +----------------------+

   Every worker emits per attempt: tier, outcome, latency, cost, error_code
   -> dashboards: tier mix, tier-1 block rate, cost/video, p50/p95 latency
      by tier, citation verification rate, DLQ depth
```

**Queue, not synchronous request:** tier-3 runs take minutes, and the client is
an iOS app that may background mid-request. The **deferred-retry queue** is
YouSumm's behaviour and the right answer for "captions not ready yet" — better
than the PoC's fall-through to expensive speech recognition for a video that
will have free captions in hours. **Audio is deleted after the run**: largest
object we touch, no reuse value once a transcript exists, clearest copyright
exposure.

**Two cache keys.** Transcripts key on `video_id`. Summaries key on `video_id +
model + prompt fingerprint`, because without the prompt in the key, editing the
prompt silently keeps serving summaries from the old instructions. Successes
live 30 days, fatal verdicts 1 day — they reverse (a private video can be made
public; a live stream ends).

**What must never be cached: a fact about the video may be cached; a fact about
our infrastructure may not.** `no_speech` is durable — audio will not grow
speech later. `blocked_by_youtube` and `network_unavailable` describe this host
right now, and caching them turns a transient outage into a permanent wrong
answer. Already enforced in [`cache.py`](../youtube_summarizer/cache.py); the
most important invariant to preserve across multiple workers.

---

## 6. Monthly operating cost at 500 videos/day

15,000 videos/month. Assumptions, stated so they can be challenged: **85% have a
usable caption track**, average length 20 minutes, tier-3 traffic split evenly
Arabic/English.

| Line | Basis | $/mo |
|---|---|---|
| Supadata (tier 2) | 12,750 native transcripts = 12,750 credits; Mega covers 30,000 | **47** |
| ASR — English (Groq turbo) | 375 audio-hr × $0.04 | **15** |
| ASR — Arabic (Scribe) | 375 audio-hr × $0.20 | **75** |
| Summaries + translation | 15,000 × ~$0.0017 | **26** |
| Residential proxy pool | tier 1b + tier-3 audio | **30–50** |
| Compute (API + 2–4 workers) | Small instances | **60–120** |
| Postgres + queue (managed) | Small tiers | **40–80** |
| Object storage + egress | Audio is transient | **10–20** |
| **Total** | | **≈ 300–430** |

**≈ $0.02–0.03 per video.** Three readings: **ASR dominates third-party spend**
($90 of $163, on 15% of traffic — a tier-3 run costs ~20× a tier-2 run, so every
point of caption hit rate is worth real money); **Arabic costs 5× English per
audio-hour** and is the most price-sensitive assumption here (at 80% Arabic,
ASR → ~$126); and **infrastructure rivals API spend at this volume** — the fixed
floor matters more than the marginal rate, which is §0 again in money.

Sensitivity: a 70% hit rate roughly doubles ASR to ~$180/month; 95% cuts it to
~$30. Nothing else on the table moves much.

---

## 7. Key risks

**YouTube blocking and terms of service.** *Certain; high impact.* Bot-gating
already affects every tier-1 request from this host, and automated access sits
uncomfortably with the ToS regardless of route. The official Data API does not
serve third-party captions, so **there is no fully sanctioned path to the
product as specified** — a business risk that cannot be engineered away and
should be named to stakeholders before launch, not after. Layered mitigation:
prefer providers carrying their own agreements, never authenticate as a real
account, delete audio immediately, rate-limit per video, keep tier 2 swappable.

**Arabic transcription quality.** *High; medium.* A 37% WER transcript yields a
confidently wrong summary. Mitigations: route Arabic to Scribe, prefer caption
tracks over ASR even when ASR is cheaper, surface text source and
`is_generated` provenance to the user, run the weekly sampled WER review.
Dialect-heavy content should be labelled lower-confidence, not silently
summarised.

**AI hallucination.** *Medium; high — largely mitigated in code.* Speechless
transcripts never reach the summary stage; the prompt requires a timestamp per
claim and permits "not covered";
[`grounding.py`](../youtube_summarizer/summarize/grounding.py) verifies every
citation against the transcript, snapping within 5 s and deleting it beyond
that — a key point that loses its timestamp is dropped. Measured on a
1,724-segment Arabic transcript, 2 of 17 answer citations had drifted 1–2 s and
were corrected. In production the verification rate becomes a monitored metric
with an alert, since a drop in it is an early signal of prompt or model
regression. Residual risk: an accurate-looking but wrong transcript yields a
faithfully-cited wrong summary.

**App Store requirements.** *Medium; high — it gates shipping.* Three exposures:
(a) an app whose core function extracts content from another platform invites
rejection under third-party-content and IP rules, and review outcomes are not
predictable; (b) any paid tier must use In-App Purchase, taxed 30% (15%
small-business) — model it in pricing, don't discover it at submission; (c)
summaries of user-supplied videos are user-generated content in Apple's sense,
pulling in moderation and reporting obligations. Mitigation: validate on web
first, keep the pipeline client-agnostic, treat review as a milestone with real
schedule risk.

---

## 8. Next steps and timeline

One engineer, ordered by what unblocks the most.

| # | Work | Why | Est. |
|---|---|---|---|
| 1 | Prove tier 3 end to end — residential egress, one real transcript | The one unproven claim; §3 and §6 depend on it | 2–3 d |
| 2 | Complete the test matrix across all 7 samples, with summary cost and citation rate | Only 2 of 7 fully processed; no successful no-captions run exists | 1 d |
| 3 | Queue, worker pool, result store, deferred-retry state | Turns the PoC into a service | 1 wk |
| 4 | Parallel chunk transcription in tier 3 | Long-video latency is currently serial, so worst-case | 2 d |
| 5 | Monitoring and alerting on the §5 metric set | Tier-1 block rate and citation rate are the leading indicators of silent failure | 3 d |
| 6 | Audio-level VAD to replace heuristic non-speech filtering | Current filter keys on bracketed tags; an ASR backend hallucinating over music would pass it | 3 d |
| 7 | Arabic WER review loop | Makes the §3 quality claim measurable | 2 d + ongoing |
| 8 | Per-video rate limits, per-job cost ceilings, DLQ runbook | Stops one pathological video spending unbounded money | 3 d |

**≈4–5 weeks to a production service.** Items 1–3 are the minimum credible
launch; item 5 is the one most often deferred and most regretted.

**Gaps carried forward from the PoC**, stated rather than discovered later: tier
3 has never produced a transcript end to end on this host; the test matrix has
no successful no-captions run; there is no deferred-retry status, so "captions
not ready yet" falls through to expensive speech recognition; non-speech
filtering is heuristic; tier-3 chunks are transcribed serially.
