"""Tell a Markdown page's prose from its code, so a link is rewritten only where it is one."""
from __future__ import annotations

import re
from collections.abc import Callable

# A run of backticks closes only on a run of the same length; an escaped one opens nothing.
CODE_SPAN = re.compile(r"(?<![\\`])(?:\\\\)*(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
# A line that starts a block of its own, so a stray backtick above it cannot reach its links.
BLOCK_START = re.compile(r"\s*(?:[-*+]\s|\d+[.)]\s|#{1,6}\s|\|)")
# A line whose indented continuation is its own prose: list item, admonition, tab, note, definition.
_CONTAINER = re.compile(r"\s*(?:[-*+]\s|\d+[.)]\s|(?:!!!|\?\?\?\+?|===[!+]?)\s+\S|\[\^[^\]]+\]:|:\s)")
# A heading or a rule: an indented line right below it is already code.
_CLOSES_BLOCK = re.compile(r" {0,3}(?:#{1,6}.*|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|(?:-[ \t]*){3,})\s*$")
_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)\s*$")
_QUOTE = re.compile(r"(?: {0,3}> ?)*")
_FENCE = re.compile(r"\s*(`{3,}(?!.*`)|~{3,})")
_QUOTED_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})[^`]*$")
_LISTED_FENCE = re.compile(r"(\s*)(?:(?:[-*+]|\d+[.)])\s+)+(`{3,})[^`]*$")
_PRE = re.compile(r" {0,3}(?:<(?:div|section|article|aside|main|header|footer|nav|figure|details|"
                  r"blockquote|center)\b[^<>]*>\s*)*<pre\b", re.IGNORECASE)
_PRE_END = re.compile(r"</pre\s*>", re.IGNORECASE)
_ESCAPED = re.compile(r"\\[\\\[\]]")


def mask_code(block: str) -> str:
    """``block`` at the same length, its code spans and escaped brackets blanked out."""
    masked = CODE_SPAN.sub(lambda span: "\0" * len(span.group()), block)
    return _ESCAPED.sub("\0\0", masked)


def opens_label(text: str, close: int) -> bool:
    """Whether the bracket at ``close`` has an opening one, so that ``](`` really ends a label."""
    depth = 0
    for char in reversed(text[:close]):
        if char == "]":
            depth += 1
        elif char == "[":
            if not depth:
                return True
            depth -= 1
    return False


def _nested_fence_end(lines: list[str], start: int) -> int:
    """The closing line of a fence opened inside a quote or on a list marker, or -1.

    Without a closing line it is no fence, so it can never hide the links of the rest of the page.
    """
    depth, indent = _QUOTE.match(lines[start]).group().count(">"), -1
    rest = lines[start][_QUOTE.match(lines[start]).end():]
    opening = _LISTED_FENCE.match(rest)
    if opening:
        indent = len(opening.group(1))
    elif not depth or not (opening := _QUOTED_FENCE.match(rest)):
        return -1
    run = opening.group(opening.lastindex)
    for at in range(start + 1, len(lines)):
        quote = _QUOTE.match(lines[at])
        rest = lines[at][quote.end():]
        if quote.group().count(">") < depth:
            return -1
        if rest.strip() and len(rest) - len(rest.lstrip()) <= indent:
            return -1
        if len(rest.strip()) >= len(run) and not rest.strip().strip(run[0]):
            return at
    return -1


def rewrite_prose(text: str, rewrite: Callable[[str], str]) -> str:
    """``text`` with each block of prose passed through ``rewrite``; code stays as written.

    A code span stays inside its block: ``mask_code`` hides it. Indented code starts after a
    blank line, a heading or a rule, four columns past the content of the containers still open
    above it; a quote counts its columns, and its containers, from its own marker.
    """
    output: list[str] = []
    block: list[str] = []
    fenced: str | None = None
    containers: list[list[int]] = [[]]
    after_break, indented, code = True, False, False
    title = False  # the line above began its paragraph, so an underline makes it a heading
    nested_end = -1

    def flush() -> None:
        prose = "".join(block)
        output.append(prose if code else rewrite(prose))
        block.clear()

    def leave(line: str) -> None:
        """Close the containers that a quote, a fence or a ``<pre>`` starting here is outside of."""
        margin = len(line) - len(line.lstrip())
        containers[0] = [column for column in containers[0] if column < margin]

    lines = text.splitlines(keepends=True)
    at = -1
    while (at := at + 1) < len(lines):
        line = lines[at]
        if fenced is None and at > nested_end:
            pre = _PRE.match(line)
            if pre:
                last, end = at, _PRE_END.search(line, pre.end())
                while not end and (last := last + 1) < len(lines):
                    end = _PRE_END.search(lines[last])
                flush()
                leave(line)
                del containers[1:]
                after_break = indented = code = False
                output += lines[at:last]
                at = last - 1
                if end:
                    # What follows the closing tag on its line is prose again.
                    output.append(lines[last][:end.end()])
                    lines[last] = lines[last][end.end():]
                continue
            nested_end = max(nested_end, _nested_fence_end(lines, at))
        fence = at > nested_end and _FENCE.match(line)
        if fence and fenced and (not fence.group(1).startswith(fenced) or line[fence.end():].strip()):
            fence = None  # a shorter run, another marker or an info string is the fence's content
        if fence:
            flush()
            leave(line)
            del containers[1:]
            fenced = None if fenced else fence.group(1)
            output.append(line)
            after_break = indented = code = False
            continue
        if fenced is not None:
            output.append(line)
            continue
        quote = _QUOTE.match(line)
        rest = line[quote.end():]
        blank = not rest.strip()
        if quote.group().strip():
            leave(line)
        if not line.strip() or BLOCK_START.match(line):
            flush()
        if not blank:
            closes = _CLOSES_BLOCK.match(rest) or title and _UNDERLINE.match(rest)
            container = not closes and _CONTAINER.match(rest)
            depth = quote.group().count(">")
            after_break = after_break or depth >= len(containers)
            if not (after_break or indented or container or closes):
                depth = len(containers) - 1  # the paragraph goes on, with or without its ``>``
            containers = containers[:depth + 1] + [[] for _ in range(depth + 1 - len(containers))]
            columns = rest.expandtabs(4)
            indent = len(columns) - len(columns.lstrip())
            title = after_break
            if after_break or indented or container or closes:
                outer = [column for column in containers[depth] if column < indent]
                indented = (after_break or indented) and indent >= 4 * (len(outer) + 1)
                if not indented:
                    containers[depth] = outer + [indent] if container else outer
            if code != (indented or at <= nested_end):
                flush()
                code = not code
            opens = container and rest.lstrip().startswith(("!!!", "???", "==="))
            after_break = bool(closes or opens) and not indented
        else:
            after_break = True
        if at == nested_end:
            after_break = indented = False
        block.append(line)
    flush()
    return "".join(output)
