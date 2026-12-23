"""Verify every cited timestamp against the transcript it came from.

The prompt tells the model to copy timestamps verbatim and never invent one.
Measured on a 1,724-segment Arabic transcript, it mostly complies: 8/8 key-point
timestamps were exact, but 2 of 17 answer citations were off by one to two
seconds (``26:21`` where the transcript says ``26:19``). The cited content was
real; the citation had drifted.

That distinction is what this module acts on. A timestamp a couple of seconds
from a real segment is a transcription slip worth repairing -- caption segments
are only two to four seconds apart, so the intended segment is unambiguous. A
timestamp nowhere near any segment is a fabrication, and the brief forbids
passing those off as sourced, so it is removed and counted.

Enforcing this in code rather than trusting the prompt is the point: the prompt
is a request, this is a check, and the run reports what the check found.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..models import KeyPoint, QuestionAnswer, Segment, Summary

logger = logging.getLogger(__name__)

#: How far a cited timestamp may sit from a real segment and still be treated as
#: a mis-copy rather than an invention. Caption segments are 2-4 s apart, so a
#: drift inside this window identifies exactly one intended segment.
SNAP_TOLERANCE_S = 5

_TIMESTAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")


def parse_timestamp(label: str) -> int | None:
    """``1:02:05`` / ``12:34`` -> seconds. ``None`` if it is not a timestamp."""
    match = _TIMESTAMP.match(label.strip())
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)


@dataclass
class GroundingReport:
    """What verification found. Shipped with the result, not just logged."""

    checked: int = 0
    exact: int = 0
    #: Cited a second or two off a real segment; corrected to that segment.
    snapped: int = 0
    #: Matched no segment within tolerance; removed as unverifiable.
    dropped: int = 0
    dropped_values: list[str] = field(default_factory=list)

    @property
    def grounded_ratio(self) -> float:
        """Fraction of citations that resolved to a real segment (0.0-1.0)."""
        if not self.checked:
            return 1.0
        return (self.exact + self.snapped) / self.checked

    def as_dict(self) -> dict:
        return {
            "checked": self.checked,
            "exact": self.exact,
            "snapped": self.snapped,
            "dropped": self.dropped,
            "dropped_values": self.dropped_values,
            "grounded_ratio": round(self.grounded_ratio, 4),
        }


def _resolve(
    label: str, index: dict[int, str], times: list[int], report: GroundingReport
) -> str | None:
    """Return the verified timestamp for ``label``, or ``None`` to drop it."""
    report.checked += 1
    seconds = parse_timestamp(label)
    if seconds is None:
        report.dropped += 1
        report.dropped_values.append(label)
        return None

    if seconds in index:
        report.exact += 1
        return index[seconds]

    nearest = min(times, key=lambda t: abs(t - seconds))
    if abs(nearest - seconds) <= SNAP_TOLERANCE_S:
        report.snapped += 1
        return index[nearest]

    report.dropped += 1
    report.dropped_values.append(label)
    return None


def verify(summary: Summary, segments: list[Segment]) -> tuple[Summary, GroundingReport]:
    """Check and repair every timestamp in ``summary`` against ``segments``.

    Key points whose timestamp cannot be verified are dropped entirely -- a key
    point is a claim about a moment, and without the moment it is unsourced.
    Answers keep their text but lose unverifiable citations: the answer may still
    be correct, and :attr:`QuestionAnswer.answered` already distinguishes a cited
    answer from an uncited one.

    Key points are also sorted chronologically here rather than relying on the
    model, which returned them out of order in testing.
    """
    report = GroundingReport()
    if not segments:
        return summary, report

    index = {int(s.start): s.timestamp for s in segments}
    times = sorted(index)

    verified_points: list[KeyPoint] = []
    for point in summary.key_points:
        resolved = _resolve(point.timestamp, index, times, report)
        if resolved is None:
            logger.warning("Dropping key point with unverifiable timestamp %r", point.timestamp)
            continue
        verified_points.append(KeyPoint(timestamp=resolved, point=point.point))

    verified_points.sort(key=lambda k: parse_timestamp(k.timestamp) or 0)

    verified_questions: list[QuestionAnswer] = []
    for qa in summary.questions:
        resolved = [t for t in (_resolve(c, index, times, report) for c in qa.timestamps) if t]
        verified_questions.append(
            QuestionAnswer(question=qa.question, answer=qa.answer, timestamps=resolved)
        )

    summary.key_points = verified_points
    summary.questions = verified_questions

    if report.snapped or report.dropped:
        logger.info(
            "Grounding: %d/%d citations verified (%d snapped, %d dropped)",
            report.exact + report.snapped,
            report.checked,
            report.snapped,
            report.dropped,
        )
    return summary, report
