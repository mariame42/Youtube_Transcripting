"""Save each analysis as one JSON file so it can be reopened later."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

RESULTS_DIR = Path(__file__).with_name("results")

#: Ids become file names and arrive from the browser, so only this shape is
#: accepted -- nothing that could walk out of the results folder.
_ID = re.compile(r"^[A-Za-z0-9_-]{11}-\d{8}-\d{6}$")


def save(report: dict, directory: Path | None = None) -> str:
    folder = directory or RESULTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    report_id = f"{report['video_id']}-{stamp}"
    report["id"] = report_id
    (folder / f"{report_id}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return report_id


def list_reports(directory: Path | None = None) -> list[dict]:
    """Newest first, with just enough to pick one from a list."""
    folder = directory or RESULTS_DIR
    if not folder.exists():
        return []
    items = []
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        items.append(
            {
                "id": path.stem,
                "url": report.get("url"),
                "lang": report.get("lang"),
                "started_at": report.get("started_at"),
                "best_method": report.get("best_method"),
                "best_model": (report.get("summary_ranking") or {}).get("best"),
                "cost_usd": report.get("cost_usd"),
            }
        )
    return items


def load(report_id: str, directory: Path | None = None) -> dict | None:
    if not _ID.match(report_id):
        return None
    path = (directory or RESULTS_DIR) / f"{report_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
