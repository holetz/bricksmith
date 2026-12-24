"""JSON with comments and trailing commas, as VS Code and OpenCode read their settings files.

The reader is shared by the deploy (`opencode.json`, and the `.vscode/settings.json` report) and by
the workspace report, so it lives in `common` rather than in either caller.
"""
from __future__ import annotations

import json


def _pieces(text: str):
    """`text` without its comments: each string whole, every other character alone."""
    index, size = 0, len(text)
    while index < size:
        char = text[index]
        if char == '"':
            end = index + 1
            while end < size and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            yield text[index:end + 1]
            index = end + 1
        elif text.startswith("//", index):
            while index < size and text[index] not in "\r\n":
                index += 1
        elif text.startswith("/*", index):
            close = text.find("*/", index + 2)
            index = size if close < 0 else close + 2
        else:
            yield char
            index += 1


def jsonc_significant(text: str) -> list[str]:
    """What `text` says once comments and the whitespace outside strings are left out."""
    return [piece for piece in _pieces(text) if not piece.isspace()]


def jsonc_loads(text: str, **options):
    """JSON with `//` and `/* */` comments and trailing commas, as both clients write it. A comma
    inside a string is never taken for a trailing one."""
    out, comma = [], None
    for piece in _pieces(text):
        if comma is not None and piece in ("}", "]"):
            out[comma] = ""
        if not piece.isspace():
            comma = len(out) if piece == "," else None
        out.append(piece)
    return json.loads("".join(out), **options)
