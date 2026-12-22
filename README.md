# YouTube Video Summary Pipeline

Technical assignment for X14 Media. Paste a YouTube URL, get a timestamped
transcript, a translation and a short AI summary, in English or Arabic.

**Status: the transcript pipeline (hours 2-4) is built.** Summary and
translation (hour 5) and caching (hour 6) are not yet implemented -- see
[Not built yet](#not-built-yet). Progress against the plan is in
[docs/plan.md](docs/plan.md).

---

## What works today

A YouTube URL resolves to a timestamped transcript through a three-tier
fallback chain that switches automatically, reporting the source, elapsed time
and estimated cost of every run.

```bash
make run URL=https://youtu.be/VIDEO_ID OUT_LANG=en
```

```
Video       2-Hour Stanford AI Lecture
Source      existing_captions via youtube-transcript-api
Language    en (auto-generated)
Segments    2764 covering 104.3 min
Time        2.32 s
Cost        $0.00000

Fallback chain
  [OK  ] youtube_captions       2.31s  2764 segments in en
```

## The fallback chain

Ordered cheapest and fastest first. Tiers 1 and 2 read the *same* caption
track; they differ only in how they reach it, so moving between them costs
nothing in quality.

| # | Tier | Latency | Cost / video | Why it exists | Fails when |
|---|------|---------|--------------|---------------|------------|
| 1 | YouTube caption track | ~1-3 s | $0 | Free and instant when it works | No captions, or our IP is bot-gated |
| 2 | Third-party transcript API | ~2-30 s | ~$0.006 | Reaches captions from a server IP, which tier 1 cannot | No caption track exists at all |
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
covered in the architecture document (hours 8-9).

## Setup

Managed with [uv](https://docs.astral.sh/uv/), which handles the Python
toolchain and the virtualenv together -- there is no system Python to match and
nothing to activate. Install it once:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then:

```bash
make install
```

That creates `.venv`, installs from `uv.lock`, and copies `.env.example` to
`.env` if you do not have one. `make` on its own lists every target.

The pipeline runs with **no credentials at all**: tier 1 needs none, and tier 3
can fall back to local inference. Keys widen the chain rather than enable it.
Check what is live:

```bash
make check
```

To run speech recognition locally, with no API key and no per-video cost:

```bash
make install-asr
```

`pyproject.toml` is the single source of truth for dependencies and `uv.lock`
pins the resolution, so `make sync` reproduces an identical environment. Python
3.11 or newer is required (yt-dlp dropped 3.10); `.python-version` pins 3.13 for
development.

`ffmpeg` is needed for tier 3 only. The pipeline prefers a system install
(`sudo apt install ffmpeg`) and falls back to the `imageio-ffmpeg` wheel, which
ships a static build and needs no root.

### Keys

All credentials come from the environment; `.env` is gitignored and
`.env.example` documents every variable without carrying a value. No key is
required to run the pipeline.

| Variable | Tier | Free tier |
|---|---|---|
| `SUPADATA_API_KEY` | 2 | 100 credits/month |
| `GROQ_API_KEY` | 3 | yes, rate-limited |
| `ELEVENLABS_API_KEY` | 3 | 4 h 30 min/month |
| `WEBSHARE_PROXY_USERNAME` / `_PASSWORD` | 1 | no (paid residential) |

## Usage

Through make:

```bash
make run URL=https://youtu.be/VIDEO_ID
make run URL=https://youtu.be/VIDEO_ID OUT_LANG=ar
make json URL=https://youtu.be/VIDEO_ID OUT_LANG=ar   # -> out/transcript-ar.json
```

(The variable is `OUT_LANG`, not `LANG`: the latter is a locale variable make
inherits from the environment, and using it would both ignore the default and
export a bogus locale to the child process.)

Or the CLI directly, for the flags make does not wrap:

```bash
uv run youtube-summarizer "URL"                       # human-readable report
uv run youtube-summarizer "URL" --no-segments         # provenance, time, cost only
uv run youtube-summarizer "URL" -vv                   # -v progress, -vv debug
```

Exit codes: `0` success, `2` the video can never be transcribed, `3` no source
succeeded, `4` usage error.

As a library:

```python
from youtube_summarizer import fetch_transcript

result = fetch_transcript("https://youtu.be/VIDEO_ID", "en")
print(result.transcript.source.value, result.cost_usd, result.elapsed_s)
for segment in result.transcript.segments:
    print(f"[{segment.timestamp}] {segment.text}")
```

## Tests

```bash
make test
```

140 tests, no network access: the metadata probe is stubbed globally in
`tests/conftest.py` and the chain is exercised with fake sources. They cover
URL parsing, the fatal/recoverable split, chunk tiling, overlap stitching,
caption track selection, millisecond-to-second conversion, and the
speechless-video guard.

The six-video functional test matrix the brief requires (Arabic and English,
with and without captions, one over 60 minutes) is hour 7 and not yet recorded.
What has been run end-to-end so far:

| Video | Length | Tier | Result |
|---|---|---|---|
| `dQw4w9WgXcQ` (English, manual captions) | 3.5 min | 1 | 61 segments, 1.6 s, $0 |
| `zUwU8PlIyH4` (Arabic, auto captions) | 106.1 min | 1 | 2,017 segments, 2.0 s, $0 |
| `wsXkiX87KnM` (English, auto captions) | 104.3 min | 1 | 2,764 segments, 2.3 s, $0 |
| `aaaaaaaaaaa` (invalid id) | - | 1 | fatal `video_removed`, chain stopped, exit 2 |
| `jNQXAC9IVRw`, captions disabled | 19 s | 3 | download -> FLAC -> local Whisper, 2 segments, 10.1 s |
| `dQw4w9WgXcQ`, captions disabled | 3.5 min | 3 | 4 chunks stitched, continuous 0:34-3:23 timeline |
| all tiers disabled | - | - | `all_sources_failed` with per-tier reasons, exit 3 |

The Arabic result answers an open question from the YouSumm research: an Arabic
video with Arabic captions works here, in Arabic, where YouSumm returned
"not available".

Tier 3 was verified by disabling tiers 1 and 2 to force it. The multi-chunk run
is the one that matters: timestamps run continuously across all three chunk
seams with no duplicated lines, and the instrumental break shows up as a gap
rather than invented text. Tier 2 has not been exercised against the live
service -- there is no API key.

## Layout

```
Makefile           every task: install, test, lint, run
pyproject.toml     dependencies (uv-managed); uv.lock pins the resolution
youtube_summarizer/
  pipeline.py      the fallback chain: ordering, fatal/recoverable, reporting
  config.py        environment-driven config; no secrets in the repo
  errors.py        the error taxonomy the chain branches on
  models.py        Segment, Transcript, SourceAttempt, non-speech filtering
  pricing.py       per-provider rate card, cited
  youtube.py       URL parsing and availability probing
  audio.py         download, normalisation, chunk planning
  cli.py           command-line entry point
  sources/         one module per tier, behind a common interface
  asr/             one module per ASR backend, behind a common interface
tests/             140 offline tests
docs/              research notes, plan, assignment brief
```

Adding a transcript provider means writing one module in `sources/` and adding
it to `DEFAULT_CHAIN`. Adding an ASR provider means one module in `asr/` and one
registry entry. Neither touches the chain logic.

## Not built yet

- **Summary and translation (hour 5).** No model call is wired up yet. The
  pipeline returns transcripts only. `TranscriptResult` is the intended input.
- **Caching (hour 6).** `Config.cache_dir` exists and is unused. Every run
  currently re-fetches. Cache key is video id + output language.
- **Tiers 2 and 3 have not been exercised against live services.** Tier 2 has
  no API key; tier 3's chunking arithmetic is unit-tested but its download path
  has not run end-to-end here. Both are implemented, neither is proven.
- **"Captions not ready yet."** YouSumm queues these and notifies up to 24 hours
  later. The chain currently falls through to speech recognition instead; a
  retry-later status is the better answer and is not implemented.
- **Non-speech filtering is heuristic.** It keys on bracketed tags and music
  glyphs, so an ASR backend that emits hallucinated words over music would pass
  the check. Audio-level voice activity detection would be the robust fix.
- **No concurrency.** Chunks are transcribed serially, so tier 3 on a long video
  takes as long as it takes. Parallelising is an obvious win and belongs with
  the queue design in the architecture document.
