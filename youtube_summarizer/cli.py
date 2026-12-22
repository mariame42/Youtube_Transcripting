"""Command-line entry point.

python -m youtube_summarizer --check
python -m youtube_summarizer "https://youtu.be/VIDEO_ID" --lang ar
python -m youtube_summarizer "URL" --json -o out/result.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import Config
from .display import INSTALL_HINT, shape_for_terminal, shaping_available
from .errors import AllSourcesFailed, FatalVideoError, PipelineError
from .models import AttemptOutcome, TranscriptResult
from .pipeline import TranscriptPipeline

#: Exit codes, so the test harness in hour 7 can distinguish outcomes.
EXIT_OK = 0
EXIT_FATAL_VIDEO = 2
EXIT_NO_SOURCE = 3
EXIT_USAGE = 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="youtube_summarizer",
        description="Fetch a timestamped YouTube transcript via an automatic fallback chain.",
    )
    parser.add_argument("url", nargs="?", help="YouTube URL or 11-character video id")
    parser.add_argument(
        "-l",
        "--lang",
        default=None,
        choices=["en", "ar"],
        help="Preferred output language (default: DEFAULT_OUTPUT_LANGUAGE, or en)",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit the full result as JSON instead of text"
    )
    parser.add_argument(
        "-o", "--output", type=Path, help="Write the result to this file instead of stdout"
    )
    parser.add_argument(
        "--no-segments",
        action="store_true",
        help="Omit the transcript body; report source, timing and cost only",
    )
    parser.add_argument(
        "--shape-arabic",
        action="store_true",
        help=(
            "Shape Arabic for a terminal that cannot do it itself. Affects "
            "printed text only, never --json output or stored data"
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Report which tiers are configured and exit, without contacting YouTube",
    )
    parser.add_argument(
        "-v", "--verbose", action="count", default=0, help="-v for info, -vv for debug"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)

    config = Config.from_env()

    if args.check:
        print(json.dumps(config.describe(), indent=2))
        return EXIT_OK

    if not args.url:
        build_parser().print_usage(sys.stderr)
        print("\nerror: a YouTube URL is required (or use --check)", file=sys.stderr)
        return EXIT_USAGE

    try:
        result = TranscriptPipeline(config).run(args.url, args.lang)
    except FatalVideoError as exc:
        _report_failure(exc, getattr(exc, "code", "fatal"))
        return EXIT_FATAL_VIDEO
    except AllSourcesFailed as exc:
        _report_failure(exc, exc.code)
        for attempt in exc.attempts:
            print(
                f"    {attempt.source:<20} {attempt.outcome.value:<8} {attempt.detail or ''}",
                file=sys.stderr,
            )
        return EXIT_NO_SOURCE
    except PipelineError as exc:
        _report_failure(exc, getattr(exc, "code", "error"))
        return EXIT_NO_SOURCE

    if args.shape_arabic and not shaping_available():
        print(f"warning: --shape-arabic ignored.\n{INSTALL_HINT}", file=sys.stderr)

    rendered = (
        # JSON deliberately never gets shaped: it is data, and presentation
        # forms would break search and every downstream consumer.
        json.dumps(
            result.as_dict(include_segments=not args.no_segments), indent=2, ensure_ascii=False
        )
        if args.json
        else render_text(
            result,
            include_segments=not args.no_segments,
            shape_arabic=args.shape_arabic,
        )
    )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        print(rendered)

    return EXIT_OK


def render_text(
    result: TranscriptResult,
    include_segments: bool = True,
    shape_arabic: bool = False,
) -> str:
    """Human-readable report: provenance and cost first, transcript second."""
    transcript = result.transcript
    lines = [
        f"Video       {result.metadata.title or result.metadata.video_id}",
        f"URL         {result.metadata.url}",
        f"Source      {transcript.source.value} via {transcript.provider}",
        f"Language    {transcript.language}"
        f"{' (auto-generated)' if transcript.is_generated else ' (manual captions)'}",
        f"Segments    {len(transcript.segments)} covering {transcript.covered_s / 60:.1f} min",
        f"Time        {result.elapsed_s:.2f} s",
        f"Cost        ${result.cost_usd:.5f}",
        "",
        "Fallback chain",
    ]

    marker = {
        AttemptOutcome.SUCCESS: "OK  ",
        AttemptOutcome.SKIPPED: "skip",
        AttemptOutcome.FAILED: "fail",
        AttemptOutcome.FATAL: "STOP",
    }
    for attempt in result.attempts:
        lines.append(
            f"  [{marker[attempt.outcome]}] {attempt.source:<20} "
            f"{attempt.elapsed_s:6.2f}s  {attempt.detail or ''}"
        )

    if include_segments:
        lines += ["", "Transcript"]
        # The timestamp stays left-to-right; only the text is shaped, so the
        # two do not fight over the direction of the line.
        shape = shape_for_terminal if shape_arabic else (lambda text: text)
        lines += [f"  [{s.timestamp}] {shape(s.text)}" for s in transcript.segments]

    return "\n".join(lines)


def _report_failure(exc: Exception, code: str) -> None:
    print(f"error [{code}]: {exc}", file=sys.stderr)


def _configure_logging(verbosity: int) -> None:
    level = logging.WARNING
    if verbosity == 1:
        level = logging.INFO
    elif verbosity >= 2:
        level = logging.DEBUG
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )


if __name__ == "__main__":
    sys.exit(main())
