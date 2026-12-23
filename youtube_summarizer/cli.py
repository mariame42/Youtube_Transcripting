"""Command-line entry point.

python -m youtube_summarizer --check
python -m youtube_summarizer "https://youtu.be/VIDEO_ID" --lang ar
python -m youtube_summarizer "URL" --json -o out/result.json
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from .cache import Cache
from .config import Config
from .display import INSTALL_HINT, shape_for_terminal, shaping_available
from .errors import AllSourcesFailed, FatalVideoError, PipelineError, YouTubeBlocked
from .models import AttemptOutcome, TranscriptResult
from .pipeline import TranscriptPipeline
from .store import TranscriptFileError, load_result

# --------------------------------------------------------------------------- #
# Colour
#
# Only ever applied to text headed for a terminal. Escape codes written into a
# redirected stream or an `-o` file would corrupt it, so every call site passes
# an explicit decision rather than colouring by default.
# --------------------------------------------------------------------------- #

_RED = "\033[31m"
_YELLOW = "\033[33m"
_GREEN = "\033[32m"
_DIM = "\033[2m"
_RESET = "\033[0m"


def supports_colour(stream) -> bool:
    """Whether ``stream`` is a terminal that should receive escape codes.

    Honours the ``NO_COLOR`` convention and ``FORCE_COLOR`` for CI, and treats
    a non-tty (pipe, file, captured output) as plain text.
    """
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return bool(getattr(stream, "isatty", None) and stream.isatty())


def _paint(text: str, colour: str, enabled: bool) -> str:
    return f"{colour}{text}{_RESET}" if enabled else text


#: Exit codes, so the test harness in hour 7 can distinguish outcomes.
EXIT_OK = 0
EXIT_FATAL_VIDEO = 2
EXIT_NO_SOURCE = 3
EXIT_USAGE = 4
#: The host cannot reach YouTube, which is an operator problem, not a video one.
EXIT_YOUTUBE_BLOCKED = 5


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="youtube_summarizer",
        description="Fetch a timestamped YouTube transcript via an automatic fallback chain.",
    )
    parser.add_argument("url", nargs="?", help="YouTube URL or 11-character video id")
    parser.add_argument(
        "-s",
        "--summarize",
        action="store_true",
        help="Also generate summary, key points and Q&A in the output language",
    )
    parser.add_argument(
        "-f",
        "--from-transcript",
        type=Path,
        metavar="FILE",
        help=(
            "Summarise a transcript saved earlier by --json instead of fetching "
            "one. Implies --summarize; costs one model call and no YouTube access"
        ),
    )
    parser.add_argument(
        "--summary-only",
        action="store_true",
        help="Print just the summary block, omitting the transcript and chain",
    )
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
        "--refresh",
        action="store_true",
        help="Ignore any cached result and fetch again, replacing the entry",
    )
    parser.add_argument(
        "--clear-cache",
        nargs="?",
        const="",
        metavar="VIDEO_ID",
        help="Delete cached entries for one video, or all of them, then exit",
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

    if args.clear_cache is not None:
        cache = Cache(config.cache.directory, enabled=True)
        removed = cache.clear(args.clear_cache or None)
        target = args.clear_cache or "all videos"
        print(f"Removed {removed} cached entr{'y' if removed == 1 else 'ies'} for {target}")
        return EXIT_OK

    if args.check:
        described = config.describe()
        described["cache"].update(Cache(config.cache.directory).stats())
        print(json.dumps(described, indent=2))
        return EXIT_OK

    if not args.url and not args.from_transcript:
        build_parser().print_usage(sys.stderr)
        print(
            "\nerror: a YouTube URL is required (or --from-transcript FILE, or --check)",
            file=sys.stderr,
        )
        return EXIT_USAGE

    # --from-transcript skips the whole fallback chain: the transcript is
    # already on disk, so this is a pure summary run.
    if args.from_transcript:
        try:
            result = load_result(args.from_transcript)
        except TranscriptFileError as exc:
            _report_failure(exc, exc.code)
            return EXIT_USAGE
        language = (args.lang or config.default_language).lower()
        TranscriptPipeline(config).add_summary(result, language, use_cache=not args.refresh)
        if result.summary is None:
            _report_failure(
                Exception(result.summary_error or "summary unavailable"), "summarization_failed"
            )
            return EXIT_NO_SOURCE
        return _emit(result, args)

    try:
        result = TranscriptPipeline(config).run(
            args.url,
            args.lang,
            summarize=args.summarize or args.summary_only,
            use_cache=not args.refresh,
        )
    except YouTubeBlocked as exc:
        # Printed without the per-tier wall of identical refusals: they all say
        # the same thing, and the remedy is what the reader needs.
        _report_failure(exc, exc.code)
        return EXIT_YOUTUBE_BLOCKED
    except FatalVideoError as exc:
        _report_failure(exc, getattr(exc, "code", "fatal"))
        return EXIT_FATAL_VIDEO
    except AllSourcesFailed as exc:
        _report_failure(exc, exc.code)
        red = supports_colour(sys.stderr)
        for attempt in exc.attempts:
            line = f"    {attempt.source:<20} {attempt.outcome.value:<8} {attempt.detail or ''}"
            colour = _RED if attempt.outcome is AttemptOutcome.FAILED else _DIM
            print(_paint(line, colour, red), file=sys.stderr)
        return EXIT_NO_SOURCE
    except PipelineError as exc:
        _report_failure(exc, getattr(exc, "code", "error"))
        return EXIT_NO_SOURCE

    return _emit(result, args)


def _emit(result: TranscriptResult, args: argparse.Namespace) -> int:
    """Render the result and write it to stdout or ``--output``."""
    if args.shape_arabic and not shaping_available():
        print(
            _paint(
                f"warning: --shape-arabic ignored.\n{INSTALL_HINT}",
                _YELLOW,
                supports_colour(sys.stderr),
            ),
            file=sys.stderr,
        )

    rendered = (
        # JSON deliberately never gets shaped: it is data, and presentation
        # forms would break search and every downstream consumer.
        json.dumps(
            result.as_dict(include_segments=not args.no_segments), indent=2, ensure_ascii=False
        )
        if args.json
        else render_text(
            result,
            include_segments=not args.no_segments and not args.summary_only,
            shape_arabic=args.shape_arabic,
            # Writing to a file means no escape codes, whatever stdout is.
            colour=supports_colour(sys.stdout) and args.output is None,
            summary_only=args.summary_only,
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
    colour: bool = False,
    summary_only: bool = False,
) -> str:
    """Human-readable report: provenance and cost first, transcript second."""
    transcript = result.transcript
    shape = shape_for_terminal if shape_arabic else (lambda text: text)

    if summary_only:
        return "\n".join(_render_summary(result, shape, colour))

    lines = [
        f"Video       {result.metadata.title or result.metadata.video_id}",
        f"URL         {result.metadata.url}",
        f"Source      {transcript.source.value} via {transcript.provider}",
        f"Language    {transcript.language}{_provenance(transcript.is_generated)}",
        f"Segments    {len(transcript.segments)} covering {transcript.covered_s / 60:.1f} min",
        f"Time        {result.elapsed_s:.2f} s"
        + (_paint("  (cache hit)", _GREEN, colour) if result.cache_hit else ""),
        f"Cost        ${result.cost_usd:.5f}",
        "",
        "Fallback chain",
    ]

    marker = {
        AttemptOutcome.SUCCESS: ("OK  ", _GREEN),
        AttemptOutcome.SKIPPED: ("skip", _DIM),
        AttemptOutcome.FAILED: ("fail", _RED),
        AttemptOutcome.FATAL: ("STOP", _RED),
    }
    for attempt in result.attempts:
        label, tint = marker[attempt.outcome]
        # Only the marker and detail are tinted. The transcript itself is never
        # coloured: escape codes interleaved with bidi-reordered Arabic produce
        # genuinely unreadable output.
        lines.append(
            f"  [{_paint(label, tint, colour)}] {attempt.source:<20} "
            f"{attempt.elapsed_s:6.2f}s  {_paint(attempt.detail or '', tint, colour)}"
        )

    if result.summary or result.summary_error:
        lines += [""] + _render_summary(result, shape, colour)

    if include_segments:
        lines += ["", "Transcript"]
        # The timestamp stays left-to-right; only the text is shaped, so the
        # two do not fight over the direction of the line.
        lines += [f"  [{s.timestamp}] {shape(s.text)}" for s in transcript.segments]

    return "\n".join(lines)


def _render_summary(result: TranscriptResult, shape, colour: bool) -> list[str]:
    """The summary block: paragraph, key points, then Q&A.

    Timestamps are left unshaped and outside the shaped span -- they are digits,
    not language, and dragging them into a bidi run reverses them.
    """
    if result.summary is None:
        return [
            _paint(
                f"Summary     unavailable: {result.summary_error or 'not requested'}",
                _YELLOW,
                colour,
            )
        ]

    s = result.summary
    grounding = s.grounding or {}
    verified = grounding.get("grounded_ratio")
    lines = [
        _paint("Summary", _GREEN, colour),
        f"  model       {s.provider}",
        f"  cost        ${s.cost_usd:.5f}  ({s.input_tokens:,} in / {s.output_tokens:,} out, {s.elapsed_s:.1f}s)",
    ]
    if verified is not None:
        note = f"  citations   {verified * 100:.0f}% verified against the transcript"
        if grounding.get("dropped"):
            note += f" ({grounding['dropped']} unverifiable, removed)"
        lines.append(_paint(note, _DIM if verified == 1.0 else _YELLOW, colour))
    if s.transcript_truncated:
        lines.append(
            _paint(
                "  note        transcript was truncated to fit the context window", _YELLOW, colour
            )
        )
    if s.coverage_note:
        lines.append(_paint(f"  coverage    {shape(s.coverage_note)}", _YELLOW, colour))

    if s.title:
        lines += ["", f"  {shape(s.title)}"]
    if s.summary:
        lines += ["", _wrap(shape(s.summary), indent="  ")]

    if s.key_points:
        lines += ["", "Key points"]
        lines += [f"  [{k.timestamp}] {shape(k.point)}" for k in s.key_points]

    if s.questions:
        lines += ["", "Questions"]
        for qa in s.questions:
            lines.append(f"  Q  {shape(qa.question)}")
            lines.append(_wrap(shape(qa.answer), indent="     "))
            cited = ", ".join(qa.timestamps)
            lines.append(
                f"     [{cited}]"
                if cited
                else _paint("     [not answered in the transcript]", _YELLOW, colour)
            )
            lines.append("")
    return lines


def _wrap(text: str, indent: str = "", width: int = 88) -> str:
    """Soft-wrap a paragraph. Arabic is wrapped by character count like any text."""
    import textwrap

    return textwrap.fill(text, width=width, initial_indent=indent, subsequent_indent=indent)


def _provenance(is_generated: bool | None) -> str:
    """Label caption provenance, including when the provider does not report it."""
    if is_generated is None:
        return " (provenance not reported by this provider)"
    return " (auto-generated)" if is_generated else " (manual captions)"


def _report_failure(exc: Exception, code: str) -> None:
    """Print a failure to stderr, in red when stderr is a terminal."""
    red = supports_colour(sys.stderr)
    print(_paint(f"error [{code}]: {exc}", _RED, red), file=sys.stderr)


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
