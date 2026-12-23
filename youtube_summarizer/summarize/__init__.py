"""Summary, key points and Q&A generation."""

from __future__ import annotations

from ..config import Config
from .base import SummarizerBase
from .grounding import GroundingReport, parse_timestamp, verify
from .openrouter import OpenRouterSummarizer
from .prompts import (
    SUMMARY_SCHEMA,
    build_system_prompt,
    build_user_message,
    normalise_language,
    render_transcript,
)

#: Provider registry. One entry today; the interface is what makes a second one
#: a sibling module rather than a rewrite.
PROVIDERS: dict[str, type[SummarizerBase]] = {
    "openrouter": OpenRouterSummarizer,
}


def build_summarizer(config: Config) -> SummarizerBase:
    """Instantiate the configured summary provider."""
    from ..errors import ConfigurationError

    provider = config.summary.provider
    cls = PROVIDERS.get(provider)
    if cls is None:
        known = ", ".join(sorted(PROVIDERS))
        raise ConfigurationError(f"Unknown summary provider {provider!r}. Known providers: {known}")
    return cls(config)


__all__ = [
    "SummarizerBase",
    "GroundingReport",
    "verify",
    "parse_timestamp",
    "OpenRouterSummarizer",
    "PROVIDERS",
    "build_summarizer",
    "SUMMARY_SCHEMA",
    "build_system_prompt",
    "build_user_message",
    "render_transcript",
    "normalise_language",
]
