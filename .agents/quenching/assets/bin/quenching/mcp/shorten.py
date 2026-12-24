"""Shorter MCP answers for the reads that pass 10 thousand characters (spec 2766).

It lives on the MCP surface only: the verbs, the CLI and its `--json` answer as before. Every cut
says so (`truncated`, the original size, what left). `rest` lists the calls that return what was
left out, each sized to fit one answer under `server.MAX_CHARS`; what alone passes that ceiling is
listed in `unreadable` with the CLI command that reads it, since no MCP call reads part of it.
Where an answer's own commit headers and calls would pass the ceiling (a release-sized range),
it carries the headers that fit and the CLI command for the whole.
Running the calls costs more than one whole read, so a reader that needs a part asks for it.
"""
from __future__ import annotations

import json
import os
import re
import shlex

from quenching.mcp import server
from quenching.specs.parse.sections import OMITTED_NOTICE, canonical_headings, section_spans
from quenching.specs.parse.text import body_after_frontmatter, split_lines

DOC_LIMIT = 10_000
# A reviewer reads a whole diff, so only the outliers are cut.
DIFF_LIMIT = 20_000
# What the content of one call may weigh, JSON-encoded, its envelope aside.
ROOM = server.MAX_CHARS - 1_000
# The sections a build rarely reads, in the order they leave a document above the limit. The others
# leave only when the answer would not fit under the ceiling.
DROPPABLE = ("Handoff", "Outcome", "Discoveries", "Alternatives Considered", "Risks",
             "Out of Scope", "Impact", "Open Decisions")

# Column 0 only: git indents a commit message and prefixes every line of a hunk.
_COMMIT = re.compile(r"(?m)^(?=commit [0-9a-f]{40,64}(?: \(.*\))?$)")
_SHA = re.compile(r"(?m)^commit ([0-9a-f]{40,64})")
_DIFF = re.compile(r"(?m)^(?=diff --(?:git|cc|combined) )")
_STAT = re.compile(r"(?m)^ (?! ).*\n")
# Lines only an unsplit header or submodule log puts at column 0 of a patch.
_STRAY = re.compile(r"(?m)^(?:commit [0-9a-f]|Submodule )")


def _call(tool: str, verb: str, **args) -> str:
    said = "".join(f", {key}={json.dumps(value, ensure_ascii=False)}"
                   for key, value in args.items() if value is not None)
    return f'{tool}(verb="{verb}"{said})'


def _cli(root: str | None, *words: str) -> str:
    where = ["--root", root] if root else []
    return shlex.join(["cq", *words, *where])


def _weight(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False)) - 2


def _fits(payload: dict) -> bool:
    return len(server.dump(payload)) <= server.MAX_CHARS


def _batches(items: list, weight, room: int) -> list[list]:
    """`items` in order, in as few runs as fit `room` each."""
    out, used = [], room + 1
    for item in items:
        size = weight(item)
        if used + size > room:
            out.append([])
            used = 0
        out[-1].append(item)
        used += size
    return out


def one_section(payload: dict) -> dict:
    """A read of one heading carries its body flat and again in `sections`: keep the list, the
    shape every read answers in."""
    if "body" in payload and len(payload.get("sections") or ()) == 1:
        return {k: v for k, v in payload.items() if k != "body"}
    return payload


def _sections(document: str) -> list[tuple[str, int, int]]:
    """`(heading, start, end)` of each `## ` section, where the store says one starts."""
    body = body_after_frontmatter(document)
    at = [len(document) - len(body)]
    for line in split_lines(body, keepends=True):
        at.append(at[-1] + len(line))
    return [(heading, at[first], at[last]) for heading, first, last in section_spans(body)]


def document(payload: dict, root: str | None) -> dict:
    """`show` of a whole document above `DOC_LIMIT`, without the sections a build rarely reads,
    and without any other that would keep the answer above the ceiling."""
    text = payload.get("document")
    if not isinstance(text, str) or len(text) <= DOC_LIMIT:
        return payload
    spans = _sections(text)
    # A section smaller than its own notice would not pay for the second call.
    worth = [s for s in spans if s[2] - s[1] > 200]
    left, gone = len(text), []
    for name in DROPPABLE:
        if left <= DOC_LIMIT:
            break
        for span in worth:
            if span[0] == name:
                gone.append(span)
                left -= span[2] - span[1]
    weight = _weight(text) - sum(_weight(text[a:b]) for _, a, b in gone)
    for span in sorted((s for s in worth if s not in gone), key=lambda s: s[1] - s[2]):
        if weight <= ROOM - 2_000:
            break
        gone.append(span)
        weight -= _weight(text[span[1]:span[2]])
    if not gone:
        return payload
    gone.sort(key=lambda s: s[1])
    spec = payload.get("id")
    fits, unreadable, unread = [], [], set()
    # `specs section` answers the first copy of a heading alone.
    first = {heading: start for heading, start, _ in reversed(spans)}
    for heading, start, end in gone:
        size = _weight(text[start:end]) + 100
        named = heading in canonical_headings() and first[heading] == start
        if size <= ROOM and named:
            fits.append((heading, size))
        else:
            words = (["specs", "section", str(spec), heading] if named
                     else ["specs", "show", str(spec), "--full"])
            unread.add(start)
            unreadable.append({"heading": heading, "chars": end - start,
                               "cli": _cli(root, *words)})
            if first[heading] != start:
                unreadable[-1]["note"] = "repeated heading: no MCP call returns this copy, only `cli`"
    kept = text
    for heading, start, end in reversed(gone):
        where = "unreadable" if start in unread else "rest"
        notice = OMITTED_NOTICE.format(chars=end - start, where=where)
        kept = f"{kept[:start]}## {heading}\n\n{notice}\n\n{kept[end:]}"
    out = {**payload, "document": kept, "truncated": True, "chars": len(text), "kept": len(kept),
           "omitted": [{"heading": h, "chars": b - a} for h, a, b in gone],
           "rest": [_call("specs_read", "section", spec=spec,
                          headings=[h for h, _ in batch], root=root)
                    for batch in _batches(fits, lambda item: item[1], ROOM)]}
    if unreadable:
        out["unreadable"] = unreadable
    return out


def _unquote(name: str) -> str:
    """A path as git quotes it: C escapes over the bytes of the name."""
    if not (name.startswith('"') and name.endswith('"')):
        return name
    raw = name[1:-1].encode("utf-8").decode("unicode_escape").encode("latin-1")
    return raw.decode("utf-8", "replace")


def _paths(chunk: str) -> tuple[str, ...] | None:
    """The paths one file's patch is about, two for a rename or a copy; None when unreadable."""
    first, _, after = chunk.partition("\n")
    kind, name = first.split(" ", 2)[1:]
    if kind != "--git":
        return (_unquote(name),)
    moved = re.findall(r"(?m)^(?:rename|copy) (?:from|to) (.+)$", after.split("\n@@", 1)[0])
    if moved:
        return tuple(_unquote(path) for path in moved)
    one = _unquote(name[:(len(name) - 1) // 2])     # both sides carry the same name
    return (one[2:],) if one.startswith("a/") else None


def _units(chunks: list[str]) -> list[tuple[set, str]] | None:
    """`(paths, patch)` per file. Patches whose paths are equal or nest (a file replaced by a
    folder) travel together: one pathspec would answer both."""
    units: list[tuple[set, str]] = []
    for chunk in chunks:
        found = _paths(chunk)
        if found is None:
            return None
        paths, text = set(found), chunk
        for unit in list(units):
            if any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
                   for a in unit[0] for b in paths):
                units.remove(unit)
                paths, text = paths | unit[0], unit[1] + text
        units.append((paths, text))
    return units


def _literal(path: str, below: bool) -> str:
    """`path`, as git names it from the top, as a pathspec that matches it and nothing else; `below`
    says git runs in a subfolder, where a bare path would be read from there."""
    if below:
        return f":(top,literal){path}"
    return f":(literal){path}" if set(path) & set("*?[\\") or path.startswith(":") else path


def _pathspecs(paths: set, every: set, below: bool) -> list[str]:
    """`paths` as pathspecs: a folder stands for its files when all the changed ones are asked."""
    left, specs = set(paths), []
    folders: dict[str, set] = {}
    for path in every:
        parts = path.split("/")
        for depth in range(1, len(parts)):
            folders.setdefault("/".join(parts[:depth]), set()).add(path)
    for folder, under in sorted(folders.items()):
        if len(under) > 1 and under <= left:
            specs.append(folder)
            left -= under
    specs += left
    return sorted(_literal(p, below) for p in specs)


def _by_folder(units: list, weigh, room: int, depth: int = 0) -> list[list]:
    """`units` in groups that should travel in one call: a whole folder while it fits `room`, so
    its name stands for its files and the list of calls stays short."""
    folders: dict[str, list] = {}
    for unit in units:
        parts = min(unit[0]).split("/")
        folders.setdefault("/".join(parts[:depth + 1]), []).append(unit)
    out = []
    for name, under in folders.items():
        if len(under) == 1 or sum(map(weigh, under)) <= room:
            out.append(under)
        elif all(len(min(u[0]).split("/")) > depth + 1 for u in under):
            out += _by_folder(under, weigh, room, depth + 1)
        else:
            out += [[unit] for unit in under]
    return out


def diff(verb: str, args: dict, payload: dict, where: str | None = None) -> dict:
    """A `history_diff` or `history_show` above `DIFF_LIMIT`, cut between files. Every commit
    header stays, with the names of its omitted files under it. A call that names `path` or
    `name_only` is left to the ceiling alone, and so is output this does not recognise. `where`
    is the directory the verb ran in."""
    text = payload.get("output")
    if args.get("path") or args.get("name_only") or not isinstance(text, str) \
            or len(text) <= DIFF_LIMIT:
        return payload
    root, revs = args.get("root"), args.get("revs") or []
    below = bool(where) and not os.path.exists(os.path.join(where, ".git"))
    blocks = [b for b in (_COMMIT.split(text) if verb == "history_show" else [text]) if b]
    if len(blocks) > 1 and not _SHA.match(blocks[0]):    # an annotated tag's own header
        blocks[:2] = [blocks[0] + blocks[1]]
    commits = []
    for block in blocks:
        head, *chunks = _DIFF.split(block)
        units = _units(chunks)
        sha = _SHA.search(head) if verb == "history_show" else None
        # Not the shape split here: answered as it came, never by a guess.
        if units is None or (verb == "history_show" and not sha) or any(map(_STRAY.search, chunks)):
            return payload
        commits.append((sha.group(1) if sha else None, head, units))
    for stat, limit in ((True, DIFF_LIMIT), (False, DIFF_LIMIT), (False, 0)):
        out = _shorten(verb, revs, root, payload, commits, stat, limit, below)
        if out is None:
            break
        if _fits(out):
            return out
    if _fits(payload):
        return payload
    heads = [_STAT.sub("", head) for _, head, _ in commits]
    return _too_big(verb, revs, root, payload, heads)


def _shorten(verb, revs, root, payload, commits, stat, limit, below) -> dict | None:
    """The answer keeping file patches up to `limit`, or None when nothing would leave."""
    text = payload["output"]
    heads = [head if stat else _STAT.sub("", head) for _, head, _ in commits]
    size = sum(len(head) for head in heads)
    shown, calls, unreadable, count = [], [], [], 0
    for (sha, _, units), head in zip(commits, heads):
        kept, left = [], []
        for unit in units:
            if size + len(unit[1]) <= limit:
                kept.append(unit[1])
                size += len(unit[1])
            else:
                left.append(unit)
        names = sorted(path for paths, _ in left for path in paths)
        note = f"(omitted from this commit: {', '.join(names)})\n\n" if sha and left else ""
        shown.append(head + "".join(kept) + note)
        count += sum(len(_DIFF.split(patch)) - 1 for _, patch in left)
        at = [sha] if sha else revs
        base = _weight(_STAT.sub("", head)) if sha else 0

        def weigh(unit):
            return _weight(unit[1]) + sum(2 * _weight(path) + 60 for path in unit[0])

        fits = []
        for paths, patch in left:
            if base + weigh((paths, patch)) <= ROOM:
                fits.append((paths, patch))
                continue
            words = ["git", "history", "show" if sha else "diff", *at]
            for path in sorted(paths):
                words += ["--path", _literal(path, below)]
            item = {"paths": sorted(paths), "chars": len(patch), "cli": _cli(root, *words)}
            unreadable.append({"commit": sha, **item} if sha else item)
        every = {path for paths, _ in units for path in paths}
        groups = _by_folder(sorted(fits, key=lambda u: min(u[0]).split("/")), weigh, ROOM - base)
        for batch in _batches(groups, lambda group: sum(map(weigh, group)), ROOM - base):
            asked = set().union(*(paths for group in batch for paths, _ in group))
            calls.append(_call("git_read", verb, revs=at, path=_pathspecs(asked, every, below),
                               root=root))
    if not calls and not unreadable:
        return None
    output = "".join(shown)
    out = {**payload, "output": output, "truncated": True, "chars": len(text),
           "kept": len(output), "omitted_files": count, "rest": calls}
    if unreadable:
        out["unreadable"] = unreadable
    # A cut that saves little only adds calls.
    if _fits(payload) and len(server.dump(out)) > len(server.dump(payload)) * 0.8:
        return None
    return out


def _too_big(verb, revs, root, payload, heads: list[str]) -> dict:
    """An answer whose own headers and calls pass the ceiling: the headers that fit, and the CLI
    command for the whole, since no MCP call reads it."""
    text = payload["output"]
    shown, used = [], 0
    for head in heads:
        if used + _weight(head) > ROOM - 2_000:
            break
        shown.append(head)
        used += _weight(head)
    output = "".join(shown)
    kind = "show" if verb == "history_show" else "diff"
    return {**payload, "output": output, "truncated": True, "chars": len(text),
            "kept": len(output), "rest": [],
            "unreadable": [{"chars": len(text), "commits_without_header": len(heads) - len(shown),
                            "cli": _cli(root, "git", "history", kind, *revs)}]}
