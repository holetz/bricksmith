"""A merge written back over the user's own text: only what changed is new, the rest stays byte for byte.

Pure, standard library only and with no import from `quenching`: the deploy also embeds this source
in the per-user bootstrap, which runs alone. A merge decides the document; these functions decide
the text. An untouched line keeps its indentation and its own line ending, and a new one takes the
file's predominant ending.
"""
import difflib
import json
import re

_BREAK = re.compile(r"\r?\n")


def eol_of(text: str) -> str:
    """The predominant line ending, LF on a tie or in a file with no line break."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def keep_lines(original: str, merged: str) -> str:
    """`merged` (LF) with each line `original` already had written exactly as it was there."""
    if not original:
        return merged
    eol = eol_of(original)
    had = original.split("\n")
    old = [line.removesuffix("\r") for line in had[:-1]] + [had[-1]] * bool(had[-1])
    new = merged.removesuffix("\n").split("\n") if merged else []
    out = [line + eol for line in new]
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for start, at, size in matcher.get_matching_blocks():
        for step in range(size):
            unended = start + step == len(had) - 1
            if not unended or at + step == len(new) - 1:
                out[at + step] = had[start + step] + ("" if unended else "\n")
    return "".join(out)


def _canon(value, ordered: str = "") -> str:
    """`value` as text to compare: the order of the keys counts only under a key named `ordered`."""
    def sort(item, kept: bool):
        if isinstance(item, dict):
            keys = item if kept else sorted(item)
            return {key: sort(item[key], kept or key == ordered) for key in keys}
        return [sort(each, kept) for each in item] if isinstance(item, list) else item
    return json.dumps(sort(value, False) if ordered else value, sort_keys=not ordered)


class _Node:
    """One JSON value of the text: its span and, in an object or array, each member as
    `(key or None, start, node)`."""

    def __init__(self, text: str, start: int):
        self.start, self.members = start, []
        self.opener = text[start] if text[start] in "{[" else ""
        if not self.opener:
            self.value, self.end = json.JSONDecoder().raw_decode(text, start)
            return
        at = _skip(text, start + 1)
        while text[at] not in "}]":
            begin, key = at, None
            if self.opener == "{":
                key, at = json.JSONDecoder().raw_decode(text, at)
                at = _skip(text, _skip(text, at) + 1)
            node = _Node(text, at)
            self.members.append((key, begin, node))
            at = _skip(text, node.end)
            if text[at] == ",":
                at = _skip(text, at + 1)
        self.end = at + 1
        self.value = ({key: node.value for key, _begin, node in self.members}
                      if self.opener == "{" else [node.value for _key, _begin, node in self.members])


def _skip(text: str, at: int) -> int:
    while at < len(text) and text[at] in " \t\r\n":
        at += 1
    return at


class _Writer:
    def __init__(self, text: str, root: _Node, ordered: str):
        self.text, self.eol, self.ordered = text, eol_of(text), ordered
        first = text[root.start + 1:root.members[0][1]] if root.members else ""
        self.unit = (first.rpartition("\n")[2] if "\n" in first else "") or "  "

    def fresh(self, value, base: str, inline: bool) -> str:
        if inline:
            return json.dumps(value, ensure_ascii=False)
        return json.dumps(value, indent=self.unit, ensure_ascii=False).replace("\n", self.eol + base)

    def value(self, node: _Node, new, base: str, inline: bool, kept: bool = False) -> str:
        """`node` as written when it already holds `new`, else the smallest rewrite of it."""
        same = (json.dumps(node.value) == json.dumps(new) if kept
                else _canon(node.value, self.ordered) == _canon(new, self.ordered))
        if same:
            return self.text[node.start:node.end]
        if not node.members or type(node.value) is not type(new):
            return self.fresh(new, base, inline)
        return self.container(node, new, base, kept)

    def container(self, node: _Node, new, base: str, kept: bool) -> str:
        text, members = self.text, node.members
        # What stands before each member, its comma included; a container written on one line gets
        # its new members on that line.
        gaps, previous = [], node.start + 1
        for _key, begin, child in members:
            gaps.append(text[previous:begin])
            previous = child.end
        tail = text[members[-1][2].end:node.end - 1]
        broken = [gap for gap in gaps if "\n" in gap]
        inline = not broken
        inner = base if inline else broken[-1].rpartition("\n")[2].partition(",")[0]
        usual = ", " if inline else "," + self.eol + inner
        plan = self.object_plan(node, new, kept) if isinstance(new, dict) else self.array_plan(node, new)
        # A line break belongs to the member whose line it ends: it stays with that member when
        # what follows it changes, so in a mixed file no line of the user's takes another's ending.
        after = [*gaps[1:], tail]
        parts, ending = [], self.eol
        for index, key, wanted in plan:
            if index is None:
                body = self.fresh(wanted, inner, inline)
                body = body if key is None else f"{json.dumps(key, ensure_ascii=False)}: {body}"
            else:
                _key, begin, child = members[index]
                body = text[begin:child.start] + self.value(
                    child, wanted, inner, inline, kept or key == self.ordered)
            parts.append((_BREAK.sub(ending, gaps[index] if index else usual, count=1) if parts
                          else gaps[0]) + body)
            found = _BREAK.search(after[index]) if index is not None else None
            ending = found.group() if found else self.eol
        return (node.opener + ("".join(parts) + _BREAK.sub(ending, tail, count=1) if parts else "")
                + text[node.end - 1])

    @staticmethod
    def object_plan(node: _Node, new: dict, ordered: bool) -> list[tuple]:
        """The members to write, in the file's order, then the added ones: `(index, key, value)`.
        A repeated key keeps its earlier spellings, which the reader ignores. `ordered` follows the
        order of `new` instead."""
        last = {key: index for index, (key, _begin, _child) in enumerate(node.members)}
        if ordered:
            return [(last.get(key), key, value) for key, value in new.items()]
        kept = [(index, key, new[key] if last[key] == index else child.value)
                for index, (key, _begin, child) in enumerate(node.members) if key in new]
        return kept + [(None, key, value) for key, value in new.items() if key not in last]

    @staticmethod
    def array_plan(node: _Node, new: list) -> list[tuple]:
        old = [_canon(child.value) for _key, _begin, child in node.members]
        wanted = [_canon(value) for value in new]
        plan: list[tuple] = []
        matcher = difflib.SequenceMatcher(None, old, wanted, autojunk=False)
        for _tag, start, stop, at, until in matcher.get_opcodes():
            plan += [(start + step if start + step < stop else None, None, new[at + step])
                     for step in range(until - at)]
        return plan


def keep_json(original: str, merged: str, ordered: str = "") -> str:
    """`original` edited to hold the document `merged` holds. The order of the keys is no change,
    so an entry already in the file stays where the user has it, except under a key named
    `ordered`, where the reader gives the order a meaning."""
    if not original.strip():
        return merged.replace("\n", eol_of(original))
    wanted = json.loads(merged)
    root = _Node(original, _skip(original, 0))
    result = (original[:root.start] + _Writer(original, root, ordered).value(root, wanted, "", False)
              + original[root.end:])
    # The edit is read back: a text that does not hold the merge is never written.
    if _canon(json.loads(result), ordered) != _canon(wanted, ordered):
        return merged.replace("\n", eol_of(original))
    return result
