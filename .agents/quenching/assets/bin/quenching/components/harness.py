"""The target's harness file (`AGENTS.md`, legacy `CLAUDE.md`), checked by machine.

The pointer-honesty checklist of `harness-routing.md` §5 used to be the only reader: links that
resolve, cited paths that exist, the line budget. Those three are mechanical, so `cq components
doctor` proves them and the checklist keeps only what needs judgment.
"""
from __future__ import annotations

import os
import re

from quenching.common.io import read_text
from quenching.common.output import finding
from quenching.components.surface import AGENTS_DIR, CLAUDE_DIR, not_utf8, unreadable_finding

HARNESS_FILES = ("AGENTS.md", "CLAUDE.md")
ROOT_BUDGET = 60
NESTED_BUDGET = 20
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "dist", "build"}

LINK_RE = re.compile(r"\]\((?!https?:|mailto:|#)([^)#\s]+)")
TICKED_RE = re.compile(r"`(/?[A-Za-z0-9_.][^`\s*<>{}$]*/[^`\s*<>{}$]*)`")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
EPHEMERAL_RE = re.compile(r"^Ephemeral writes:\s*`?([^\s`]+)`?")


def repo_root(root: str) -> str | None:
    """The repository holding a target's own surface (`<repo>/.agents` or `<repo>/.claude`);
    `None` for any other root, such as the source of quenching, which has no target harness."""
    norm = os.path.normpath(root)
    if os.path.basename(norm) in (AGENTS_DIR, CLAUDE_DIR):
        return os.path.dirname(norm)
    return None


def _harness_files(repo: str) -> list[tuple[str, bool]]:
    """`(path, is_root)` for the harness at the repository root and every nested one."""
    found = [(os.path.join(repo, n), True) for n in HARNESS_FILES
             if os.path.isfile(os.path.join(repo, n))]
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d not in SKIP_DIRS)
        if os.path.normpath(dirpath) == os.path.normpath(repo):
            continue
        found.extend((os.path.join(dirpath, n), False) for n in HARNESS_FILES if n in filenames)
    return found


def _prose_lines(text: str):
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if FENCE_RE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            yield number, line


def _declared_area(repo: str) -> str | None:
    from quenching.common.config import load_config, namespace
    from quenching.common.workarea import declared

    try:
        return declared(namespace(load_config(repo, detect_provider_info=False), "shared"))
    except Exception:  # an unreadable configuration is the config check's finding, not this one
        return None


def _area_key(path: str) -> str:
    return os.path.normpath(path.strip().lstrip("/").rstrip("/\\")).replace(os.sep, "/")


def workarea_findings(repo: str) -> list[dict]:
    """`sk-harness-workarea-line`: `shared.workArea` is declared and the root harness's
    `Ephemeral writes:` line is missing or names another path, so a session that never runs `cq`
    does not learn where the work area is."""
    area = _declared_area(repo)
    if area is None:
        return []
    roots = [n for n in HARNESS_FILES if os.path.isfile(os.path.join(repo, n))]
    if not roots:
        return []
    rel = roots[0]
    if not_utf8(os.path.join(repo, rel)):
        return []   # `harness_findings` reports the file; its missing line proves nothing
    named = None
    for _number, line in _prose_lines(read_text(os.path.join(repo, rel)) or ""):
        match = EPHEMERAL_RE.match(line.strip())
        if match:
            named = match.group(1)
            break
    want = _area_key(area)
    if named is not None and _area_key(named) == want:
        return []
    line = (f"Ephemeral writes: {want}/ — the contract is "
            "/docs/standards/agents/ephemeral-writes.md")
    said = ("has no `Ephemeral writes:` line" if named is None
            else f"names `{named}` in its `Ephemeral writes:` line")
    return [finding("sk-harness-workarea-line", "warn",
                    f"{rel} {said}, while shared.workArea is `{want}`", command=rel, path=rel,
                    remedy=f"write `{line}` in {rel} (/quenching-align components)")]


def harness_findings(root: str) -> list[dict]:
    repo = repo_root(root)
    if repo is None:
        return []
    top_level = {n for n in os.listdir(repo) if os.path.isdir(os.path.join(repo, n))}
    findings: list[dict] = []
    for path, is_root in _harness_files(repo):
        rel = os.path.relpath(path, repo).replace(os.sep, "/")
        if not_utf8(path):
            findings.append(unreadable_finding(rel, rel))
            continue
        text = read_text(path) or ""
        where = {"command": rel, "path": rel}
        budget = ROOT_BUDGET if is_root else NESTED_BUDGET
        lines = len(text.splitlines())
        if lines > budget:
            findings.append(finding(
                "sk-harness-over-budget", "warn",
                f"{rel} has {lines} lines, over the ~{budget}-line budget of a "
                f"{'root' if is_root else 'nested'} harness file", **where,
                remedy="move the knowledge that does not govern every turn into /docs/ and "
                       "leave a pointer (/quenching-align components)"))
        for number, line in _prose_lines(text):
            for match in LINK_RE.finditer(line):
                target = match.group(1)
                base = repo if target.startswith("/") else os.path.dirname(path)
                if not os.path.exists(os.path.join(base, target.lstrip("/"))):
                    findings.append(finding(
                        "sk-harness-broken-link", "error",
                        f"{rel}:{number} links to `{target}`, which does not exist", **where,
                        remedy=f"fix the link in {rel} or remove the pointer"))
            for match in TICKED_RE.finditer(line):
                cited = match.group(1)
                first = cited.lstrip("/").split("/", 1)[0]
                if first not in top_level or "/" not in cited.strip("/"):
                    continue
                if not os.path.exists(os.path.join(repo, cited.lstrip("/"))):
                    findings.append(finding(
                        "sk-harness-missing-path", "error",
                        f"{rel}:{number} cites `{cited}`, which does not exist", **where,
                        remedy=f"update the path in {rel} or remove the citation"))
    findings.extend(workarea_findings(repo))
    return findings
