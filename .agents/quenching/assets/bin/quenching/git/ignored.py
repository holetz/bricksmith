"""The ignored content a worktree may discard: the built-in regenerable list, the matching rules
and the one read of git's ignored entries.

`worktree retire` and `git stale` ask the same question, so both consume this module: a `.venv`
is a cache the repository rebuilds, while a `.tmp` or an ignored notebook may be work. The
built-in list covers the unambiguous Python caches, so a target that declares nothing still lets
them go; `shared.regenerablePaths` adds to it and never removes a default."""
from __future__ import annotations

import fnmatch
import os
import posixpath
import re
import stat

from quenching.common.config import namespace
from quenching.common.git import _ESCAPES, _git_run
from quenching.git.audit import SAFE
from quenching.common.links import _is_link  # noqa: F401  — re-exported: its readers import it from here

DEFAULT_REGENERABLE = (
    ".venv", "venv", "__pycache__", "*.py[cod]", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", ".pyright", ".tox", ".nox", "htmlcov", ".coverage", ".coverage.*",
    "*.egg-info", ".eggs", "pip-wheel-metadata", ".cache", ".ipynb_checkpoints",
    ".hypothesis", "node_modules",
    ".quenching/git-base-cache.json", ".quenching/git-ci-cache.json",
    # The gate's own directory: `scripts/verify_repo.sh` rewrites `record.json` on every run, and
    # the logs and repro scripts a verification leaves beside it are output, not work (spec 2348).
    ".quenching/gate/",
    # `cq deploy --write` regenerates the per-user bootstrap here on every run (deploy/bootstrap.py).
    ".quenching/bootstrap",
)


def _declared_rule(value: str) -> str | None:
    """One declared entry in canonical form, its leading and trailing slash kept, or None.

    A leading `/` is the gitignore anchor, not an absolute path; an entry carrying `..`, a drive
    or nothing but slashes is dropped."""
    value = value.strip()
    body = value.replace("\\", "/").strip("/")
    if not body or ".." in body.split("/") or os.path.isabs(body) or os.path.splitdrive(body)[0]:
        return None
    lead = "/" if value.startswith(("/", "\\")) else ""
    trail = "/" if value.endswith(("/", "\\")) else ""
    return lead + os.path.normpath(body) + trail


def declared_regenerable(config: dict) -> list[str]:
    """The built-in list followed by `shared.regenerablePaths`, each entry repo-relative.

    A declaration adds to the defaults; an absent, malformed or empty list never removes one."""
    values = namespace(config, "shared").get("regenerablePaths")
    rules = list(DEFAULT_REGENERABLE)
    if not isinstance(values, list):
        return rules
    declared = (_declared_rule(v) for v in values if isinstance(v, str) and v.strip())
    return rules + [rule for rule in declared if rule]


def _parts(path: str) -> list[str]:
    return posixpath.normpath(path.replace("\\", "/").strip("/")).split("/")


def literal(name: str) -> str:
    """`name` as `is_regenerable` must read it. The rules read `\\` as a separator (Windows); on
    POSIX it is a character of the name, and the file `node_modules\\x` is nobody's cache."""
    return name if os.sep == "\\" else name.replace("\\", "\0")


def is_regenerable(entry: str, rules: list[str]) -> bool:
    """Whether an ignored entry is covered by one of `rules`, with gitignore's slash semantics.

    A leading or inner slash anchors the rule at the repository root, literal — itself or
    anything under it (`/data/`, `output/data`). Without one the rule names a component at any
    depth, and a `*` in it matches with `fnmatch` (`*.egg-info`, `*.py[cod]`). A trailing slash
    only restricts the rule to directories: a non-final component of the entry, or its final one
    when the entry itself ends in `/` (git reports a directory that way), so `.databricks/`
    covers `databricks/.databricks/` and never a file named `.databricks`.

    Both sides are compared in `/` form: git reports `/` on every platform, while a walked path
    and a `normpath`-ed declaration carry `\\` on Windows."""
    parts = _parts(entry)
    entry_is_dir = entry.replace("\\", "/").endswith("/")
    for rule in rules:
        rule = rule.replace("\\", "/")
        body = rule.strip("/")
        dironly = rule.endswith("/")
        if rule.startswith("/") or "/" in body:
            anchored = _parts(body)
            if parts[:len(anchored)] == anchored and (
                    not dironly or len(parts) > len(anchored) or entry_is_dir):
                return True
            continue
        last = len(parts) - 1
        for index, part in enumerate(parts):
            if dironly and index == last and not entry_is_dir:
                continue
            if fnmatch.fnmatch(part, body) if "*" in body else part == body:
                return True
    return False


def _unquoted(entry: str) -> str:
    """A porcelain path without git's quotes: `"decis\\303\\243o/"` is `decisão/`. One that is not
    UTF-8 stays quoted."""
    if not (len(entry) > 1 and entry[0] == entry[-1] == '"'):
        return entry
    named = {char.encode(): bytes([byte]) for byte, char in _ESCAPES.items()}
    raw = re.sub(rb'\\([0-7]{3}|.)', lambda m: named.get(m[1]) or bytes([int(m[1], 8)]),
                 entry[1:-1].encode("utf-8"))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return entry


def ignored_entries(path: str) -> list[str] | None:
    """The ignored entries `path` holds, symlinks excluded, or None when git cannot answer.

    The status is bounded (`--untracked-files=normal --ignored=matching`), so a wholly ignored
    directory arrives as one entry instead of its whole expansion. A shared path `worktree link`
    materialised is a symlink into a store: it survives the removal and is not this worktree's
    content to count. None is a refusal, never an empty worktree."""
    code, out, _err = _git_run(path, *SAFE, "status", "--porcelain",
                               "--untracked-files=normal", "--ignored=matching")
    if code != 0:
        return None
    entries = [_unquoted(line[3:]) for line in out.split("\n") if line.startswith("!! ")]
    return [e for e in entries if not _is_link(os.path.join(path, e.rstrip("/")))]


def _read_bytes(path: str) -> bytes | None:
    """The file's bytes, or None when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


_GATE_OUTPUT = ("gate*.log", "gate*.exit")


def _is_gate_log(entry: str) -> bool:
    """Whether `entry` is a gate log straight under the root `.quenching/` — `gate.log`,
    `gate-<id>.log` — the output of a verification already run (spec 2348), or the exit file a
    detached gate writes beside it, `gate-<id>.exit` (spec 2412).

    A glob the anchored rules cannot express: they stay literal by contract, so the patterns
    live here instead of widening `shared.regenerablePaths`."""
    parts = _parts(entry)
    return (len(parts) == 2 and parts[0] == ".quenching"
            and any(fnmatch.fnmatch(parts[1], glob) for glob in _GATE_OUTPUT))


def _is_workspace_seed(path: str, entry: str) -> bool:
    """Whether `entry` is a root `.vscode/settings.json` or `.vscode/tasks.json` byte-identical
    (CRLF read as LF) to the seed `cq deploy` writes — the deploy recreates it, so nothing is lost.

    Any edit makes it the human's file again; a seed of an older release that differs from the
    current one stays unrecognized too, which only keeps a slot held (spec 2347)."""
    from quenching.common import workspace  # noqa: PLC0415 — only the two seed names pay for it

    seeds = {workspace.PATH: workspace.snippet, workspace.TASKS_PATH: workspace.tasks_snippet}
    seed = seeds.get(entry.replace("\\", "/"))
    if seed is None:
        return False
    content = _read_bytes(os.path.join(path, entry))
    return content is not None and content.replace(b"\r\n", b"\n") == seed().encode("utf-8")


def classify(path: str, entries: list[str], rules: list[str]) -> tuple[list[str], list[str]]:
    """Split `entries` into the two classes the report names: covered and left over.

    A wholly ignored directory is opened to its files, so a cache inside a directory nobody
    declared — `output/.coverage` — is reported as regenerable instead of vanishing from both
    lists, and an unrecognized file inside it is named by its own path. A workspace seed the
    deploy writes, still intact, is regenerable too (`_is_workspace_seed`), and so is a root gate log
    (`_is_gate_log`)."""
    regenerable, unrecognized = [], []

    def covered(name: str) -> bool:
        name = literal(name)
        return (is_regenerable(name, rules) or _is_gate_log(name)
                or _is_workspace_seed(path, name))

    for entry in entries:
        if is_regenerable(literal(entry), rules):
            regenerable.append(entry)
        elif entry.endswith("/"):
            walked = list(os.walk(os.path.join(path, entry)))
            files = [os.path.relpath(os.path.join(root, name), path)
                     for root, _dirs, names in walked for name in names]
            if not files:
                # No file to lose: the directory is regenerable when every empty leaf it holds is
                # (`.quenching/` holding only an emptied `.quenching/coverage`); an empty unknown
                # directory is still a leaf nobody declared.
                # Each leaf is a directory, so it carries the trailing `/` a `dir/` rule needs.
                leaves = [os.path.relpath(root, path) + "/" for root, dirs, _names in walked
                          if not dirs]
                empty = bool(leaves) and all(is_regenerable(literal(leaf), rules) for leaf in leaves)
                (regenerable if empty else unrecognized).append(entry)
            for name in files:
                (regenerable if covered(name) else unrecognized).append(name)
        else:
            (regenerable if covered(entry) else unrecognized).append(entry)
    return regenerable, unrecognized


def undeclared(path: str, entries: list[str], rules: list[str]) -> list[str]:
    """The ignored entries no rule covers — the view `worktree retire` refuses on."""
    return classify(path, entries, rules)[1]
