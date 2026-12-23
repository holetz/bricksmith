"""Tool citations rendered for the target's MCP mount.

A body cites a verb as `<pillar>_<class>(verb="<v>", k=v, …)`, written for the whole server. A target
whose `shared.mcp.mount` leaves the pillar out publishes no such tool, so the call would fail and
the model would only then fall back to the CLI. `rewrite` turns each such citation into the `cq`
line the parser of that very verb accepts, so the installed text never names a tool the session
lacks. The argument mapping is read from `build_parser()` through the catalog (`catalog.resolve`
and `catalog._arguments`, the walk that generates the tool's `inputSchema`), never from a table.

What has no rewrite (an unknown verb, an argument with no flag, `verb="help"`, a call that never
closes) is left as written and listed by `unrewritable`, which the components lint reports.
"""
from __future__ import annotations

import argparse
import re

from quenching.deploy import translate
from quenching.mcp import catalog, grouped

CALL_LINES = 40
SAFE = re.compile(r"[\w./:@%+=,~-]+|<[\w.-]+>")
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


class Bare(str):
    """A value written without quotes (`<id>`, `$X`, a number): a placeholder kept as typed."""


def _hidden_re(mount: frozenset[str]) -> re.Pattern | None:
    pillars = sorted(({row.pillar for row in catalog.CATALOG.values()} | {"specs"}) - set(mount))
    if not pillars:
        return None
    return re.compile(r"(?<![\w.])((?:%s)_(?:read|write|external))\(" % "|".join(pillars))


def _close(text: str, start: int) -> int | None:
    """Index of the `)` closing the call whose text after `(` begins at `start`, or None."""
    depth, quote, i = 0, "", start
    limit = start
    for _ in range(CALL_LINES):
        nxt = text.find("\n", limit)
        if nxt < 0:
            limit = len(text)
            break
        limit = nxt + 1
    limit = min(limit, len(text))
    while i < limit:
        char = text[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = ""
        elif char == '"' or char == "'" and text[:i].rstrip()[-1:] in tuple("=,:([{"):
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return i if char == ")" else None
            depth -= 1
        i += 1
    return None


def _split(body: str) -> list[str]:
    parts, depth, quote, start, i = [], 0, "", 0, 0
    while i < len(body):
        char = body[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = ""
        elif char == '"' or char == "'" and body[:i].rstrip()[-1:] in tuple("=,:([{"):
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:i])
            start = i + 1
        i += 1
    parts.append(body[start:])
    return [part.strip() for part in parts if part.strip()]


def _value(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1].replace("\\" + text[0], text[0]).replace("\\\\", "\\")
    if text == "true":
        return True
    if text == "false":
        return False
    if NUMBER.fullmatch(text):
        return Bare(text)
    if text.startswith("[") and text.endswith("]"):
        return [_value(item) for item in _split(text[1:-1])]
    return Bare(text)


def _token(value) -> str:
    if isinstance(value, Bare):
        return f'"{value}"' if re.search(r"\s", value) else str(value)
    text = str(value)
    if SAFE.fullmatch(text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _flag(action: argparse.Action) -> str:
    return next((f for f in action.option_strings if f.startswith("--")), action.option_strings[0])


def _row(name: str):
    row = catalog.CATALOG.get(name)
    if row is not None:
        return row
    from quenching.specs import mcp as specs_mcp
    path = specs_mcp.COVERS.get(name)
    return catalog.Row("specs", tuple(path), "read") if path else None


def render(group: str, body: str, launcher: str) -> tuple[str | None, str]:
    """`(cli line, "")` for one citation, or `(None, why)` when it has no rewrite."""
    items = _split(body)
    verb = None
    named: list[tuple[str, object]] = []
    more = False
    for item in items:
        key, sep, raw = item.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[a-z_][a-z0-9_]*", key):
            if item in ("…", "..."):
                more = True
                continue
            return None, f"argument `{item}` is not `name=value`"
        if key == "verb" and verb is None:
            verb = _value(raw)
            continue
        named.append((key, _value(raw)))
    if not isinstance(verb, str) or verb == grouped.HELP:
        return None, "names no verb that has a CLI line"
    name = grouped.logical(group, verb)
    row = name and _row(name)
    if not row:
        return None, f"`{verb}` is no verb of `{group}`"
    try:
        resolved = catalog.resolve(row)
        actions = {a.dest: a for a in catalog._arguments(resolved)}
        takes_root = catalog.router().PILLARS[row.pillar].takes_root
    except Exception as exc:  # a pillar that does not build is the lint's to report
        return None, f"`{row.pillar}` has no parser here ({type(exc).__name__})"
    head: list[str] = []
    options: list[str] = []
    positionals: dict[str, list[str]] = {}
    for key, value in named:
        if key == "root":
            if takes_root and row.pillar not in catalog.ROOT_BY_CWD:
                head = ["--root", _token(value)]
            continue
        action = actions.get(key)
        if action is None:
            return None, f"argument `{key}` has no flag on `cq {row.pillar} {' '.join(row.path)}`"
        if not action.option_strings:
            positionals[key] = ([_token(v) for v in value] if isinstance(value, list)
                                else [_token(value)])
        elif isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
            if value is True or isinstance(value, Bare):
                options.append(_flag(action))
        elif isinstance(value, list):
            if isinstance(action, argparse._AppendAction):
                for one in value:
                    options += [_flag(action), _token(one)]
            else:
                options += [_flag(action), *(_token(one) for one in value)]
        else:
            options += [_flag(action), _token(value)]
    ordered: list[str] = []
    for dest, action in actions.items():
        if action.option_strings:
            continue
        if dest in positionals:
            ordered += positionals[dest]
    line = " ".join([launcher, *head, row.pillar, *row.path, *options, *ordered, *(["…"] if more else [])])
    return line, ""


def scan(text: str, mount: frozenset[str], launcher: str = translate.CQ):
    """Every citation of a pillar outside `mount`: `(start, end, cli line | None, why)`. A
    citation starting on a line a `cli: <reason>` marker covers is the author's, written to show
    the form (the fallback mapping itself), and is neither rewritten nor listed."""
    pattern = _hidden_re(mount)
    if pattern is None:
        return
    from quenching.components.mcp_citations import exempt_lines
    skip = exempt_lines(text.splitlines()) if "cli:" in text else set()
    position = 0
    while True:
        match = pattern.search(text, position)
        if match is None:
            return
        if text.count("\n", 0, match.start()) in skip:
            position = match.end()
            continue
        close = _close(text, match.end())
        if close is None:
            yield match.start(), match.end(), None, f"`{match.group(1)}(` never closes"
            position = match.end()
            continue
        line, why = render(match.group(1), text[match.end():close], launcher)
        yield match.start(), close + 1, line, why
        position = close + 1


def rewrite(text: str, mount: frozenset[str] | None, launcher: str = translate.CQ) -> str:
    """`text` with each citation of a hidden pillar replaced by its CLI line. No mount (`all`), or
    nothing to rewrite, returns the very same text."""
    if mount is None:
        return text
    out, last = [], 0
    for start, end, line, _why in scan(text, mount, launcher):
        if line is None:
            continue
        out.append(text[last:start])
        out.append(line)
        last = end
    if not out:
        return text
    out.append(text[last:])
    return "".join(out)


def unrewritable(text: str, mount: frozenset[str] | None) -> list[tuple[int, str, str]]:
    """`(line, citation head, why)` for each hidden-pillar citation `rewrite` cannot render."""
    if mount is None:
        return []
    return [(text.count("\n", 0, start) + 1, text[start:end].split("(")[0], why)
            for start, end, line, why in scan(text, mount) if line is None]
