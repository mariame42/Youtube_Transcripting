"""Read a JSON object that is still being written.

A streamed summary arrives as JSON text a few characters at a time. To show it
while it grows, each prefix is closed off into valid JSON and parsed: an open
string is ended where it stops, open arrays and objects are closed, and
anything that cannot be finished (a half-written key, a bare ``tru``) is cut
back to the last complete value.

List items are treated differently from text. A summary paragraph that stops
mid-sentence still reads fine, but a key point whose timestamp has not arrived
yet, or a question without its answer, would show the reader something that
is not a point yet. So by default an item inside a list only appears once its
closing brace has arrived.
"""

from __future__ import annotations

import json

_CLOSERS = {"{": "}", "[": "]"}


def parse_partial(text: str, whole_items: bool = True) -> dict:
    """Best-effort parse of a JSON object prefix. ``{}`` if nothing usable yet."""
    start = text.find("{")
    if start < 0:
        return {}
    body = text[start:]

    stack: list[tuple[str, int]] = []
    in_string = escaped = False
    safe_cut: tuple[int, str] | None = None

    for i, char in enumerate(body):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in _CLOSERS:
            stack.append((char, i))
            safe_cut = (i + 1, _close(stack))
        elif char in "}]":
            if stack:
                stack.pop()
            if not stack:
                return _load(body[: i + 1])
            safe_cut = (i + 1, _close(stack))
        elif char == ",":
            safe_cut = (i, _close(stack))

    if whole_items:
        for depth in range(1, len(stack)):
            opener, position = stack[depth]
            if opener == "{" and stack[depth - 1][0] == "[":
                prefix = body[:position].rstrip().rstrip(",")
                return _load(prefix + _close(stack[:depth]))

    candidate = body + ('"' if in_string else "") + _close(stack)
    parsed = _load(candidate)
    if parsed or safe_cut is None:
        return parsed
    cut, closers = safe_cut
    return _load(body[:cut] + closers)


def _close(stack: list[tuple[str, int]]) -> str:
    return "".join(_CLOSERS[opener] for opener, _ in reversed(stack))


def _load(candidate: str) -> dict:
    try:
        value = json.loads(candidate)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
