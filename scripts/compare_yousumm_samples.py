"""Run the YouSumm black-box samples through our pipeline and write a comparison.

Results go to ``output/``, which is gitignored. Re-run with:

    uv run python scripts/compare_yousumm_samples.py
"""

from __future__ import annotations

import json
import pathlib
import time
from datetime import datetime
from pathlib import Path

from youtube_summarizer.audio import DownloadTimeout
from youtube_summarizer.errors import (
    AllSourcesFailed,
    BlockedByYouTube,
    FatalVideoError,
    NetworkUnavailable,
    PipelineError,
    YouTubeBlocked,
)
from youtube_summarizer.pipeline import TranscriptPipeline

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output"

# Observed YouSumm app results, recorded by hand during black-box testing.
SAMPLES = [
    {
        "id": "N6fadxTRTBY",
        "label": "Arabic as main + more than hour",
        "url": "https://youtu.be/N6fadxTRTBY",
        "lang": "ar",
        "yousumm": {
            "time": "4 sec",
            "processed": True,
            "languages": "arabic",
            "error": None,
        },
    },
    {
        "id": "q0mmJrkQYaU",
        "label": "No sound",
        "url": "https://youtu.be/q0mmJrkQYaU",
        "lang": "en",
        "yousumm": {
            "time": "6 sec",
            "processed": False,
            "languages": None,
            "error": "No subtitles for this video / youtube doesn't provide subtitles for this video",
        },
    },
    {
        "id": "ocH1NEPn17E",
        "label": "Birds sound",
        "url": "https://youtu.be/ocH1NEPn17E",
        "lang": "ar",
        "yousumm": {
            "time": "40-50 sec first run; later runs instant (cache)",
            "processed": False,
            "languages": None,
            "error": "No subtitles for this video / youtube doesn't provide subtitles for this video",
        },
    },
    {
        "id": "1F_WfPYqYQk",
        "label": "Music, subtitles are [music] tags",
        "url": "https://youtu.be/1F_WfPYqYQk",
        "lang": "ar",
        "yousumm": {
            "time": "4 sec",
            "processed": True,
            "languages": "arabic",
            "error": None,
        },
    },
    {
        "id": "jscJ8ep7WV4",
        "label": 'With subtitles "Hi only"',
        "url": "https://youtu.be/jscJ8ep7WV4",
        "lang": "ar",
        "yousumm": {
            "time": "4 sec",
            "processed": True,
            "languages": "arabic",
            "error": None,
        },
    },
    {
        "id": "X49Hoh5tR-0",
        "label": "With full subtitles",
        "url": "https://youtu.be/X49Hoh5tR-0",
        "lang": "en",
        "yousumm": {
            "time": "20 sec",
            "processed": True,
            "languages": "english",
            "error": None,
        },
    },
    {
        "id": "-nDBEFGPwgo",
        "label": "Without subtitles",
        "url": "https://youtu.be/-nDBEFGPwgo",
        "lang": "en",
        "yousumm": {
            "time": "6 sec",
            "processed": False,
            "languages": None,
            "error": "No subtitles for this video / youtube doesn't provide subtitles for this video",
        },
    },
]


# How much a result is worth keeping. A run blocked by YouTube tells us nothing
# about the video, so it must never overwrite a real verdict from a run that got
# through -- in a flaky environment the newest run is often the least useful one.
# Derived from the error classes rather than hand-written strings: the first
# version of this set listed "blocked_by_youtube" but not "youtube_blocked",
# so a fully gated run was scored as a real finding about the video and
# preserved over good data. Deriving it makes a missing code an ImportError.
_INFRASTRUCTURE_ERRORS = (
    AllSourcesFailed,
    YouTubeBlocked,
    NetworkUnavailable,
    BlockedByYouTube,
    DownloadTimeout,
)
_INFRASTRUCTURE_CODES = {error.code for error in _INFRASTRUCTURE_ERRORS}


def _result_rank(result: dict) -> int:
    """2 = transcript, 1 = real verdict about the video, 0 = infrastructure noise."""
    if result.get("processed"):
        return 2
    if result.get("error_code") in _INFRASTRUCTURE_CODES:
        return 0
    return 1


def _load_previous(path: pathlib.Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _preview(segments, limit: int = 8) -> list[str]:
    lines = []
    for segment in segments[:limit]:
        lines.append(f"[{segment.timestamp}] {segment.text}")
    if len(segments) > limit:
        lines.append(f"... ({len(segments) - limit} more segments)")
    return lines


def run_ours(sample: dict) -> dict:
    started = time.monotonic()
    try:
        result = TranscriptPipeline().run(sample["url"], sample["lang"])
    except FatalVideoError as exc:
        return {
            "processed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "language": None,
            "source": None,
            "error_code": getattr(exc, "code", "fatal"),
            "error": str(exc),
            "attempts": [a.as_dict() for a in getattr(exc, "attempts", [])],
            # A fatal verdict can follow a tier that succeeded and charged us
            # (no_speech after a paid fetch), so cost comes from the attempts.
            "cost_usd": round(
                sum(a.cost_usd for a in getattr(exc, "attempts", [])), 6
            ),
            "preview": [],
        }
    except AllSourcesFailed as exc:
        return {
            "processed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "language": None,
            "source": None,
            "error_code": exc.code,
            "error": str(exc),
            "attempts": [a.as_dict() for a in exc.attempts],
            "cost_usd": round(sum(a.cost_usd for a in exc.attempts), 6),
            "preview": [],
        }
    except PipelineError as exc:
        return {
            "processed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "language": None,
            "source": None,
            "error_code": getattr(exc, "code", "error"),
            "error": str(exc),
            "attempts": [a.as_dict() for a in getattr(exc, "attempts", [])],
            # A fatal verdict can follow a tier that succeeded and charged us
            # (no_speech after a paid fetch), so cost comes from the attempts.
            "cost_usd": round(
                sum(a.cost_usd for a in getattr(exc, "attempts", [])), 6
            ),
            "preview": [],
        }

    payload = result.as_dict(include_segments=True)
    payload["processed"] = True
    payload["elapsed_s"] = round(result.elapsed_s, 2)
    payload["error_code"] = None
    payload["error"] = None
    payload["preview"] = _preview(result.transcript.segments)
    payload["language"] = result.transcript.language
    payload["source"] = f"{result.transcript.source.value} via {result.transcript.provider}"
    payload["cost_usd"] = round(result.cost_usd, 6)
    return payload


def _yn(value: bool) -> str:
    return "yes" if value else "no"


def write_comparison(rows: list[dict]) -> None:
    lines = [
        "# YouSumm vs our pipeline",
        "",
        "YouSumm numbers are the hand-recorded app results. Our numbers are from",
        "this run of `scripts/compare_yousumm_samples.py`.",
        "",
        "| Sample | YouSumm processed | YouSumm time | YouSumm language | YouSumm error | Ours processed | Ours time | Ours language | Ours source / error |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        ys = row["yousumm"]
        ours = row["ours"]
        ours_detail = ours.get("source") or ours.get("error") or "-"
        lines.append(
            "| {label} | {yp} | {yt} | {yl} | {ye} | {op} | {ot:.2f}s | {ol} | {od} |".format(
                label=row["label"],
                yp=_yn(ys["processed"]),
                yt=ys["time"],
                yl=ys["languages"] or "-",
                ye=ys["error"] or "-",
                op=_yn(ours["processed"]),
                ot=ours["elapsed_s"],
                ol=ours.get("language") or "-",
                od=str(ours_detail).replace("|", "/"),
            )
        )

    lines += ["", "## Per-sample detail", ""]
    for row in rows:
        ys = row["yousumm"]
        ours = row["ours"]
        lines += [
            f"### {row['label']}",
            "",
            f"- URL: {row['url']}",
            f"- Requested language: `{row['lang']}`",
            "",
            "**YouSumm**",
            "",
            f"- time: {ys['time']}",
            f"- processed: {_yn(ys['processed'])}",
            f"- languages: {ys['languages'] or '-'}",
            f"- error: {ys['error'] or '-'}",
            "",
            "**Ours**",
            "",
            f"- time: {ours['elapsed_s']:.2f}s",
            f"- processed: {_yn(ours['processed'])}",
            f"- language: {ours.get('language') or '-'}",
            f"- source: {ours.get('source') or '-'}",
            f"- cost: ${ours.get('cost_usd', 0):.5f}",
            f"- error: {ours.get('error') or '-'}",
            "",
        ]
        if ours.get("preview"):
            lines.append("Transcript preview:")
            lines.append("")
            lines.extend(f"    {line}" for line in ours["preview"])
            lines.append("")
        if ours.get("attempts"):
            lines.append("Fallback chain:")
            lines.append("")
            for attempt in ours["attempts"]:
                lines.append(
                    f"- {attempt['source']}: {attempt['outcome']}"
                    f" ({attempt.get('detail') or attempt.get('error_code') or ''})"
                )
            lines.append("")

    (OUTPUT / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "yousumm").mkdir(exist_ok=True)
    (OUTPUT / "ours").mkdir(exist_ok=True)

    yousumm_dump = []
    rows = []

    for sample in SAMPLES:
        print(f"Running {sample['id']} ({sample['label']})...", flush=True)
        yousumm_dump.append(
            {
                "id": sample["id"],
                "label": sample["label"],
                "url": sample["url"],
                **sample["yousumm"],
            }
        )
        (OUTPUT / "yousumm" / f"{sample['id']}.json").write_text(
            json.dumps(
                {
                    "id": sample["id"],
                    "label": sample["label"],
                    "url": sample["url"],
                    **sample["yousumm"],
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        ours = run_ours(sample)
        ours["run_at"] = datetime.now().astimezone().isoformat(timespec="seconds")

        out_path = OUTPUT / "ours" / f"{sample['id']}.json"
        previous = _load_previous(out_path)
        status = "ok" if ours["processed"] else ours.get("error_code")

        if previous is not None and _result_rank(previous) > _result_rank(ours):
            # Keep the better earlier result and say so, rather than silently
            # replacing evidence with "YouTube blocked us".
            print(
                f"  -> {status} in {ours['elapsed_s']:.2f}s"
                f"  (keeping better result from {previous.get('run_at', 'an earlier run')})",
                flush=True,
            )
            ours = previous
        else:
            out_path.write_text(
                json.dumps(ours, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            print(f"  -> {status} in {ours['elapsed_s']:.2f}s", flush=True)

        rows.append({**sample, "ours": ours})

    (OUTPUT / "yousumm.json").write_text(
        json.dumps(yousumm_dump, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    write_comparison(rows)
    (OUTPUT / "README.md").write_text(
        "\n".join(
            [
                "# Sample comparison output",
                "",
                "- `yousumm/` and `yousumm.json`: hand-recorded YouSumm app results",
                "- `ours/`: our pipeline result for the same video",
                "- `comparison.md`: side-by-side table and per-sample detail",
                "",
                "Re-run with `make compare`.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(f"Wrote {OUTPUT / 'comparison.md'}")


if __name__ == "__main__":
    main()
