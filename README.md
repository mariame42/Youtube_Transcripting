# YouTube Video Summary Pipeline

Technical assignment for X14 Media. Paste a YouTube URL, get a timestamped
transcript, a translation, and a short summary with key points and Q&A, in
English or Arabic.

**Status: complete.** The fallback chain, long-video handling, error handling,
summary, translation and caching are built; the architecture document is at
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); and all seven test samples have
verified results in [output/comparison.md](output/comparison.md). Known
limitations are listed at the end of this file. **Actual time spent: 7-8
hours**, against the 10-15 the brief allows.

Setup, commands and configuration are in **[DEVELOPER.md](DEVELOPER.md)**.

## Setup

```bash
make install
make install-asr
```

`make install` creates the environment. `make install-asr` installs local Whisper, so speech-to-text works with no API key. The first speech-to-text run then downloads the model, about 0.5 GB.

Add your keys to `.env`. `OPENROUTER_API_KEY` is needed for the summary. `SUPADATA_API_KEY` is an optional backup (100 free credits a month).

### Getting past YouTube's bot check

YouTube often blocks yt-dlp with "Sign in to confirm you're not a bot". The yt-dlp captions and speech-to-text tiers then need two things:

1. **Node.js or Deno installed.** yt-dlp uses it to solve YouTube's JavaScript challenge, and downloads the solver script from its GitHub on the first run. Without it, the error is "Requested format is not available".
2. **Firefox signed in to YouTube**, and this line in `.env`:

   ```
   YOUTUBE_COOKIES_FROM_BROWSER=firefox
   ```

   Use a spare Google account: YouTube can ban accounts used this way. On Linux, Chrome does not work here, because yt-dlp cannot decrypt its login cookies.

The first tier (youtube-transcript-api) cannot use cookies. Only a residential proxy fixes it, so when it is blocked, Auto falls back to yt-dlp, which gets the same captions.

Open the website with `make ui`, then go to http://127.0.0.1:8765. The website files live in `web/`.

---

## How a request flows

```
         URL + language (en|ar)
                   |
         +---------v---------+
         |   cache by video  |--- hit ---> return in ~0.2s, $0
         +---------+---------+
                   | miss
    ===============v=================  FALLBACK CHAIN
     1   YouTube captions             ~2s     $0
         |  (youtube-transcript-api)
         v  blocked or absent
     1b  YouTube captions via yt-dlp  ~2s     $0
         |  (cookies + proxy capable)
         v  blocked or absent
     2   Third-party API (Supadata)   ~3s     $0.006
         |  reaches YouTube for us
         v  blocked, out of credits, or no captions
     2b  TranscriptYT                 ~3s     $0.003
         |  second hosted caption API
         v  no captions exist
     3   Speech recognition           minutes $0.04-0.20/hr
            download -> 16kHz mono -> chunk -> ASR -> stitch
    ================v================
                    |  transcript + timestamps
         +----------v----------+
         |  speech check       |--- no real speech ---> no_speech, STOP
         +----------+----------+      (no summary generated)
                    |
         +----------v----------+
         |  summary stage      |  one model call:
         |  (OpenRouter)       |  summary + key points + Q&A + translation
         +----------+----------+
                    |
         +----------v----------+
         |  citation check     |  every timestamp verified against the
         +----------+----------+  transcript; unverifiable ones removed
                    |
                    v
      transcript + summary + source + time + cost
```

Two rules shape the whole thing:

1. **A recoverable failure advances; a fatal one stops.** "No captions here" is
   recoverable. "This video is private" is fatal, and trying speech recognition
   on it would waste minutes to learn what tier 1 already knew.
2. **Nothing is asserted without a source.** A transcript with no real speech
   never reaches the summary stage, and every claim in a summary carries a
   timestamp that is checked against the transcript in code.

## What a run looks like

```bash
make summarize URL=https://youtu.be/VIDEO_ID OUT_LANG=ar
```

```
Source      third_party_transcript_api via supadata:native
Language    ar (provenance not reported by this provider)
Segments    1724 covering 87.6 min
Time        4.22 s
Cost        $0.00567

Fallback chain
  [fail] youtube_captions       1.07s  YouTube is blocking caption requests from this IP
  [skip] ytdlp_captions         0.00s  Skipped: this tier would be refused the same way
  [OK  ] supadata               3.14s  1724 segments in ar

Summary
  model       openrouter:qwen/qwen4-35b-a3b
  cost        $0.00169  (34,709 in / 4,616 out, 83.0s)
  citations   100% verified against the transcript
```

That output is from a real run, with tier 1 genuinely blocked. It is the
mandatory "fallback mechanisms that switch automatically" requirement shown
working rather than asserted.

Tier 1 was not blocked later the same day, so the runs recorded in
[output/comparison.md](output/comparison.md) mostly resolve at tier 1 for free.
Which tier answers depends on the host and the hour, not on the video -- that
is the whole argument for having four of them.

## The fallback chain

Ordered cheapest and fastest first. Tiers 1 and 2 read the *same* caption
track; they differ only in how they reach it, so moving between them costs
nothing in quality.

| # | Tier | Latency | Cost / video | Why it exists | Fails when |
|---|------|---------|--------------|---------------|------------|
| 1 | YouTube captions | ~2 s | $0 | Free and instant when it works | No captions, or our IP is bot-gated |
| 1b | Same captions via yt-dlp | ~2 s | $0 | Supports cookies, proxies and client selection, which tier 1's library does not | Same, but fails independently |
| 2 | Third-party transcript API (Supadata) | ~3 s | ~$0.006 | Reaches captions from a server IP, which tiers 1 and 1b cannot | No caption track exists at all |
| 2b | TranscriptYT | ~3 s | ~$0.003 | Same job as Supadata, tried if Supadata fails | No caption track exists at all |
| 3 | Speech recognition | minutes | $0.04-0.20 / audio-hour | The only tier that works with no captions anywhere | Audio cannot be downloaded |

**Why tier 2 is not redundant.** Tier 1 fails for an infrastructure reason, not
a video reason: YouTube answers requests from datacenter IP ranges with "Sign in
to confirm you're not a bot" instead of the caption track. Independent testing
in October 2026 found `youtube-transcript-api` blocked 9 times out of 9 from a
cloud server and successful 9 times out of 9 through a residential exit. A
hosted provider runs that residential infrastructure for us, for well under a
cent. The trap is that tier 1 works perfectly on a laptop, so a pipeline tested
only locally looks finished and then fails on every request in production.

### How the chain decides to continue or stop

Every source raises one of two kinds of error, and that choice is the whole
control flow:

- **Recoverable** (`SourceUnavailable`) -- this tier could not deliver, but
  another might. The chain advances.
- **Fatal** (`FatalVideoError`) -- private, removed, age-restricted,
  region-blocked, live, or genuinely speechless. The chain stops immediately.

Collapsing those two is how summarisers end up fabricating summaries for videos
they never transcribed. Concretely: spending four minutes downloading and
transcribing a deleted video to rediscover what tier 1 already established in
one second.

A bot-gated request is deliberately classified as *recoverable* -- it says
something about our IP address, not about the video.

### Speechless videos produce no summary

Black-box testing of YouSumm found a music-only video transcribed as repeated
`[Music]` tags plus noise characters, and summarised anyway
([docs/YouSumm_Observed_Behaviour.md](docs/YouSumm_Observed_Behaviour.md),
section 5). The brief forbids that, so before any transcript is returned it is
stripped of bracketed sound tags and music glyphs (English and Arabic) and
checked against a speech threshold. Below it, the run fails with `no_speech`
and no summary is generated.

### Long videos

Videos over an hour are the normal case, not an edge case.

- Tiers 1 and 2 handle them natively. A 106 minute Arabic video returns 2,017
  timestamped segments in about 2 seconds. Tier 2's async job API (videos over
  ~20 minutes return a job id rather than a transcript) is polled to completion.
- Tier 3 splits the audio into overlapping chunks so it fits inside provider
  upload limits (Groq caps direct uploads at 25 MB on the free tier) and so one
  failed chunk costs one chunk, not the whole run.

Chunk *k* holds `[k × stride, k × stride + chunk]` where
`stride = chunk - overlap`, so neighbours share exactly `overlap` seconds of
audio and a word cut by a hard boundary is complete in at least one chunk. Each
shared region is then split down the middle, so the kept windows tile the
timeline exactly once: no gap at a seam, nothing transcribed twice. This is
checked by reconstructing a simulated hour of audio segment-by-segment in
`tests/test_chunking.py`.

If some chunks fail, the run continues with gaps rather than discarding 89 good
minutes -- unless more than 30% of chunks are missing, at which point the
transcript has too many holes to summarise honestly and the run fails.

## Speech recognition backends

Arabic and English are routed to different models on purpose.

| Backend | Price / audio-hour | Arabic | Notes |
|---|---|---|---|
| `groq:whisper-large-v3-turbo` | **$0.04** | weak | Cheapest credible option; 12% WER, English default |
| `groq:whisper-large-v3` | $0.111 | weak | 10.3% WER |
| `elevenlabs:scribe_v3` | $0.20 | **strong** | Arabic default |
| `openai:whisper-1` | $0.36 | weak | Priced for reference; 9x Groq for the same model |
| `local:faster-whisper` | $0 | weak | No key needed; ~real-time on CPU |

Whisper large-v3 averages **36.9% WER** across the Open Universal Arabic ASR
leaderboard and 44.4% on Gulf call-centre audio. ElevenLabs Scribe v2 reports
**13.1% WER** on Egyptian Arabic. Scribe costs 5x Groq's turbo model, which is
a sound trade on Arabic and a poor one on English -- hence `ASR_BACKENDS` and
`ASR_BACKENDS_ARABIC` being separate preference lists. Within tier 3, backends
are tried in order until one is both configured and working.

Note that Scribe returns *word-level* timings rather than segments, so the
backend groups words into caption-like segments on sentence endings, pauses
over 0.8 s, and length limits.

### Silence is a verdict, a provider error is not

Two outcomes that look identical from the outside are kept apart deliberately:

- a backend **errored** on every chunk -> recoverable, the next backend tries;
- a backend **ran fine and heard nothing** on every chunk -> `no_speech`, fatal,
  no summary. Trying a second model would cost time and money to reach the same
  answer, because silence is a property of the audio.

Backends therefore return an empty result rather than raising when they find no
speech. Partial silence is not treated as a gap -- a talk with a three-minute
silent intro is still a talk.

Voice activity detection is treated as an optimisation rather than an authority,
for a reason found while testing: Silero VAD rejects singing over dense
instrumentation, and on a music video it discarded **100% of every chunk**,
which is indistinguishable from a speechless video. The local backend now
retries once on the raw audio when VAD leaves nothing, and only then concludes
there is no speech.

## Arabic that looks "letter by letter"

If an Arabic transcript prints as disconnected letters, the data is almost
certainly fine and the viewer is the problem. Arabic is cursive: each letter has
up to four contextual forms, and picking between them requires a *shaping*
engine plus the Unicode bidirectional algorithm. Browsers, VS Code and GUI
editors do both. Most terminal emulators do neither, so correct Arabic prints as
isolated letters in left-to-right order.

Check before changing anything:

```bash
make verify-arabic URL=VIDEO_ID
```

That reports presentation-form characters, stray bidi marks and single-character
token runs — the three signatures of actually-corrupt text. On a 106 minute
Arabic video the current pipeline scores zero on all three.

To read it in a terminal that cannot shape:

```bash
uv sync --extra arabic-display
uv run youtube-summarizer VIDEO_ID --lang ar --shape-arabic
```

**`--shape-arabic` affects printed text only.** It is deliberately not applied to
`--json`, the library API, or anything a later stage consumes, because shaping
rewrites logical-order Unicode into presentation forms (U+FE70–U+FEFF) and
storing those is a real corruption: `"شيراز" in text` stops matching, copy-paste
produces text other tools cannot read, and the summary and translation stages
would be fed mangled input — a quiet accuracy loss rather than a visible error.
Reshaping the stored transcript is the tempting wrong fix.

## Audio acquisition is the weak link

Tier 3 depends on downloading audio with `yt-dlp`, and YouTube actively works
against this from server IPs. As of 20 December 2026 a yt-dlp maintainer stated
that the bot gate fires *before* proof-of-origin tokens are involved and that
the PO-token provider plugins should be presumed broken for it. Cookies from a
signed-in browser (`YOUTUBE_COOKIES_FILE`) or residential egress are what
actually get through, and signed-in cookies risk the account.

This is the main reason tier 3 is last rather than second: paying a transcript
provider ~$0.006 to reach a caption track is both cheaper and far less fragile
than maintaining a download workaround. The terms-of-service implications are
covered in [the architecture document](docs/ARCHITECTURE.md), section 7.

## Summary, key points and Q&A

One model call produces the summary, the key points, the Q&A **and** the
translation. Splitting them would re-send the transcript and pay input tokens
twice for no quality gain. Roughly **$0.0017** for a 90-minute Arabic video.

The prompt ([`summarize/prompts.py`](youtube_summarizer/summarize/prompts.py))
is built around four rules, each answering a specific failure:

- **Every claim carries a timestamp.** *"If you cannot point to where the
  transcript says something, you may not write it."*
- **"Not covered" is an allowed answer.** Without that escape hatch, a model
  asked for 6 key points from a thin transcript manufactures 6.
- **The Q&A audience is specified.** Left to itself, a model writes
  comprehension-quiz trivia ("What does the speaker mention at 5:00?"), which no
  real viewer asks. The prompt names the actual audience and bans that register.
- **Output language is independent of transcript language** -- this is where
  translation happens.

### Citations are verified in code, not just requested

The prompt asks the model not to invent timestamps. Measured on a 1,724-segment
Arabic transcript, it mostly complies -- but 2 of 17 answer citations were off
by one to two seconds (`26:21` where the transcript says `26:19`). The content
was real; the citation had drifted.

So [`grounding.py`](youtube_summarizer/summarize/grounding.py) checks every one.
Within 5 seconds it snaps to the real segment; beyond that the citation is
removed and counted, and the run reports what fraction verified. A key point
that loses its timestamp is dropped entirely -- a claim about a moment is
unsourced without the moment.

Unprompted, the model also reports transcript defects rather than papering over
them: *"the figure given for that group is garbled in the recording and cannot
be relied on"*, *"an unexplained jump from 1:11 to 2:51"*.

## Caching

Keyed by video id, so a repeat request returns in **~0.2 s at $0** instead of
re-fetching. The design question was not storage but *what is safe to cache*:

> A fact about the **video** may be cached. A fact about our **infrastructure**
> may not.

`no_speech` is durable -- the audio will not grow speech later. But
`youtube_blocked` and `network_unavailable` describe this host right now, and
caching those would turn a transient outage into a permanent wrong answer for
that video. Successes live 30 days; fatal verdicts only 1 day, because they
reverse (a private video can be made public, a live stream ends).

Summary entries are keyed by model **and** prompt fingerprint. Without the
prompt in the key, editing the prompt would silently keep serving summaries
generated by the old instructions.

## Layout

```
README.md          what it does and why
DEVELOPER.md       how to run it: commands, configuration, extending it
Makefile           everyday tasks
web/               local website: page, server, and logs button
youtube_summarizer/
  pipeline.py      the fallback chain: ordering, fatal/recoverable, reporting
  cache.py         cache by video id; what is and is not safe to remember
  errors.py        the error taxonomy the chain branches on
  models.py        Segment, Transcript, Summary, non-speech filtering
  config.py        environment-driven config; no secrets in the repo
  pricing.py       per-provider rate card, cited
  youtube.py       URL parsing, availability and bot-gate classification
  audio.py         download, normalisation, chunk planning
  store.py         read a saved run back, so summarising is separable
  display.py       Arabic shaping, for terminals only -- never for stored data
  cli.py           command-line entry point
  sources/         one module per tier (1, 1b, 2, 3)
  asr/             one module per speech-recognition backend
  summarize/       prompts.py, grounding.py, one module per provider
tests/             295 offline tests, no network
docs/              research notes, plan, assignment brief
scripts/           the YouSumm comparison harness
```

Each pluggable layer sits behind an interface, so adding a provider is a new
module plus a registry entry, never a change to the chain logic -- see
[DEVELOPER.md](DEVELOPER.md#extending-it).

## Known limitations

- **Tier 3 has been proven once, on one video.** It transcribed a video with no
  caption track end to end -- captions, yt-dlp and the transcript API all
  failed, and `local:faster-whisper` returned 49 English segments
  (`output/ours/archive/`). The hosted ASR backends are still written against
  verified API specs rather than exercised, and no long video has gone through
  tier 3's chunking path for real.
- **"Captions not ready yet" falls through to speech recognition.** YouSumm
  queues these and notifies up to 24 hours later; a retry-later status is the
  better answer and is not implemented. This is no longer hypothetical: the
  no-captions sample above had auto-generated captions published by YouTube
  roughly 40 minutes later, and the next run served it from tier 1 in 3.6s. We
  paid for speech recognition that waiting would have made free.
- **Caption availability moves under you.** Tier 1 was bot-gating this host
  earlier in the day and serving captions freely by evening, and one sample
  gained a caption track mid-session. Any single run of the test matrix is a
  snapshot; `comparison.md` marks cached rows and lists superseded runs for
  exactly this reason.
- **Non-speech filtering is heuristic.** It keys on bracketed tags and music
  glyphs, so an ASR backend that emits hallucinated words over music would pass
  the check. Audio-level voice activity detection would be the robust fix.
- **No concurrency.** Chunks are transcribed serially, so tier 3 on a long video
  takes as long as it takes. Parallelising is an obvious win and belongs with
  the queue design in the architecture document.
