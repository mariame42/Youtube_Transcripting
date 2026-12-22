"""Display-only text shaping for right-to-left scripts.

Arabic is cursive: every letter has up to four contextual forms (isolated,
initial, medial, final), and choosing between them is the job of a *shaping*
engine, which then has to be combined with the Unicode bidirectional algorithm
to lay the line out right-to-left. Browsers, VS Code and most GUI editors do
both. Most terminal emulators do neither, so correct Arabic prints as a row of
disconnected isolated letters in left-to-right order -- which reads exactly like
"the transcript came out letter by letter" even though the underlying string is
perfect.

**This module never touches stored data.** Reshaping converts logical-order
Unicode into presentation forms (U+FE70-U+FEFF), and writing those to a
transcript would be a genuine corruption:

* search and ``str.find`` stop matching, because "ع" in the text is no longer
  the same codepoint as "ع" typed into a search box;
* copy-paste out of the file yields text other tools cannot read;
* the summary and translation stages would be fed mangled input, which is a
  quiet accuracy loss rather than a visible error;
* it bakes one particular line's layout into the data, so re-wrapping is lost.

So shaping happens at the moment of printing to a terminal and nowhere else.
JSON output, the library API and anything a downstream stage consumes stay in
logical order.
"""

from __future__ import annotations

import re

#: Arabic, Arabic Supplement/Extended, and the presentation-form blocks.
_RTL = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")


def contains_rtl(text: str) -> bool:
    """Whether ``text`` contains any Arabic-script characters."""
    return bool(_RTL.search(text))


def shaping_available() -> bool:
    """Whether the optional shaping dependencies are installed."""
    try:
        import arabic_reshaper  # noqa: F401
        from bidi.algorithm import get_display  # noqa: F401
    except ImportError:
        return False
    return True


def shape_for_terminal(text: str) -> str:
    """Return ``text`` shaped and bidi-ordered for a non-shaping terminal.

    Returns the input unchanged when it contains no Arabic, so this is safe to
    apply line-by-line to mixed transcripts. Returns the input unchanged if the
    optional dependencies are missing -- the caller is expected to have warned
    already, and silently printing nothing would be worse than printing
    unshaped text.
    """
    if not contains_rtl(text):
        return text
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
    except ImportError:
        return text
    return get_display(arabic_reshaper.reshape(text))


INSTALL_HINT = (
    "Arabic shaping needs the optional display extras:\n"
    "    uv sync --extra arabic-display\n"
    "Alternatively, write JSON with --json and open it in a browser or editor, "
    "which shape Arabic correctly without any of this."
)
