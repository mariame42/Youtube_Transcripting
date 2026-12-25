# Everyday tasks. Anything not here is a one-off -- see DEVELOPER.md.
#
# Managed with uv, which handles the Python toolchain and the virtualenv
# together: nothing to activate, no reliance on whatever Python is on PATH.
#   curl -LsSf https://astral.sh/uv/install.sh | sh

UV := uv

# Deliberately not called LANG: that is a locale variable make inherits from the
# environment, so `LANG ?= en` would silently keep en_US.UTF-8 -- and assigning
# it would export a bogus locale to every child process.
OUT_LANG ?= en

# Most terminals cannot join Arabic letters, so Arabic runs shape the printed
# text. JSON output stays unshaped: that file is data, not a terminal view.
SHAPE_ARABIC := $(if $(filter ar,$(OUT_LANG)),--shape-arabic,)

.DEFAULT_GOAL := help
.PHONY: help install install-asr test lint format check run summarize resummarize ui clean

help: ## Show this help
	@echo "YouTube transcript pipeline"
	@echo
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Variables:  URL=<url|id>  FILE=<saved run>  OUT_LANG=en|ar"
	@echo
	@echo "  make install-asr"
	@echo "  make summarize URL=https://youtu.be/VIDEO_ID OUT_LANG=ar"
	@echo "  make ui"
	@echo
	@echo "Extra install options, cache control, the test matrix and all"
	@echo "settings are in DEVELOPER.md."

install: ## Create .venv and install everything needed to run
	$(UV) sync
	@test -f .env || { cp .env.example .env && echo "Created .env -- add your API keys"; }

install-asr: ## Install local Whisper for speech-to-text with no API key
	$(UV) sync --group local-asr
	@echo "Local Whisper is installed. The first speech-to-text run downloads the model (~0.5 GB)."

test: ## Run the test suite (offline, no network)
	$(UV) run pytest

lint: ## Check formatting and lint rules
	$(UV) run ruff check youtube_summarizer web analysis tests
	$(UV) run ruff format --check youtube_summarizer web analysis tests

format: ## Apply formatting and auto-fixable lint rules
	$(UV) run ruff check --fix youtube_summarizer web analysis tests
	$(UV) run ruff format youtube_summarizer web analysis tests

check: ## Report which tiers and keys are live (contacts nothing)
	$(UV) run youtube-summarizer --check

# URL is required rather than defaulted, so a bare `make run` explains itself
# instead of silently fetching some placeholder video.
run: ## Transcript only: make run URL=... [OUT_LANG=en|ar]
ifndef URL
	$(error URL is required, e.g. make run URL=https://youtu.be/dQw4w9WgXcQ)
endif
	$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) $(SHAPE_ARABIC) -v

summarize: ## Transcript + summary, key points and Q&A: make summarize URL=...
ifndef URL
	$(error URL is required, e.g. make summarize URL=https://youtu.be/VIDEO_ID)
endif
	@mkdir -p out
	$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) --summarize \
		--json -o "out/$(OUT_LANG)-summary.json"
	@$(UV) run youtube-summarizer "$(URL)" --lang $(OUT_LANG) --summarize \
		--summary-only $(SHAPE_ARABIC)

# Re-summarise a transcript already on disk: no YouTube access, one model call.
# This is how you compare summary models without re-fetching a transcript that
# may have needed a residential IP or a paid provider to obtain.
resummarize: ## Summarise a saved run: make resummarize FILE=out/en-summary.json
ifndef FILE
	$(error FILE is required, e.g. make resummarize FILE=out/en-summary.json)
endif
	$(UV) run youtube-summarizer --from-transcript "$(FILE)" --lang $(OUT_LANG) \
		--summary-only $(SHAPE_ARABIC)

ui: ## Open the local web UI: make ui
	$(UV) run python -m web

# Leaves .cache alone: those transcripts cost real API calls, and wiping them as
# a side effect of clearing __pycache__ is a foot-gun. Use `--clear-cache`.
clean: ## Remove build artifacts and generated output (keeps the cache)
	rm -rf .pytest_cache .ruff_cache .work out
	find . -path ./.venv -prune -o -name __pycache__ -type d -print0 2>/dev/null \
		| xargs -0 rm -rf
