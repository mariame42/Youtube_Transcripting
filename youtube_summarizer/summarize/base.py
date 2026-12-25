"""The contract a summary provider implements."""

from __future__ import annotations

import abc
from collections.abc import Callable

from ..config import Config
from ..models import Segment, Summary, VideoMetadata

#: ``(kind, data)`` -- ``summary_partial`` while text arrives and
#: ``summary_reset`` when a model fails after showing some of it.
SummaryEventCallback = Callable[[str, dict], None]


class SummarizerBase(abc.ABC):
    """Turns a timestamped transcript into a summary, key points and Q&A.

    Kept behind an interface for the same reason the ASR backends are: the
    provider is a cost and quality decision that should be swappable without
    touching the pipeline, and Arabic quality in particular is still an open
    question on this project.
    """

    #: Human-readable id, used in logs and the result's provider field.
    name: str

    def __init__(self, config: Config) -> None:
        self.config = config

    @property
    @abc.abstractmethod
    def available(self) -> bool:
        """Whether this provider has the credentials and settings it needs."""

    @property
    def unavailable_reason(self) -> str:
        return "Not configured"

    @abc.abstractmethod
    def summarize(
        self,
        segments: list[Segment],
        target_language: str,
        metadata: VideoMetadata | None = None,
        source_language: str | None = None,
        on_event: SummaryEventCallback | None = None,
    ) -> Summary:
        """Summarise ``segments``, writing output in ``target_language``.

        When ``on_event`` is given, providers that can stream report the
        summary as it is written; others may ignore it.

        Implementations must ground every claim in the transcript and must not
        fabricate timestamps -- see ``prompts.py`` for why that is enforced in
        the prompt rather than checked afterwards.

        :raises SummarizationFailed: the provider could not produce a summary.
        :raises ConfigurationError: credentials or settings are missing.
        """
