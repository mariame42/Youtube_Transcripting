#   make            list the targets
#   make install    create .venv and install the pipeline
#   make test       run the offline test suite
#   make run URL=https://youtu.be/VIDEO_ID OUT_LANG=ar
#
# Everything goes through `uv`, which manages both the Python toolchain and the
# virtualenv -- no `python -m venv`, no `source .venv/bin/activate`, no reliance
# on whatever Python happens to be on PATH. Install it once with:
#   curl -LsSf https://astral.sh/uv/install.sh | sh

UV := uv

# Deliberately not called LANG: that is a locale variable make inherits from the
# environment, so `LANG ?= en` would silently keep en_US.UTF-8 -- and assigning
# it would export a bogus locale to every child process.
OUT_LANG ?= en

# Terminals often cannot join Arabic letters, so Arabic runs shape the printed
# text. JSON output stays unshaped: that file is data, not a terminal view.
SHAPE_ARABIC := $(if $(filter ar,$(OUT_LANG)),--shape-arabic,)

.DEFAULT_GOAL := help
.PHONY: help install install-asr install-arabic sync lock test test-v lint format check compare run json summarize resummarize refresh cache-clear verify-arabic clean reset

help: ## Show this help
	@echo "YouTube transcript pipeline"
	@echo
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Variables"
	@echo "  URL=<youtube url or id>     the video to process"
	@echo "  FILE=<path>                 a saved run, for resummarize"
	@echo "  VIDEO=<id>                  one video, for cache-clear"
	@echo "  OUT_LANG=en|ar              output language (default: en)"
	@echo
	@echo "Example"
	@echo "  make summarize URL=https://youtu.be/VIDEO_ID OUT_LANG=ar"
	@echo
	@echo "Flags with no target of their own (pass to the CLI directly):"
	@echo "  uv run youtube-summarizer --help"
	@echo "    --summary-only   print just the summary block"
	@echo "    --no-segments    provenance, time and cost only"
	@echo "    --shape-arabic   join Arabic letters for a terminal that cannot"
	@echo "    -vv              debug logging"

install: ## Create .venv and install the pipeline with dev tools
	$(UV) sync
	@test -f .env || { cp .env.example .env && echo "Created .env from .env.example"; }

install-asr: ## Also install local speech recognition (no API key needed)
	$(UV) sync --group local-asr

install-arabic: ## Also install Arabic terminal shaping (display only)
	$(UV) sync --extra arabic-display

sync: ## Reinstall exactly what uv.lock pins
	$(UV) sync --frozen

lock: ## Update uv.lock after editing pyproject.toml
	$(UV) lock

test: ## Run the test suite (offline, no network)
	$(UV) run pytest

test-v: ## Run the test suite with per-test names and timings
	$(UV) run pytest -v --durations=10

lint: ## Check formatting and lint rules
	$(UV) run ruff check youtube_summarizer tests
	$(UV) run ruff format --check youtube_summarizer tests

format: ## Apply formatting and auto-fixable lint rules
	$(UV) run ruff check --fix youtube_summarizer tests
	$(UV) run ruff format youtube_summarizer tests

check: ## Report which fallback tiers are configured (contacts nothing)
	$(UV) run youtube-summarizer --check

compare: ## Run the YouSumm sample videos and write output/comparison.md
	$(UV) run python scripts/compare_yousumm_samples.py

# URL is required here rather than defaulted, so a bare `make run` explains
# itself instead of silently fetching some placeholder video.
run: ## Fetch a transcript: make run URL=... [OUT_LANG=en|ar]
ifndef URL
	$(error URL is required, e.g. make run URL=https://youtu.be/dQw4w9WgXcQ)
endif
	$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) $(SHAPE_ARABIC) -v

json: ## Same, as JSON under out/: make json URL=... [OUT_LANG=en|ar]
ifndef URL
	$(error URL is required, e.g. make json URL=https://youtu.be/dQw4w9WgXcQ)
endif
	@mkdir -p out
	$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) --json -o "out/transcript-$(OUT_LANG).json"

summarize: ## Transcript + summary/key points/Q&A: make summarize URL=... [OUT_LANG=en|ar]
ifndef URL
	$(error URL is required, e.g. make summarize URL=https://youtu.be/VIDEO_ID)
endif
	@mkdir -p out
	$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) --summarize \
		--json -o "out/$(OUT_LANG)-summary.json"
	@$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) --summarize --summary-only --shape-arabic

# Re-summarise a transcript already on disk: no YouTube access, one model call.
# Lets you A/B summary models on the same transcript without re-fetching it --
# which matters when fetching needed a residential IP or a paid provider.
resummarize: ## Summarise a saved transcript: make resummarize FILE=out/ar.json [OUT_LANG=en|ar]
ifndef FILE
	$(error FILE is required, e.g. make resummarize FILE=out/ar-summary.json)
endif
	$(UV) run youtube-summarizer --from-transcript "$(FILE)" --lang $(OUT_LANG) \
		--summary-only --shape-arabic

refresh: ## Re-fetch ignoring the cache: make refresh URL=... [OUT_LANG=en|ar]
ifndef URL
	$(error URL is required, e.g. make refresh URL=https://youtu.be/VIDEO_ID)
endif
	$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) --refresh $(SHAPE_ARABIC) -v

cache-clear: ## Forget cached results: make cache-clear [VIDEO=id] (default: all)
	$(UV) run youtube-summarizer --clear-cache $(VIDEO)

# Distinguishes genuinely corrupt Arabic from a terminal that cannot shape it.
verify-arabic: ## Check an Arabic transcript for real corruption: make verify-arabic URL=...
ifndef URL
	$(error URL is required, e.g. make verify-arabic URL=zUwU8PlIyH4)
endif
	@$(UV) run python -c "import sys; from youtube_summarizer import fetch_transcript; \
	r = fetch_transcript(sys.argv[1], 'ar'); t = r.transcript.text; segs = r.transcript.segments; \
	pres = [c for c in t if 0xFE70 <= ord(c) <= 0xFEFF or 0xFB50 <= ord(c) <= 0xFDFF]; \
	marks = sum(t.count(c) for c in '\u200e\u200f\u202a\u202b\u202c\u202d\u202e'); \
	runs = [s for s in segs if len(s.text.split()) >= 4 \
	        and sum(1 for w in s.text.split() if len(w) == 1) / len(s.text.split()) > 0.5]; \
	print(f'source                  : {r.transcript.source.value} via {r.transcript.provider}'); \
	print(f'segments                : {len(segs)}'); \
	print(f'presentation-form chars : {len(pres)}  (expected 0)'); \
	print(f'stray bidi marks        : {marks}  (expected 0)'); \
	print(f'letter-by-letter runs   : {len(runs)}  (expected 0)'); \
	print(); \
	print('Data is clean -- if it still looks wrong, your viewer cannot shape' \
	      ' Arabic. Try --shape-arabic, or open the --json output in a browser.' \
	      if not (pres or marks or runs) else 'Data is genuinely corrupt.')" "$(URL)"

clean: ## Remove build artifacts and generated output (keeps the video cache)
	rm -rf .pytest_cache .ruff_cache .work out
	find . -path ./.venv -prune -o -name __pycache__ -type d -print0 2>/dev/null \
		| xargs -0 rm -rf

reset: clean ## Also remove the virtualenv and the video cache
	rm -rf .venv .cache
