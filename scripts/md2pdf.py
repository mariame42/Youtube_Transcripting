"""Render a Markdown document to a print-ready A4 PDF.

Used for the architecture document, which lives in the repository as Markdown
(reviewable, diffable, links into the code) and is exported to PDF as the
standalone submission copy. Re-run after every edit, or the two disagree:

    uv run --with markdown --with weasyprint python scripts/md2pdf.py \
        docs/ARCHITECTURE.md docs/ARCHITECTURE.pdf

``markdown`` and ``weasyprint`` are pulled in per-invocation with ``--with``
rather than added to the project dependencies: they are needed to produce a
deliverable, never to run the pipeline, and belong nowhere near the runtime
install.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import markdown
from weasyprint import HTML

#: Repo-relative links are dead in a standalone PDF, so the link is reduced to
#: its text as a code span -- a reference to `pricing.py` still reads correctly.
RELATIVE_LINK = re.compile(r"\[([^\]]+)\]\((?!https?:)[^)]+\)")

#: Tuned so the deployment diagram fits one column width: at a larger size it
#: cannot be broken across pages and pushes a near-empty page ahead of itself.
STYLESHEET = """
@page { size: A4; margin: 12mm 13mm 11mm; @bottom-center {
  content: counter(page) " / " counter(pages);
  font: 7.5pt "DejaVu Sans"; color: #777; } }
body { font: 9pt/1.33 "DejaVu Sans"; color: #1a1a1a; }
h1 { font-size: 15pt; margin: 0 0 1.5mm; }
h2 { font-size: 11pt; margin: 3.5mm 0 1.5mm; padding-top: 1.5mm;
     border-top: 0.6pt solid #ccc; break-after: avoid; }
h3 { font-size: 9.5pt; margin: 2.5mm 0 1mm; break-after: avoid; }
p { margin: 0 0 1.6mm; text-align: justify; }
hr { display: none; }
/* Tables break across pages rather than being kept whole: a table taller than
   one page cannot be kept whole anyway, and trying leaves an empty page ahead
   of it and an orphan row behind. Rows stay intact and the header repeats. */
table { border-collapse: collapse; width: 100%; font-size: 7.7pt;
        margin: 1.5mm 0 2.5mm; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th, td { border: 0.5pt solid #bbb; padding: 0.8mm 1.3mm;
         text-align: left; vertical-align: top; }
th { background: #f0f0f0; font-weight: bold; }
code { font-family: "DejaVu Sans Mono"; font-size: 0.86em; }
pre { font-family: "DejaVu Sans Mono"; font-size: 5.3pt; line-height: 1.18;
      background: #fafafa; border: 0.5pt solid #ddd; padding: 1.5mm;
      break-inside: avoid; white-space: pre; }
strong { font-weight: bold; }
ul, ol { margin: 0 0 1.6mm; padding-left: 5mm; }
li { margin-bottom: 0.7mm; }
"""


def render(src: str, dest: str) -> None:
    """Convert the Markdown file at ``src`` into a PDF at ``dest``."""
    text = RELATIVE_LINK.sub(r"`\1`", Path(src).read_text(encoding="utf-8"))
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "attr_list"])
    document = (
        f"<html><head><meta charset='utf-8'><style>{STYLESHEET}</style></head>"
        f"<body>{body}</body></html>"
    )
    HTML(string=document).write_pdf(dest)


def main() -> int:
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} <source.md> <dest.pdf>", file=sys.stderr)
        return 2
    src, dest = sys.argv[1], sys.argv[2]
    render(src, dest)
    print(f"Wrote {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
