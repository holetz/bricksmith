"""`cq git inventory` — the specs the integration branch carries and the primary does not yet
(spec 2696), read from git alone.

The range is `<remote>/<release>..<remote>/<integration>` on the integration's first parent. Each
merge there is one spec's entry, identified in a chain: the branch its subject names
(`Merge pull request [#]N from [owner/]<branch>[ into <target>]`, `Merge branch '<branch>'`,
`<branch>: merge (<strategy>)`), read by `workref.merged_spec`; then `Related work items: #<id>` in
its body (Azure DevOps); then the anchor of its commits' subjects (`workref.is_own_subject`). A merge
none of them names, and a commit of one parent on the integration's own line, go to `unowned` — never
dropped, never applied.

A commit is already on the primary when a commit there carries `(cherry picked from commit <sha>)`
with its sha. In `merge` mode also when `git cherry` finds an equivalent patch. Under `selective`
the copy must also have brought the commit whole (`copies.left_out`, `_partial`); else it is in doubt
with the paths left out, those the same at both tips aside (spec 2776). Under `selective`
an equal patch proves nothing (spec 2764): a primary commit with the same diff, byte for byte, that
the commit does not descend from puts it in doubt (`_patch_matches`). A spec whose pending commits
are all in doubt goes to `doubtful`; one with only some stays in `specs` with them in `doubts`; a
commit no spec owns goes to `unownedDoubtful` instead of `unowned`. None is dropped.

What a promote delivered stays an ancestor of the primary after a revert there, outside the range.
`undone` names it by spec, and `undoneDoubtful` what may be a revert and cannot be told (spec 2816,
`_undone`).

A spec with a revert in its history is never promoted by the verb (spec 2734): it goes to `reverted`,
with each revert, what is still to promote and the way to do it by hand. `This reverts commit <sha>`,
in the range or on the primary, reaches the spec that brought the revert and the specs of what it
undoes (`_reverts`), known by the commits' subjects, by their sources or by the merges that brought
them to either branch (`_bringers`). There only the trailer of a copy still standing proves a commit
promoted. A trailer inherited from the message of what was copied proves nothing (`copied_from`), though under
`selective` reverting that copy does reach the commit it brought whole (`_carried`).

The store is never read: `dependsOn` and the recorded decisions are joined by whoever consumes the
payload. Nothing is fetched: the caller fetches `<remote>` first.

Exit 0 ok · 2 refusal (a flow that cannot resolve, a remote ref missing)."""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone

from quenching.common.config import GitFlowRefusal, declared_generated, load_config, resolve_promotion
from quenching.common.git import _git, _git_run, path_text
from quenching.common.output import OK, REFUSAL, emit, emit_err, shell_line
from quenching.common.workref import PR_FROM_RE, branch_spec, is_own_subject, merged_spec
from quenching.git import copies

TRAILER_RE = re.compile(r"\(cherry picked from commit ([0-9a-f]{40})\)")
_REVERTS_RE = re.compile(r"^This reverts commit ([0-9a-f]{7,40})\b", re.M)   # `revert.reference` abbreviates
_AZURE_PR_RE = re.compile(r"^Merged PR (\d+):")
_WORK_ITEMS_RE = re.compile(r"Related work items:\s*#(\d+)")
_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SAYS_REVERT_RE = re.compile(r"^(revert\b|This reverts )", re.I | re.M)
_SQUASH_REMEDY = ("merge the spec's PR into the integration branch with a merge commit; "
                  "a commit of one parent is never promoted")
_UNKNOWN_REMEDY = ("name the spec in the merged branch (`plan/<id>-…`), in `Related work items: "
                   "#<id>` or in the commits' subjects")
_REVERTED_REMEDY = ("a spec with a revert in its history is promoted by hand: on a branch cut from the "
                    "primary, bring what the integration branch has of it, with one `(cherry picked "
                    "from commit <sha>)` line per sha in `commits`, and open its PR")


class InventoryRefusal(Exception):
    def __init__(self, err: dict) -> None:
        super().__init__(err["message"])
        self.err = err


def _refusal(code: str, message: str, **extra) -> InventoryRefusal:
    return InventoryRefusal({"code": code, "exit": REFUSAL, "message": message, **extra})


def _read(repo: str, *argv: str, stdin: str | None = None) -> str:
    """Stdout of one git read; a failure refuses, because an empty list here means "promoted"."""
    code, out, err = _git_run(repo, *argv, stdin=stdin)
    if code != 0:
        raise _refusal("git-inventory-git-failed",
                       f"git {argv[0]} failed: {(err or out).strip() or f'exit {code}'}")
    return out


def _spec_of_subjects(commits: list[dict]) -> str | None:
    for commit in commits:
        candidate = branch_spec(commit["subject"].partition(": ")[0])
        if candidate and is_own_subject(commit["subject"], candidate):
            return candidate
    return None


def identify(subject: str, body: str, commits: list[dict]) -> tuple[str | None, str | None]:
    """`(spec id, how)` of one merge, `how` in `branch`, `workItem`, `subject`; `(None, None)`."""
    spec = merged_spec(subject)
    if spec:
        return spec, "branch"
    found = _WORK_ITEMS_RE.search(body or "")
    if found:
        return found[1], "workItem"
    spec = _spec_of_subjects(commits)
    return (spec, "subject") if spec else (None, None)


def _pr_number(subject: str) -> int | None:
    found = PR_FROM_RE.match(subject) or _AZURE_PR_RE.match(subject)
    if found:
        return int(found[1])
    found = re.search(r"\(#(\d+)\)\s*$", subject)
    return int(found[1]) if found else None


def _in_clone_commit(repo: str, sha: str) -> bool:
    """Whether this clone holds the commit `sha`, a root one included."""
    code, _out, err = _git_run(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    if code not in (0, 1):
        raise _refusal("git-inventory-git-failed", f"git rev-parse failed: {err.strip() or f'exit {code}'}")
    return code == 0


def _in_clone(repo: str, name: str) -> bool:
    """Whether this clone holds `name` and its first parent; a revert may name a commit it lacks."""
    code, _out, err = _git_run(repo, "rev-parse", "--verify", "--quiet", f"{name}^1")
    if code not in (0, 1):
        raise _refusal("git-inventory-git-failed", f"git rev-parse failed: {err.strip() or f'exit {code}'}")
    return code == 0


def _commits(repo: str, *revs: str) -> tuple[list[dict], list[str]]:
    """`(non-merge commits, merge shas)` of `revs`, a parent before its child; each commit with its
    paths."""
    # `-z`: a path is read as it is, never quoted. Two empty fields, which no path is, open a commit
    code, out, err = _git_run(repo, "log", "-z", "--reverse", "--topo-order", "--name-only",
                              "--format=%x00%x00%H%x00%P%x00%s", *revs, "--", raw=True)
    if code != 0:
        raise _refusal("git-inventory-git-failed", f"git log failed: {err.strip() or f'exit {code}'}")
    fields = out.split("\0")
    rows, merges = [], []
    at = 0
    while at + 4 < len(fields):
        if fields[at] or fields[at + 1] or not _SHA_RE.fullmatch(fields[at + 2]):
            at += 1
            continue
        sha, parents, subject = fields[at + 2:at + 5]
        at += 5
        names = []
        while at < len(fields) and fields[at]:
            names.append(path_text(fields[at].lstrip("\n")))
            at += 1
        if len(parents.split()) > 1:
            merges.append(sha)
            continue
        subject = subject.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        rows.append({"sha": sha, "subject": subject, "paths": [n for n in names if n]})
    return rows, merges


def _bodies(repo: str, *argv: str, stdin: str | None = None) -> list[tuple[str, str]]:
    """`(sha, message)` of a `log`, apart by NUL, the one byte a message cannot hold."""
    fields = _read(repo, "log", "-z", "--format=%H%x00%B", *argv, "--", stdin=stdin).split("\0")
    return list(zip(fields[0::2], fields[1::2]))


def _messages(repo: str, *revs: str) -> list[tuple[str, str]]:
    """`(sha, message)` of `revs`, a child before its parent."""
    return _bodies(repo, "--topo-order", *revs)


def copied_from(repo: str, body: str, strict: bool = False) -> set[str]:
    """The shas the message `body` says its commit copies, by trailer. A trailer already in the
    message of another of those sources says where *that* one came from; under a source this clone
    lacks nobody can tell, so the trailers above it are not counted either. Under `strict` a source
    this clone holds and git cannot read refuses (spec 2776)."""
    found = TRAILER_RE.findall(body)
    own = set(found)
    for at, source in enumerate(found if len(found) > 1 else []):
        code, text, err = _git_run(repo, "log", "-1", "--format=%B", source, "--")
        if code != 0 and strict and _git_run(repo, "rev-parse", "--verify", "--quiet",
                                             f"{source}^{{commit}}")[0] != 1:   # 1: not in the clone
            raise _refusal("git-inventory-git-failed", f"git log failed: {err.strip() or f'exit {code}'}")
        own -= set(TRAILER_RE.findall(text) if code == 0 else found[:at])
    return own


def _declare(repo: str, who: str, shas: list[str]) -> str:
    """The empty commit that declares `shas` promoted. A sha that the message of another of them
    already cites goes in a commit of its own, else `copied_from` would not count it."""
    cited: set[str] = set()
    for sha in shas if len(shas) > 1 else []:
        cited |= set(TRAILER_RE.findall(_read(repo, "log", "-1", "--format=%B", sha, "--"))) - {sha}
    groups = [[sha] for sha in shas if sha in cited]
    rest = [sha for sha in shas if sha not in cited]
    return " then ".join(
        f'`git commit --allow-empty -m "declare {who} already promoted" '
        + " ".join(f'-m "(cherry picked from commit {sha})"' for sha in group) + "`"
        for group in [*groups, rest] if group)


def _remedy(repo: str, who: str, doubts: list[dict], pending: list[str]) -> str:
    """The ways out of a doubt, as commands to follow to the letter: only the shas in doubt are
    declared promoted."""
    declare = _declare(repo, who, [d["sha"] for d in doubts])
    if any("paths" in d for d in doubts):
        return ("part of what a trailer names reached the primary, and nothing is promoted again by "
                "itself. Read the paths left out. If the primary is as it should be, on a branch cut "
                f"from it run {declare} and open its PR. If a part is missing, bring it there by "
                "hand, with the same trailer line in that commit's message. `cq git inventory "
                "--doubts` lists every sha in doubt")
    return ("an equal patch on the primary proves nothing. Already promoted → on a branch cut from "
            f"the primary run {declare} and open its PR. To promote it on purpose, on a branch cut "
            "from the primary run "
            f"`git cherry-pick -x --allow-empty --keep-redundant-commits {' '.join(pending)}` and open "
            "its PR; this may restore what the primary deleted. `cq git inventory --doubts` lists "
            "every sha in doubt")


def _patches(repo: str, *revs: str) -> list[list[str]]:
    """`[patch id, sha]` of each commit of `revs`."""
    diffs = _read(repo, "log", "-p", "--no-merges", "--no-ext-diff", *revs, "--")
    return [line.split() for line in _read(repo, "patch-id", "--stable", stdin=diffs).splitlines()]


def _diffs(repo: str, *revs: str) -> list[tuple[str, str]]:
    """`(key, sha)` of each commit of `revs` that changes something: a hash of its diff's own bytes,
    whitespace and line endings included, without blob names and line numbers. `patch-id --verbatim`
    says the same only from git 2.39 on."""
    code, out, err = _git_run(repo, "log", "-p", "--no-merges", "--no-ext-diff", "--no-textconv",
                              "--no-renames", "--no-color", "--no-show-signature", "--binary",
                              "--submodule=short", "--format=%x1e%H", *revs, "--", raw=True)
    if code != 0:
        raise _refusal("git-inventory-git-failed", f"git log failed: {err.strip() or f'exit {code}'}")
    commits: list[tuple[str, list[str]]] = []
    for line in out.split("\n"):   # never `splitlines`: a `\r` or `\x1e` of the content is content
        if line.startswith("\x1e"):
            commits.append((line[1:], []))
        elif commits and not line.startswith("index "):
            commits[-1][1].append("@@" if line.startswith("@@ ") else line)
    return [(hashlib.sha256(body.encode("utf-8", "surrogateescape")).hexdigest(), sha)
            for sha, body in ((sha, "\n".join(lines).strip("\n")) for sha, lines in commits) if body]


def _patch_matches(repo: str, release: str, pending: set[str], within: set[str]) -> dict[str, list[str]]:
    """`{sha: primary shas}` of each of `pending` whose patch, byte for byte, a primary commit it does
    not descend from has: what a commit was built on cannot be a copy of it. A primary commit whose
    trailer names another commit of `within`, the integration's range, already says whose copy it
    is. A match is a doubt, never a proof."""
    if not pending:
        return {}
    mine = _diffs(repo, "--no-walk", *sorted(pending))
    wanted = {patch for patch, _ in mine}
    code, base, err = _git_run(repo, "merge-base", "--octopus", *sorted(pending))
    if code not in (0, 1):
        raise _refusal("git-inventory-git-failed", f"git merge-base failed: {err.strip() or f'exit {code}'}")
    found: dict[str, list[str]] = {}
    for patch, sha in _diffs(repo, release, *([f"^{base.strip()}"] if base.strip() else [])):
        if patch in wanted:
            found.setdefault(patch, []).append(sha)
    matches: dict[str, list[str]] = {}
    for patch, sha in mine:
        for copy in found.get(patch, []):
            named = set(TRAILER_RE.findall(_read(repo, "log", "-1", "--format=%B", copy, "--")))
            if sha not in named and named & within:
                continue
            code, _out, err = _git_run(repo, "merge-base", "--is-ancestor", copy, sha)
            if code not in (0, 1):
                raise _refusal("git-inventory-git-failed",
                               f"git merge-base failed: {err.strip() or f'exit {code}'}")
            if code == 1:
                matches.setdefault(sha, []).append(copy)
    return matches


def _deltas(repo: str, shas: set[str]) -> tuple[dict[str, copies.Delta], set[str]]:
    """`(deltas, merges)`: what each of `shas` adds and removes, against its first parent, read in
    one `diff-tree`, a commit that changes nothing having no entry; and which of them are merges."""
    listed = "".join(f"{sha}\n" for sha in sorted(shas))
    parents = _read(repo, "log", "--no-walk", "--stdin", "--format=%H %P", stdin=listed).splitlines()
    code, out, err = _git_run(
        repo, "-c", "core.quotePath=false", "diff-tree", "--stdin", "-p", "-r", "--root",
        "--no-renames", "--no-prefix", "--full-index", "--no-color", "--no-ext-diff", "--no-textconv",
        "--submodule=short", "--diff-algorithm=myers",
        stdin="".join(" ".join(line.split()[:2]) + "\n" for line in parents), raw=True)
    if code != 0:
        raise _refusal("git-inventory-git-failed", f"git diff-tree failed: {err.strip() or f'exit {code}'}")
    return copies.parse(out), {line.split()[0] for line in parents if len(line.split()) > 2}


def _differing(repo: str, release: str, integration: str) -> set[str]:
    """The paths whose content or mode differs between the two tips, written as a diff header of
    `_deltas` writes them."""
    code, out, err = _git_run(repo, "-c", "core.quotePath=false", "diff-tree", "-r", "--name-only",
                              "--no-renames", release, integration, "--", raw=True)
    if code != 0:
        raise _refusal("git-inventory-git-failed", f"git diff-tree failed: {err.strip() or f'exit {code}'}")
    return {line for line in out.split("\n") if line}


def _partial(repo: str, tips: tuple[str, str], standing: dict[str, list[str]], pending: set[str],
             globs: list[str]) -> dict[str, dict]:
    """`{sha: {primary, paths}}` of each of `pending` that a trailer on the primary names and no copy
    brought whole (spec 2776). An empty commit declares it, and copies of the same sha add up. A
    path that is the same at both `tips` has nothing left to promote."""
    named = {sha: standing[sha] for sha in pending if sha in standing}
    if not named:
        return {}
    sources: dict[str, list[str]] = {}
    for sha, mine in standing.items():
        for copy in mine:
            sources.setdefault(copy, []).append(sha)
    wanted = {copy for mine in named.values() for copy in mine}
    wanted |= {sha for copy in wanted for sha in sources[copy] if _in_clone_commit(repo, sha)}
    delta, merges = _deltas(repo, wanted)
    found = {}
    differing: set[str] | None = None
    for sha, mine in named.items():
        # an empty commit is someone's declaration; an empty merge says nothing of its own
        if any(copy not in delta and copy not in merges for copy in mine):
            continue
        groups = [[delta.get(s, {}) for s in sources[copy] if s in wanted] for copy in mine]
        had = [delta.get(copy, {}) for copy in mine]
        lost = [copies.left_out(group, [got], globs) for group, got in zip(groups, had)]
        paths = copies.left_out([delta.get(sha, {})], had, globs)
        # of a copy of several commits, only the one that owns a lacked line is in doubt: a later
        # source may have rewritten what this one added
        paths = [p for p in paths if all(
            p in missing and copies.owns(delta.get(sha, {}), group, got, p)
            for missing, group, got in zip(lost, groups, had))]
        if paths and all(lost):
            differing = _differing(repo, *tips) if differing is None else differing
            paths = [p for p in paths if p in differing]
        if paths and all(lost):
            found[sha] = {"primary": mine, "paths": paths}
    return found


def _carried(repo: str, undone: list[tuple[str, str]]) -> set[str]:
    """The inherited trailers of the `undone` commits whose source that commit brought whole: they
    prove no promotion, yet undoing the commit undoes them too (spec 2776)."""
    found = set()
    for sha, text in undone:
        inherited = {s for s in set(TRAILER_RE.findall(text)) - copied_from(repo, text, strict=True)
                     if _in_clone_commit(repo, s)}
        if inherited:
            delta, _ = _deltas(repo, inherited | {sha})
            found |= {s for s in inherited
                      if s in delta and sha in delta and not copies.left_out([delta[s]], [delta[sha]], [])}
    return found


def _reverts(repo: str, release: str, integration: str,
             selective: bool = False) -> tuple[dict[str, list[str]], list[dict]]:
    """`(standing, reverts)`: the shas whose copy, by trailer, the primary still has, each with
    those copies, and every
    revert on either branch, each with the shas and the specs it `hits`.

    What a revert undoes is the commit it names, or all that a merge brought, plus the sources of
    the copies among them; a copy made without the trailer is known by its patch or its subject. A
    revert that is itself a copy follows the integration branch: it takes out only what it names."""
    standing: dict[str, list[str]] = {}
    taken, sources, reverts = set(), set(), []
    span = f"{release}..{integration}"
    ahead: list[list[str]] | None = None
    for on, revs in ((release, release), (integration, span)):
        for sha, body in _messages(repo, "--grep=cherry picked from commit",
                                   "--grep=This reverts commit", revs):
            names, mine = _REVERTS_RE.findall(body), TRAILER_RE.findall(body)
            here = [name for name in names if _in_clone(repo, name)]
            undone = [m for name in here for m in _messages(repo, name, f"^{name}^1")]
            hits = {s for s, _ in undone}
            if on == release and sha not in taken and not sources.intersection(mine):
                for source in copied_from(repo, body, strict=selective):
                    standing.setdefault(source, []).append(sha)
                taken |= hits
                sources |= set() if mine else hits
            if not names:
                continue
            hits = hits.union(*(copied_from(repo, text, strict=selective) for _, text in undone))
            if selective:
                hits |= _carried(repo, undone)
            if on == release and not all(TRAILER_RE.search(text) for _, text in undone):
                ahead = _patches(repo, span) if ahead is None else ahead
                same = {patch for name in here for patch, _ in _patches(repo, name, f"^{name}^1")}
                hits |= {commit for patch, commit in ahead if patch in same}
            reverts.append({"sha": sha, "subject": body.partition("\n")[0], "on": on,
                            "undoes": names, "hits": hits,
                            "specs": {_spec_of_subjects([{"subject": text.partition("\n")[0]}])
                                      for _, text in undone}})
    return standing, reverts


def _bringers(repo: str, tips: tuple[str, str], shas: set[str]) -> dict[str, set[str]]:
    """Of each of `shas`, the specs named by the merges that brought it to either tip: on each line of
    history the first one that names a spec, read as `identify` reads the integration's own merges; by
    its commits' subjects only when they agree."""
    bit = {sha: 1 << at for at, sha in enumerate(sorted(shas))}
    holds: dict[str, tuple[int, int]] = {}   # which of `shas` a commit reaches, and which no merge named yet
    found: dict[str, set[str]] = {sha: set() for sha in shas}
    for line in _read(repo, "rev-list", "--topo-order", "--reverse", "--parents", *tips, "--").splitlines():
        sha, *parents = line.split()
        reached = unnamed = bit.get(sha, 0)
        for parent in parents:
            reached |= holds[parent][0]
            unnamed |= holds[parent][1]
        brought = unnamed & ~holds[parents[0]][0] if len(parents) > 1 else 0
        if brought:
            subject, _, body = _read(repo, "log", "-1", "--format=%s%x1f%b", sha, "--").partition("\x1f")
            commits, _ = _commits(repo, sha, f"^{parents[0]}")
            agree = len({_spec_of_subjects([c]) for c in commits} - {None}) == 1
            spec, _ = identify(subject, body, commits if agree else [])
            if spec:
                unnamed &= ~brought
                for hit in shas:
                    if bit[hit] & brought:
                        found[hit].add(spec)
        holds[sha] = reached, unnamed
    return found


def _history(repo: str, tip: str) -> dict[str, dict]:
    """The graph `tip` reaches, a child before its parent, with the merges' messages; the others
    are read by `_load` where one is asked for."""
    found = {}
    for line in _read(repo, "log", "--topo-order", "--format=%H %P", tip, "--").splitlines():
        sha, *parents = line.split()
        found[sha] = {"parents": parents}
    for sha, body in _bodies(repo, "--merges", tip):
        _keep(found, sha, body)
    return found


def _keep(history: dict, sha: str, body: str) -> None:
    if sha in history:
        history[sha].update(body=body, subject=body.partition("\n")[0])


def _load(repo: str, history: dict, shas) -> None:
    missing = [sha for sha in shas if "body" not in history[sha]]
    if missing:
        for sha, body in _bodies(repo, "--no-walk", "--stdin", stdin="".join(f"{s}\n" for s in missing)):
            _keep(history, sha, body)


def _changes(repo: str, history: dict, shas, paths=(), keep=None) -> dict[str, set]:
    """Of each of `shas`, the `(path, old blob, new blob)` against its first parent, those under
    `paths` when given and those `keep` takes: a commit with none is left out. `diff-tree` with the
    parent named, not `log --diff-merges`, which git 2.30 lacks."""
    lines = [" ".join([sha, *history[sha]["parents"][:1]]) + "\n" for sha in shas]
    # a list too long for a command line is filtered here instead
    wanted = set(paths)
    limit = [f":(literal){path}" for path in paths] if sum(map(len, paths)) < 20000 else []
    found: dict[str, set] = {}
    for start in range(0, len(lines), 500):   # in batches, so only what is kept stays in memory
        code, out, err = _git_run(repo, "diff-tree", "--stdin", "-r", "-z", "--root", "--no-renames",
                                  "--no-abbrev", "--", *limit, stdin="".join(lines[start:start + 500]),
                                  raw=True)
        if code != 0:
            raise _refusal("git-inventory-git-failed",
                           f"git diff-tree failed: {err.strip() or f'exit {code}'}")
        commit, fields = "", iter(out.split("\0"))
        for field in fields:
            if field.startswith(":"):
                _, _, old, new, _ = field.split()
                change = (next(fields), old, new)
                if (not wanted or change[0] in wanted) and (keep is None or keep(change)):
                    found.setdefault(commit, set()).add(change)
            elif field:
                commit = field
    return found


def _reaches(history: dict[str, dict], tip: str, stop: set[str]) -> set[str]:
    """`tip` and its ancestors, short of `stop`."""
    found: set[str] = set()
    todo = [tip]
    while todo:
        sha = todo.pop()
        if sha not in found and sha not in stop and sha in history:
            found.add(sha)
            todo += history[sha]["parents"]
    return found


def _inverse(changes: set) -> set:
    return {(path, new, old) for path, old, new in changes}


def _merges_specs(history: dict[str, dict], tip: str, new: set[str]) -> bool:
    """Whether the first-parent line of `tip`, within `new`, holds a spec's merge: what an integration
    branch looks like once a fast-forward back-merge took its line."""
    while tip in new:
        row = history[tip]
        if len(row["parents"]) > 1 and identify(row["subject"], row["body"], [])[0]:
            return True
        tip = next(iter(row["parents"]), "")
    return False


def _deliveries(repo: str, history: dict[str, dict], release: str,
                integration: str) -> tuple[list[tuple[str, set[str], bool]], dict[str, int]]:
    """`(entries, at)` of the primary's first-parent line, oldest first: each `(commit, what it
    brought, whether that is a promote)`, and of each delivered commit the entry that did. A promote
    is a merge whose second parent is on the integration's first parent, or has spec merges on its
    own; after a fast-forward, a spec's own merge or commit on both lines was delivered too."""
    line = []
    sha = _read(repo, "rev-parse", "--verify", release).strip()
    while sha in history:
        line.append(sha)
        sha = next(iter(history[sha]["parents"]), "")
    shared = set(_read(repo, "rev-list", "--first-parent", integration, "--").split())
    _load(repo, history, shared.intersection(line))
    entries, at, seen = [], {}, set()
    for index, sha in enumerate(reversed(line)):
        row = history[sha]
        new = _reaches(history, sha, seen)
        seen |= new
        promote = len(row["parents"]) > 1 and (
            row["parents"][1] in shared or _merges_specs(history, row["parents"][1], new))
        delivered = new - {sha} if promote else set()
        if not promote and sha in shared and identify(row["subject"], row["body"], [])[0]:
            delivered = new
        entries.append((sha, new, bool(delivered)))
        at.update(dict.fromkeys(delivered, index))
    return entries, at


def _unsaid(repo: str, history: dict, entries: list, at: dict[str, int],
            resolved: set[str], told: set[str], settled) -> list[tuple[str, str, set[str]]]:
    """`(sha, reason, delivered commits it may undo)` of the primary's own entries that may be a
    revert and do not say of what: not `told` already, by naming a delivered commit or a revert."""
    first = min(at.values())
    own = [(index, sha, new) for index, (sha, new, promote) in enumerate(entries)
           if index > first and not promote and not new & told]
    if not own:
        return []
    _load(repo, history, [c for _, _, new in own for c in new])
    mine = _changes(repo, history, [sha for _, sha, _ in own])
    if not mine:
        return []
    # all that can matter of the other commits: the exact inverses, and every change to a path of an
    # own entry that says it reverts
    needed = set().union(*map(_inverse, mine.values()))
    saying = {sha for _, sha, new in own if sha in mine and not new & resolved
              and any(_SAYS_REVERT_RE.search(history[c]["body"]) for c in new)}
    watched = {path for sha in saying for path, _, _ in mine[sha]}
    # what a promote brought as a whole, what each of its commits did, and what came after. A merge
    # inside it is left out: its first-parent diff is what the primary sent back, not a delivery
    single = [c for c in at if len(history[c]["parents"]) == 1]
    theirs = _changes(repo, history, list(dict.fromkeys(
        [sha for index, (sha, _, promote) in enumerate(entries) if promote or index > first] + single)),
        keep=lambda change: change in needed or change[0] in watched)
    brought: list[set] = [set() for _ in entries]
    for commit in single:
        brought[at[commit]] |= theirs.get(commit, set())
    delivered: set = set()   # what the promotes made, up to the entry being read
    shipped: set[str] = set()
    found = []
    mine_at = {index: (sha, new) for index, sha, new in own}
    for index, (sha, new, promote) in enumerate(entries):
        if promote:
            made = brought[index] | theirs.get(sha, set())
            delivered |= made
            shipped |= {path for path, _, _ in made}
        if index not in mine_at or not mine.get(sha):
            continue
        undoing = _inverse(mine[sha])
        touched = {path for path, _, _ in mine[sha]}
        if undoing <= delivered:
            reason = "its diff is the exact inverse of what a promote delivered"
        elif sha in saying and touched & shipped:
            reason = "it says it reverts, names no commit and changes what a promote delivered"
        else:
            continue
        if any(undoing <= theirs.get(later, set()) for later, _, _ in entries[index + 1:]) \
                or settled(sha, {sha}):
            continue
        found.append((sha, reason, set(_changes(repo, history, [c for c in single if at[c] < index],
                                                sorted(touched)))))
    return found


def _ancestor(repo: str, inner: str, outer: str) -> bool:
    if not _in_clone(repo, inner):
        return False
    code, _out, err = _git_run(repo, "merge-base", "--is-ancestor", inner, outer)
    if code not in (0, 1):
        raise _refusal("git-inventory-git-failed", f"git merge-base failed: {err.strip() or f'exit {code}'}")
    return code == 0


def _settle(who: str, shas: list[str]) -> str:
    lines = " ".join(f'-m "(cherry picked from commit {sha})"' for sha in shas)
    return f'`git commit --allow-empty -m "settle {who}" {lines}`'


def _echoes(history: dict, revert: dict, reverts: list[dict]) -> bool:
    """Whether `revert` is a merge whose message repeats what a commit it brought already says."""
    parents = history[revert["sha"]]["parents"]
    if len(parents) < 2:
        return False
    inside = _reaches(history, revert["sha"], _reaches(history, parents[0], set())) - {revert["sha"]}
    said = [name for other in reverts if other["sha"] in inside for name in other["undoes"]]
    return all(any(a.startswith(b) or b.startswith(a) for b in said) for a in revert["undoes"])


def _revert_command(history: dict, shas: list[str]) -> str:
    """The `git revert` that runs as written: a child before its parent, and `-m 1` when a merge is
    among them (git takes it for a commit of one parent too)."""
    order = [sha for sha in history if sha in set(shas)]
    mainline = "-m 1 " if any(len(history[sha]["parents"]) > 1 for sha in order) else ""
    return f"`git revert {mainline}{' '.join(order)}`"


def _undone(repo: str, release: str, integration: str,
            reverts: list[dict]) -> tuple[list[dict], list[dict]]:
    """`(undone, doubtful)`: by spec, what a promote delivered and a revert of the primary's own
    still undoes; and the primary's commits that may undo some of it and do not say which. A revert a
    promote brought is the integration's intent. A later revert of the revert, or a primary commit
    descending from it that names the sha in a `cherry picked` trailer, settles it."""
    history = _history(repo, release)
    entries, at = _deliveries(repo, history, release, integration)
    if not at:
        return [], []
    on = [r for r in reverts if r["on"] == release]
    on = [r for r in on if not _echoes(history, r, on)]
    reverting = {r["sha"] for r in on}
    cancelled: set[str] = set()
    live = []
    for revert in on:   # a child before its parent
        if revert["sha"] not in cancelled:
            cancelled |= revert["hits"] & reverting
            live.append(revert)
    trailed = {sha: body for sha, body in _bodies(repo, "--grep=cherry picked from commit", release)
               if TRAILER_RE.search(body)}
    copies: dict[str, set[str]] = {}

    def named(sha: str) -> set[str]:
        if sha not in copies:
            copies[sha] = copied_from(repo, trailed[sha]) if sha in trailed else set()
        return copies[sha]

    def settled(by: str, shas: set[str]) -> set[str]:
        return {s for d, body in trailed.items() if d != by and shas & set(TRAILER_RE.findall(body))
                and named(d) & shas and by in _reaches(history, d, set()) for s in named(d) & shas}

    order = {sha: index for index, (_, new, _) in enumerate(entries) for sha in new}
    hits: dict[str, list[dict]] = {}
    for revert in live:
        sha = revert["sha"]
        # a copy of the integration's own revert follows the integration, as in `_reverts`
        if sha in at or any(source in at or source not in history and _ancestor(repo, source, integration)
                            for source in named(sha)):
            continue
        undone = {h for h in revert["hits"] if h in at and at[h] < order[sha]
                  and len(history[h]["parents"]) == 1}
        for h in undone - settled(sha, undone):
            hits.setdefault(h, []).append(revert)

    resolved = {r["sha"] for r in on if r["hits"]}
    aimed = {r["sha"] for r in on if r["hits"] & (at.keys() | reverting)}
    unsure = _unsaid(repo, history, entries, at, resolved, aimed | cancelled, settled)

    wanted = set(hits).union(*(commits for _, _, commits in unsure))
    _load(repo, history, wanted | {sha for sha, _, _ in unsure})
    brought = _bringers(repo, (release, integration), wanted) if wanted else {}

    def specs_of(commit: str) -> set[str | None]:
        return brought[commit] or {_spec_of_subjects([history[commit]])}

    rows: dict[str | None, dict] = {}
    for commit in sorted(hits, key=lambda c: (at[c], order[c], history[c]["subject"])):
        for spec in specs_of(commit):
            row = rows.setdefault(spec, {"spec": spec, "reverts": [], "commits": []})
            row["commits"].append({"sha": commit, "subject": history[commit]["subject"]})
            row["reverts"] += [{k: r[k] for k in ("sha", "subject", "undoes")} for r in hits[commit]
                               if r["sha"] not in {seen["sha"] for seen in row["reverts"]}]
    for spec, row in rows.items():
        who = f"spec {spec}" if spec else "the commit"
        row["remedy"] = (
            "merging the integration branch again brings nothing back, the commits are already "
            "ancestors of the primary. To promote it again, on a branch cut from the primary run "
            f"{_revert_command(history, [r['sha'] for r in row['reverts']])} and open its PR. If the "
            f"primary already has it some other way, declare that there: "
            f"{_settle(who, [c['sha'] for c in row['commits']])}")
    doubtful = [{"sha": sha, "subject": history[sha]["subject"], "reason": reason,
                 "specs": sorted({s for c in commits for s in specs_of(c) if s}),
                 "remedy": "a person reads it. If it undid a promote, run "
                           f"{_revert_command(history, [sha])} through a PR; if it did not, declare "
                           f"that on the primary: {_settle('commit ' + sha[:9], [sha])}"}
                for sha, reason, commits in unsure]
    return list(rows.values()), doubtful


def _age_days(iso: str, now: datetime) -> int | None:
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return max(0, (now - when).days)


def build_inventory(repo: str, cfg: dict, flow: dict, remote: str = "origin",
                    now: datetime | None = None) -> dict:
    """The payload of `cq git inventory`; raises `GitFlowRefusal` or `InventoryRefusal`."""
    promotion = resolve_promotion(cfg, flow)
    payload = {"promotion": promotion, "flow": flow["flow"], "remote": remote,
               "integrationBranch": flow["base"] if flow["flow"] == "integration" else None,
               "releaseBranch": flow["releaseBranch"], "range": None,
               "specs": [], "doubtful": [], "unowned": [], "unownedDoubtful": [], "reverted": [],
               "undone": [], "undoneDoubtful": []}
    if flow["flow"] != "integration":
        return payload
    release, integration = f"{remote}/{flow['releaseBranch']}", f"{remote}/{flow['base']}"
    for ref in (release, integration):
        if not _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{ref}").strip():
            raise _refusal("git-inventory-ref-missing", f"`{ref}` is not a fetched ref",
                           ref=ref, remedy=shell_line(["git", "fetch", remote]))
    now = now or datetime.now(timezone.utc)
    payload["range"] = f"{release}..{integration}"
    standing, reverts = _reverts(repo, release, integration, promotion == "selective")
    payload["undone"], payload["undoneDoubtful"] = _undone(repo, release, integration, reverts)
    promoted = set(standing)
    if promotion != "selective":
        promoted |= {line[2:].strip() for line in _read(repo, "cherry", release, integration)
                     .splitlines() if line.startswith("- ")}
    out = _read(repo, "log", "--first-parent", "--reverse", "--format=%x1e%H%x1f%P%x1f%cI%x1f%s%x1f%b",
               f"{release}..{integration}")
    entries: list[dict] = []
    for record in out.split("\x1e"):
        fields = record.strip("\n").split("\x1f")
        if len(fields) < 5 or not fields[0]:
            continue
        sha, parents, date, subject, body = fields[0], fields[1].split(), fields[2], fields[3], fields[4]
        merge = sha if len(parents) > 1 else None
        commits, inner = _commits(repo, *((parents[1], f"^{parents[0]}", f"^{release}") if merge
                                          else ("--no-walk", sha)))
        spec, how = identify(subject, body, commits) if merge else (None, None)
        entries.append({"merge": merge, "date": date, "subject": subject, "commits": commits,
                        "inner": inner, "spec": spec, "how": how})
    owner = {sha: e["spec"] for e in entries
             for sha in (*(c["sha"] for c in e["commits"]), *e["inner"], e["merge"])}
    doubts: dict[str, dict] = {}
    partial: dict[str, dict] = {}
    if promotion == "selective":
        inside = {c["sha"] for e in entries for c in e["commits"]}
        globs = declared_generated(cfg)[0]
        if wide := copies.hides_everything(globs):
            payload["warnings"] = [{"code": "git-inventory-generated-hides-all", "globs": wide,
                                    "message": "shared.git.generated matches every path, so no copy "
                                               "is ever seen to leave a part out: " + " ".join(wide)}]
        partial = _partial(repo, (release, integration), standing, inside, globs)
        promoted -= partial.keys()
        matched = _patch_matches(repo, release, inside - promoted, set(owner))
        doubts = {**{sha: {"primary": found} for sha, found in matched.items()}, **partial}
    in_range = set(owner.values()) - {None}
    why: dict[str, list[dict]] = {}   # the reverts of each spec's history
    hit = {sha for revert in reverts for sha in revert["hits"]}
    named = _bringers(repo, (release, integration), hit) if hit else {}
    for revert in reverts:
        revert["undone"] = in_range & revert["specs"].union(
            (owner.get(sha) for sha in revert["hits"]), *(named[sha] for sha in revert["hits"]))
        revert["specs"] = revert["undone"] | in_range & {owner.get(revert["sha"])}
        for spec in revert["specs"]:
            why.setdefault(spec, []).append(revert)
    reached = {revert["sha"]: revert["specs"] for revert in reverts}
    specs: dict[str, dict] = {}
    carries: dict[str, list[dict]] = {}
    at = 0
    for entry in entries:
        spec = entry["spec"]
        if spec and spec not in specs:
            specs[spec] = {"spec": spec, "identifiedBy": entry["how"], "merge": entry["merge"],
                           "merges": [], "entered": entry["date"],
                           "ageDays": _age_days(entry["date"], now), "commits": [],
                           "promotedCommits": [], "paths": [], "probableDependencies": []}
        if spec:
            specs[spec]["merge"] = entry["merge"]
            specs[spec]["merges"].append({"sha": entry["merge"], "pr": _pr_number(entry["subject"]),
                                          "subject": entry["subject"], "date": entry["date"]})
        unknown = entry["merge"] and not spec
        for c in entry["commits"]:
            c["at"] = at = at + 1
            bearers = reached.get(c["sha"], set()) | ({spec} if spec else set())
            for bearer in bearers:
                carries.setdefault(bearer, []).append(c)
            if not bearers and c["sha"] not in promoted:
                row = {"sha": c["sha"], "subject": c["subject"], "merge": entry["merge"],
                       "reason": "unidentified" if unknown else "single-parent",
                       "remedy": _UNKNOWN_REMEDY if unknown else _SQUASH_REMEDY}
                payload["unowned"].append(row)
    if promotion == "selective" and payload["unowned"]:
        # no verb promotes these, so any equal patch is a doubt, whatever its trailer names
        matched = _patch_matches(repo, release, {u["sha"] for u in payload["unowned"]}, set())
        maybe = {**{sha: {"primary": found} for sha, found in matched.items()},
                 **{u["sha"]: partial[u["sha"]] for u in payload["unowned"] if u["sha"] in partial}}
        payload["unownedDoubtful"] = [
            {**u, **maybe[u["sha"]], "remedy": _remedy(
                repo, 'commit ' + u['sha'][:9], [{"sha": u["sha"], **maybe[u["sha"]]}], [u["sha"]])
                + f"; else {u['remedy']}"}
            for u in payload["unowned"] if u["sha"] in maybe]
        payload["unowned"] = [u for u in payload["unowned"] if u["sha"] not in maybe]
    listed, waiting = [], []
    for spec, row in specs.items():
        there = standing.keys() - partial.keys() if spec in why else promoted
        mine = carries.get(spec, [])
        pending = [c for c in mine if c["sha"] not in there]
        if not pending:
            continue
        row["promotedCommits"] = [c["sha"] for c in mine
                                  if c["sha"] in there and owner[c["sha"]] == spec]
        row["commits"] = [{k: c[k] for k in ("sha", "at", "subject")} for c in pending]
        row["paths"] = sorted({p for c in pending for p in c["paths"]})
        waiting.append((row, pending))
        if spec in why:
            row["reverts"] = [{**{k: r[k] for k in ("sha", "subject", "on", "undoes")},
                               "undoesSpec": spec in r["undone"]} for r in why[spec]]
            row["remedy"] = _REVERTED_REMEDY
            short = [{"sha": c["sha"], **partial[c["sha"]]} for c in pending if c["sha"] in partial]
            if short:
                row["doubts"] = short
                row["remedy"] += ("; " + "; ".join(map(doubt_reason, short)) + ": bring what is "
                                  "missing with the same trailer line, or, if the primary is as it "
                                  f"should be, run {_declare(repo, f'spec {spec}', [d['sha'] for d in short])}")
            payload["reverted"].append(row)
        else:
            row["doubts"] = [{"sha": c["sha"], **doubts[c["sha"]]}
                             for c in pending if c["sha"] in doubts]
            if row["doubts"]:
                row["remedy"] = _remedy(repo, f"spec {spec}", row["doubts"],
                                        [c["sha"] for c in pending])
            (payload["doubtful"] if len(row["doubts"]) == len(pending) else listed).append(row)
    for row, mine in waiting:
        last = {p: c["at"] for c in mine for p in c["paths"]}
        for other, theirs in waiting:
            shared = {p for c in theirs for p in c["paths"] if c["at"] < last.get(p, 0)}
            if shared and other is not row:
                row["probableDependencies"].append({"spec": other["spec"], "paths": sorted(shared)})
    payload["specs"] = listed
    return payload


def undone_in(repo: str, release: str, integration: str,
              selective: bool = False) -> tuple[list[dict], list[dict]]:
    """`_undone` alone, for who asks nothing about what still waits on the integration branch."""
    return _undone(repo, release, integration, _reverts(repo, release, integration, selective)[1])


def doubt_reason(doubt: dict) -> str:
    """One commit's doubt, in the words every refusal uses."""
    there = ", ".join(p[:9] for p in doubt["primary"])
    if "paths" in doubt:
        return (f"{doubt['sha'][:9]} came in part: {there} on the primary names it and left out "
                + ", ".join(doubt["paths"]))
    return f"{doubt['sha'][:9]} has the same patch as {there} on the primary"


def reverted_text(row: dict) -> str:
    """Why a row of `reverted` is refused and how to promote it, with the shas its copy must name."""
    said = [f"{verb} " + ", ".join(f"{r['sha'][:9]} on {r['on']}" for r in row["reverts"]
                                   if r["undoesSpec"] is undone)
            for undone, verb in ((True, "was reverted by"), (False, "brought the revert"))
            if any(r["undoesSpec"] is undone for r in row["reverts"])]
    return (f"spec {row['spec']} {' and '.join(said)}: {row['remedy']}; `commits` of spec {row['spec']}: "
            + " ".join(c["sha"] for c in row["commits"]))


def doubt_text(row: dict) -> str:
    """What is in doubt in a row and the two ways out."""
    matched = "; ".join(map(doubt_reason, row["doubts"]))
    return (f"spec {row['spec']} in doubt, {len(row['doubts'])} of {len(row['commits'])} pending "
            f"commits: {matched}: {row['remedy']}")


def undone_text(row: dict) -> str:
    who = f"spec {row['spec']}" if row["spec"] else "commits of no spec"
    return (f"{who}: a promote was undone on the primary by "
            + ", ".join(r["sha"][:9] for r in row["reverts"]) + " ("
            + " ".join(c["sha"][:9] for c in row["commits"]) + f"): {row['remedy']}")


def doubted_shas(payload: dict) -> str:
    """What `--doubts` prints: one trailer line per commit in doubt, with whose it is."""
    lines = []
    for row in payload["specs"] + payload["doubtful"] + payload["reverted"]:
        subjects = {c["sha"]: c["subject"] for c in row["commits"]}
        lines += [f"(cherry picked from commit {d['sha']})  spec {row['spec']}: {subjects[d['sha']]}"
                  for d in row.get("doubts", [])]
    lines += [f"(cherry picked from commit {u['sha']})  unowned: {u['subject']}"
              for u in payload["unownedDoubtful"]]
    return "\n".join(lines) or "no commit in doubt"


def _human(payload: dict) -> str:
    lines = [f"promotion: {payload['promotion']}", f"range: {payload['range'] or '-'}"]
    lines += [f"warning: {w['message']}" for w in payload.get("warnings", [])]
    for row in payload["specs"]:
        deps = ", ".join(d["spec"] for d in row["probableDependencies"]) or "-"
        lines.append(f"spec {row['spec']}  entered {row['entered'][:10]}  age {row['ageDays']}d  "
                     f"commits {len(row['commits'])}  depends-on? {deps}"
                     + (f"  partial: {len(row['promotedCommits'])} already on the primary"
                        if row["promotedCommits"] else ""))
        if row["doubts"]:
            lines.append(f"doubt: {doubt_text(row)}")
    for row in payload["doubtful"]:
        lines.append(f"doubtful: {doubt_text(row)}")
    for row in payload["reverted"]:
        lines.append(f"reverted: {reverted_text(row)}")
    for row in payload["undone"]:
        lines.append(f"undone: {undone_text(row)}")
    for row in payload["undoneDoubtful"]:
        lines.append(f"doubtful undone: {row['sha'][:9]} {row['subject']} (specs "
                     f"{', '.join(row['specs']) or '-'}): {row['reason']}: {row['remedy']}")
    for row in payload["unowned"]:
        lines.append(f"unowned: {row['sha'][:7]} {row['subject']} ({row['reason']})")
    for row in payload["unownedDoubtful"]:
        lines.append(f"doubtful unowned: {row['sha'][:9]} {row['subject']}: {doubt_reason(row)}: "
                     f"{row['remedy']}")
    if not any(payload[k] for k in ("specs", "doubtful", "unowned", "unownedDoubtful", "reverted",
                                    "undone", "undoneDoubtful")):
        lines.append("nothing on the integration branch is missing from the primary")
    return "\n".join(lines)


def cmd_inventory(args) -> int:
    from quenching.git.base import branch_flow
    cwd = os.getcwd()
    code, top, _err = _git_run(cwd, "rev-parse", "--show-toplevel")
    if code != 0 or not top.strip():
        return emit_err(args.json, {"code": "git-inventory-no-repo", "exit": REFUSAL,
                                    "message": "not inside a git repository"})
    repo = top.strip()
    cfg = load_config(repo, detect_provider_info=False)
    remote = getattr(args, "remote", None) or "origin"
    try:
        flow = branch_flow(repo, cfg, remote=remote)
        payload = build_inventory(repo, cfg, flow, remote)
    except (GitFlowRefusal, InventoryRefusal) as exc:
        return emit_err(args.json, exc.err)
    emit(args.json, {"ok": True, **payload},
         doubted_shas(payload) if getattr(args, "doubts", False) else _human(payload))
    return OK
