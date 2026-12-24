"""Whether a copy brought the whole of what its trailer names (spec 2776), judged from two diffs and
nothing else. Each diff is read per path as the lines it adds and the lines it removes, so context
and line numbers do not count: a copy that differs only by them is whole."""
from __future__ import annotations

import fnmatch
import re
from collections import Counter

# `{path: (lines added, lines removed)}` of one commit against its first parent
Delta = dict[str, tuple[Counter, Counter]]

_HEADER_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")   # no line of a patch is a bare sha


def is_generated(path: str, globs: list[str]) -> bool:
    for glob in globs:
        if fnmatch.fnmatchcase(path, glob):
            return True
        if glob.endswith("/**") and (path == glob[:-3] or path.startswith(glob[:-2])):
            return True
    return False


def hides_everything(globs: list[str]) -> list[str]:
    """The `shared.git.generated` globs that match any path, under which no copy is ever in part."""
    return [glob for glob in globs if all(is_generated(path, [glob]) for path in ("a", "b/c.d"))]


def parse(diffs: str) -> dict[str, Delta]:
    """`{sha: Delta}` of a `diff-tree --stdin -p --no-renames --no-prefix --full-index` output; a
    commit that changes nothing has no entry. A binary file's blobs and a file's mode are lines of
    their own, so a file that appears and then goes adds up to nothing."""
    found: dict[str, Delta] = {}
    commit: Delta = {}
    added, removed = Counter(), Counter()
    in_hunk = False
    last: tuple[Counter, str] | None = None
    blobs = ["", ""]
    for line in diffs.split("\n"):   # never `splitlines`: a `\r` of the content is content
        if line.startswith("diff --git "):
            names = line[len("diff --git "):]
            added, removed = commit.setdefault(names[:len(names) // 2], (Counter(), Counter()))
            in_hunk, last = False, None
        elif in_hunk and line[:1] in ("+", "-", " ", "\\"):
            if line[0] == "\\" and last:   # no newline at end of file: part of the line before
                side, key = last
                side[key] -= 1
                side[key + "\0"] += 1
                last = None
            elif line[0] == " ":
                last = None
            else:
                side = added if line[0] == "+" else removed
                side[line[1:]] += 1
                last = (side, line[1:])
        elif line.startswith("@@ "):
            in_hunk = True
        elif _HEADER_RE.fullmatch(line):
            commit, in_hunk = found.setdefault(line, {}), False
        elif line.startswith("index "):
            blobs = line.split()[1].split("..")
        elif line.startswith("Binary files "):
            removed[("\0blob", blobs[0])] += 1
            added[("\0blob", blobs[1])] += 1
        elif line.startswith(("new mode ", "new file mode ")):
            added[("\0mode", line.rsplit(" ", 1)[1])] += 1
        elif line.startswith(("old mode ", "deleted file mode ")):
            removed[("\0mode", line.rsplit(" ", 1)[1])] += 1
    return found


def _total(deltas: list[Delta]) -> Delta:
    total: Delta = {}
    for delta in deltas:
        for path, (added, removed) in delta.items():
            mine = total.setdefault(path, (Counter(), Counter()))
            mine[0].update(added)
            mine[1].update(removed)
    return total


def _net(side: tuple[Counter, Counter]) -> Counter:
    net = Counter(side[0])
    net.subtract(side[1])
    return Counter({line: n for line, n in net.items() if n})


def _goes(net: Counter) -> bool:
    """Whether a net effect deletes the file: it loses a mode and takes none."""
    modes = [n for line, n in net.items() if line[:1] == ("\0mode",)]
    return bool(modes) and all(n < 0 for n in modes)


def left_out(required: list[Delta], have: list[Delta], globs: list[str]) -> list[str]:
    """The paths where `have`, together, does not bring all that `required`, together, adds and
    removes. More than that is not a part left out. For one source, lines count as they are, so a
    line it moved has to move. Several sources compose by their net effect, since a later one may
    rewrite what an earlier one added. A generated file is never compared: the target rewrites it."""
    wanted, got = _total(required), _total(have)
    missing = []
    for path, side in wanted.items():
        if is_generated(path, globs):
            continue
        other = got.get(path, (Counter(), Counter()))
        net, mine = _net(side), _net(other)
        if _goes(net) and _goes(mine):   # deleted on both, whatever each version held
            continue
        if len(required) == 1:
            if not (side[0] - other[0]) and not (side[1] - other[1]):
                continue
        elif all(mine[line] >= n if n > 0 else mine[line] <= n for line, n in net.items()):
            continue
        missing.append(path)
    return sorted(missing)


def owns(part: Delta, required: list[Delta], have: Delta, path: str) -> bool:
    """Whether `part`, one of the several sources of a copy, adds or removes a line of `path` that
    the copy lacks of all `required` together. Each lacked line has a source that owns it; a source
    that only shares the file with it is not the one in doubt."""
    if len(required) == 1:
        return True
    nothing = (Counter(), Counter())
    wanted = _net(_total(required).get(path, nothing))
    got, mine = _net(have.get(path, nothing)), _net(part.get(path, nothing))
    return any(mine[line] * n > 0 for line, n in wanted.items()
               if (got[line] < n if n > 0 else got[line] > n))
