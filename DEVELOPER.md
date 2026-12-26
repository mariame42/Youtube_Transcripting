# Developer guide

Everything you need to run, configure and extend the pipeline. The
[README](README.md) covers what it does and why; this covers how to drive it.

---

## Setup

Managed with [uv](https://docs.astral.sh/uv/), which handles the Python
toolchain and the virtualenv together — nothing to activate.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # once
make install
```

That creates `.venv`, installs from `uv.lock`, and copies `.env.example` to
`.env`. Python 3.11+ is required (yt-dlp dropped 3.10); `.python-version` pins
3.13 for development.

The pipeline runs with **no API keys at all** — tier 1 needs none and tier 3
falls back to local inference. Keys widen the chain rather than enable it.

```bash
make check    # which tiers and keys are live; contacts nothing
```

### Optional extras

```bash
uv sync --group local-asr       # local speech recognition, no API key
uv sync --extra arabic-display  # join Arabic letters in a terminal
uv sync --frozen                # reproduce uv.lock exactly
uv lock                         # after editing pyproject.toml
```

`local-asr` pulls in ctranslate2 (~29 MB) and downloads model weights on first
use (`small` ≈ 0.5 GB). On CPU it runs at roughly real time, so a 90-minute
video takes about 90 minutes. It is the no-credentials backstop, not a
production path.

---

## Everyday commands

```bash
make                # list targets
make run URL=...    # transcript only
make summarize URL=...                 # + summary, key points, Q&A
make summarize URL=... OUT_LANG=ar     # Arabic output
make resummarize FILE=out/en-summary.json   # re-summarise a saved run
make test
make lint           # or: make format
```

`OUT_LANG` is **not** called `LANG` on purpose: that is a locale variable make
inherits from the environment, so `LANG ?= en` would silently keep
`en_US.UTF-8`, and assigning it would export a bogus locale to child processes.

---

## CLI reference

The Makefile wraps the common cases. For anything else, call the CLI directly:

```bash
uv run youtube-summarizer --help
```

| Flag | Effect |
|---|---|
| `-l, --lang en\|ar` | Output language |
| `-s, --summarize` | Also generate summary, key points and Q&A |
| `-f, --from-transcript FILE` | Summarise a saved run; no YouTube access |
| `--summary-only` | Print just the summary block |
| `--no-segments` | Provenance, timing and cost only |
| `--json` | Full result as JSON |
| `-o, --output FILE` | Write to a file instead of stdout |
| `--shape-arabic` | Join Arabic letters for a terminal that cannot |
| `--refresh` | Ignore the cache and fetch again |
| `--clear-cache [VIDEO_ID]` | Forget one video, or all of them |
| `--check` | Report configured tiers and exit |
| `-v`, `-vv` | Info / debug logging |

### Exit codes

Distinct so a test harness can tell outcomes apart:

| Code | Meaning |
|---|---|
| 0 | Success |
| 2 | The video can never be transcribed (private, removed, speechless) |
| 3 | No source succeeded |
| 4 | Usage error |
| 5 | YouTube is blocking this host |

### Cache control

```bash
uv run youtube-summarizer URL --refresh            # bypass, then replace
uv run youtube-summarizer --clear-cache VIDEO_ID   # forget one video
uv run youtube-summarizer --clear-cache            # forget everything
make check                                         # how much is cached
```

`make clean` deliberately **leaves the cache alone** — those transcripts cost
real API calls, and deleting them as a side effect of clearing `__pycache__`
would be a foot-gun. Use `--clear-cache`, or `rm -rf .cache`.

### Test matrix

```bash
uv run python scripts/compare_yousumm_samples.py   # the 7 YouSumm samples
```

Writes `output/comparison.md`. Results are ranked before writing, so a run
blocked by YouTube cannot overwrite a good result from a run that got through.

### Diagnosing Arabic that looks "letter by letter"

Almost always a terminal that cannot shape cursive script, not corrupt data:

```bash
uv run python -c "from youtube_summarizer import fetch_transcript; \
t = fetch_transcript('VIDEO_ID','ar').transcript.text; \
print('presentation forms:', sum(1 for c in t if 0xFE70 <= ord(c) <= 0xFEFF))"
```

Zero means the data is fine — use `--shape-arabic`, or open the `--json` output
in a browser. See the README's Arabic section for why reshaping the *stored*
text would be the wrong fix.

---

## Configuration

Every setting is an environment variable, read from `.env` (gitignored) or the
environment. `.env.example` carries the ones you are likely to set;
the full list is below. **All have working defaults.**

### Keys

| Variable | Used by |
|---|---|
| `SUPADATA_API_KEY` | Tier 2, the third-party transcript API |
| `OPENROUTER_API_KEY` | Summary, key points, Q&A, translation |
| `GROQ_API_KEY` | Tier 3 speech recognition (cheapest) |
| `ELEVENLABS_API_KEY` | Tier 3 speech recognition (best Arabic) |
| `WEBSHARE_PROXY_USERNAME` / `_PASSWORD` | Residential proxy for tier 1 |

### Switches

`ENABLE_YOUTUBE_CAPTIONS`, `ENABLE_YTDLP_CAPTIONS`, `ENABLE_THIRD_PARTY_API`,
`ENABLE_SPEECH_RECOGNITION`, `ENABLE_SUMMARY`, `ENABLE_CACHE` — all default to
`true`. Useful for isolating one tier while testing.

### Tier 1 — YouTube captions

| Variable | Default | Notes |
|---|---|---|
| `YT_PROXY_HTTP_URL` / `_HTTPS_URL` | — | Any HTTP/HTTPS/SOCKS proxy |
| `YT_PROXY_RETRIES_WHEN_BLOCKED` | `3` | |
| `YTDLP_PLAYER_CLIENT` | — | InnerTube client for tier 1b (`tv`, `ios`, `mweb`…) |

### Tier 2 — third-party API

| Variable | Default | Notes |
|---|---|---|
| `SUPADATA_MODE` | `native` | `native` (captions, 1 credit) / `auto` / `generate` (2 credits per minute) |
| `SUPADATA_PLAN` | `pro` | Which published plan to price runs against |
| `SUPADATA_BASE_URL` | `https://api.supadata.ai/v1` | |
| `SUPADATA_POLL_INTERVAL_S` | `1.0` | Videos over ~20 min return an async job |
| `SUPADATA_POLL_TIMEOUT_S` | `300` | |
| `SUPADATA_REQUEST_TIMEOUT_S` | `30` | |
| `TRANSCRIPTYT_API_KEY` | — | Second hosted transcript API, tried after Supadata |
| `TRANSCRIPTYT_MODE` | `captions` | `captions` (1 credit) / `auto` (AI transcription if no captions, 1 credit per started minute) |
| `TRANSCRIPTYT_PLAN` | `micro` | Which published plan to price runs against |
| `TRANSCRIPTYT_BASE_URL` | `https://transcript-yt.com` | |
| `TRANSCRIPTYT_REQUEST_TIMEOUT_S` | `60` | |
| `ENABLE_TRANSCRIPTYT` | `true` | |

### Tier 3 — speech recognition

| Variable | Default | Notes |
|---|---|---|
| `ASR_BACKENDS` | `groq:whisper-large-v3-turbo,local:faster-whisper` | Preference order |
| `ASR_BACKENDS_ARABIC` | `elevenlabs:scribe_v3,groq:whisper-large-v3,local:faster-whisper` | Arabic routes differently — see README |
| `ASR_REQUEST_TIMEOUT_S` | `300` | |
| `ASR_MAX_RETRIES` | `2` | |
| `GROQ_BASE_URL` | `https://api.groq.com/openai/v1` | |
| `ELEVENLABS_BASE_URL` | `https://api.elevenlabs.io/v1` | |
| `LOCAL_WHISPER_MODEL` | `small` | `tiny`…`large-v3` |
| `LOCAL_WHISPER_DEVICE` | `auto` | |
| `LOCAL_WHISPER_COMPUTE_TYPE` | `int8` | |
| `LOCAL_WHISPER_VAD_FILTER` | `true` | Silero VAD; retried without it before declaring no speech |

### Audio

| Variable | Default | Notes |
|---|---|---|
| `AUDIO_CHUNK_SECONDS` | `600` | 600 s of 16 kHz mono FLAC stays under Groq's 25 MB cap |
| `AUDIO_CHUNK_OVERLAP_SECONDS` | `6` | Half trimmed from each seam when stitching |
| `AUDIO_SAMPLE_RATE` | `16000` | |
| `AUDIO_FORMAT` | `flac` | |
| `AUDIO_DOWNLOAD_TIMEOUT_S` | `900` | Wall-clock budget, enforced via a progress hook |
| `MAX_AUDIO_SECONDS` | `14400` | Spending guard: 4 h at $0.04/h ≈ $0.16 |
| `YOUTUBE_COOKIES_FILE` | — | Netscape cookie jar |
| `YOUTUBE_COOKIES_FROM_BROWSER` | — | `chrome`, `firefox`, `edge`, `brave`. Use `firefox` on Linux: yt-dlp cannot decrypt Chrome's login cookies there |
| `FFMPEG_PATH` | — | If neither on PATH nor via `imageio-ffmpeg` |

### Summary

| Variable | Default | Notes |
|---|---|---|
| `SUMMARY_MODELS` | `qwen/qwen4-35b-a3b,deepseek/…,google/gemini-2.5-flash-lite` | Preference order |
| `SUMMARY_PROVIDER` | `openrouter` | |
| `SUMMARY_TEMPERATURE` | `0.2` | |
| `SUMMARY_MAX_OUTPUT_TOKENS` | `8000` | Raised from 4000 so reasoning models do not cut the JSON off |
| `SUMMARY_MAX_TRANSCRIPT_CHARS` | `400000` | Guard, not routine chunking — every model has ≥1M context |
| `SUMMARY_REQUEST_TIMEOUT_S` | `180` | |
| `SUMMARY_MAX_RETRIES` | `2` | |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | |

### Cache

| Variable | Default | Notes |
|---|---|---|
| `CACHE_DIR` | `.cache` | |
| `CACHE_TTL_DAYS` | `30` | Successes |
| `CACHE_NEGATIVE_TTL_DAYS` | `1` | Fatal verdicts — these reverse, so they expire sooner |

### General

| Variable | Default | Notes |
|---|---|---|
| `DEFAULT_OUTPUT_LANGUAGE` | `en` | |
| `MIN_SPEECH_RATIO` | `0.35` | Below this, after stripping `[Music]`, a transcript is speechless |
| `MIN_SPEECH_CHARS` | `1` | |
| `WORK_DIR` | — | Keep downloaded audio instead of a temp dir (debugging; fills disks) |
| `NO_COLOR` / `FORCE_COLOR` | — | Standard conventions, honoured by the CLI |

---

## Extending it

The three pluggable layers all sit behind an interface, so adding a provider is
a new module rather than a change to the pipeline.

| To add | Write | Then |
|---|---|---|
| A transcript source | A module in `sources/` subclassing `TranscriptSourceBase` | Add it to `DEFAULT_CHAIN` in `sources/__init__.py` |
| An ASR backend | A module in `asr/` subclassing `ASRBackend` | Add it to `BACKEND_REGISTRY` and `pricing.py` |
| A summary provider | A module in `summarize/` subclassing `SummarizerBase` | Add it to `PROVIDERS` |

Every source must obey the error contract, which is what the fallback chain
branches on:

- **`SourceUnavailable`** — this tier could not deliver, but another might. The
  chain advances.
- **`FatalVideoError`** — private, removed, age-restricted, region-blocked,
  live, or genuinely speechless. The chain stops.

Collapsing those two is how summarisers end up fabricating summaries for videos
they never transcribed.

---

## Tests

```bash
make test                    # 295 tests
uv run pytest -v --durations=10
uv run pytest tests/test_cache.py -k grounding
```

The suite is **offline by design**. `conftest.py` stubs the metadata probe (the
one call that would otherwise reach the network) and replaces the pipeline's
cache with an inert one — without that, every test shares one cache keyed by
video id, and since they all use the same id, the first result gets served to
all the others.

Worth knowing when touching `conftest.py`: patching `CacheConfig` does **not**
work. Dataclass defaults are baked into the generated `__init__`, so a later
attribute patch is ignored.
