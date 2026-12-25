"""The contract every transcript source implements."""

from __future__ import annotations

import abc
from collections.abc import Callable, Iterable

from ..config import Config
from ..models import Segment, TextSource, Transcript, VideoMetadata


class TranscriptSourceBase(abc.ABC):
    """One tier of the fallback chain.

    Implementations must respect the error contract from ``errors.py``:

    * raise :class:`~youtube_summarizer.errors.SourceUnavailable` (or a
      subclass) when this tier cannot deliver but another one might;
    * raise :class:`~youtube_summarizer.errors.FatalVideoError` only when no
      tier could ever succeed for this video;
    * never return a ``Transcript`` that the caller would have to guess about.
    """

    #: Human-readable id used in logs and the attempt report.
    name: str
    #: Which of the three brief-mandated text sources this tier represents.
    kind: TextSource
    #: Whether this tier contacts YouTube from this host. When one such tier is
    #: bot-gated, the rest are too, so the chain skips them instead of making
    #: identical refused requests -- which also stops feeding the retry loop
    #: that deepens the block in the first place.
    reaches_youtube_directly: bool = True

    def __init__(self, config: Config) -> None:
        self.config = config
        #: Set by the pipeline for the duration of one ``fetch`` when a caller
        #: wants segments as they arrive rather than all at the end.
        self.on_segment: Callable[[Segment], None] | None = None

    def emit_segments(self, segments: Iterable[Segment]) -> None:
        """Hand segments to ``on_segment``, if anyone is listening."""
        if self.on_segment is None:
            return
        for segment in segments:
            self.on_segment(segment)

    @property
    def available(self) -> bool:
        """Whether this tier is enabled and has everything it needs to run.

        A tier that returns ``False`` is reported as ``skipped`` rather than
        ``failed``, which keeps "you forgot an API key" distinct from
        "the provider rejected the request".
        """
        return True

    @property
    def unavailable_reason(self) -> str:
        return "Not configured"

    @abc.abstractmethod
    def fetch(self, metadata: VideoMetadata, target_language: str) -> Transcript:
        """Produce a transcript for ``metadata.video_id``.

        ``target_language`` is the language the caller ultimately wants output
        in. Sources should prefer a source-language transcript that matches it
        when one exists, but must not translate here -- translation is a later,
        separately reported stage.
        """
        raise NotImplementedError
