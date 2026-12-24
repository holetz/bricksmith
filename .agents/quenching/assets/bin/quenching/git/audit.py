"""`cq git audit` — the facts the `spec-verifier` agent checks inside a spec's worktree, read with a
fixed argv so the agent needs no `Bash(git …)` grant at all.

A wildcard grant such as `Bash(git -C * status:*)` admits any git command that merely ends in
`status` — `branch -D`, `clean -fdx`, `-c core.fsmonitor=<cmd>` — and `git log:*` admits
`--output=<file>`. Here the agent names a worktree and refs; every git invocation is built in this
module, refs are resolved to commits before use, and the repository's own config cannot run a
command during the read: the `filter.<x>` drivers it declares are blanked before `status` through
`GIT_CONFIG_COUNT`, which carries a key containing `=` that `-c key=value` would split, and `status`
does not descend into submodules (their own config is not ours to blank); every diff and show
read carries `--no-ext-diff --no-textconv`, so neither `diff.external` nor a `diff.<x>.textconv`
driver runs; `log.showSignature` is forced off so `gpg.program` never runs; and a partial clone's lazy fetch is off
(`GIT_NO_LAZY_FETCH`, and `GIT_ALLOW_PROTOCOL` empty refuses every transport), so a missing blob
or an absent `--sha` never runs `core.sshCommand` or any other transport the config names.
`rewrites` and `reflog` are evidence of what the worker did not erase, not proof against a worker with
`Bash`: `git reflog delete` or `expire` removes the entries and the payload then reads empty with
`complete: true`. The audit, like check 9 of the spec-verifier, catches the widening a worker that follows the
protocol makes by mistake; it is not a sandbox against one who evades it on purpose (a worker with
free `Bash` writes outside any diff anyway). A REPORT only, exit 0 on any facts, and a read that failed is
an entry of the payload's `errors` (`complete: false`), never an empty list; judging them is the spec-verifier's.
An agent, command or skill is read under `.claude/`, under `quenching/` and `integrations/<one segment>/`, and under every
plugin root the base or the tip declares (a `.claude-plugin/plugin.json`, a relative `source` of a
`.claude-plugin/marketplace.json`, and the component paths either names), never by an `agents/` at
any depth, so an OKF standard filed under `standards/agents/` is no grant. A file a CI root of the
base or the tip includes (GitLab `include`, top level or under a job's `trigger:`, Azure `template:`,
`@self` included, GitHub `uses: ./`, where `./` is the whole repository), transitively, is
surface like the root itself. An Azure pipeline is also recognized by its content, since its path is
free, and a changed YAML file that cannot be ruled out as one is listed as unknown. `generated` is the part of `changed` that is a byte-for-byte copy of its
source file, same mode (a regular file on both sides, or absent from both): under a module the
BASE's `quenching/assets/modules.json` declares (same relative path), or a file of the
`quenching-guard` package the deploy installs, against the source the deploy declares
(`common/opencode_guard.py`, the folder chosen by the BASE). Derived outputs that are no copy are
never in it.
`concluded` is the part of `changed` only commits titled `<branch>: conclude …` touched, the same
over another branch of the same spec id, or `<type>(<scope>): conclude …` on a type-prefixed branch.
`renamed` is the `{from, to}` of every path the branch's own commits renamed within one folder and
that is still in `changed` (a migration renumbered by a sync with the base), the chain collapsed to
its first origin. `probes` is `{lines, threshold, required}`: the lines `base...tip` adds or removes
outside tests, changelogs and deploy copies (`generated` plus the files the BASE's deploy manifest
lists), and whether that reaches `PROBE_LINES`, where the spec-verifier owes behavior probes; both
are `null` when the read fails. Nothing here executes the
audited branch's code: the gate is certified by CI before the merge, never by this verb."""
from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import shlex
import subprocess
from quenching.common.azure_yaml import (PIPELINE, UNKNOWN, classify, dynamic_refs, is_yaml, may_name,
                                         template_refs)
from quenching.common.git import SAFE, git_timeout_s, path_text, status_lines, _git_run
from quenching.common.jsonc import jsonc_loads, jsonc_significant
from quenching.common.opencode_guard import (GUARD_FILES, GUARD_PAYLOAD, GUARD_SOURCES,
                                             OPENCODE_PLUGIN)
from quenching.common.output import emit, refuse
from quenching.common.workref import is_conclude
from quenching.common.worktree_list import worktree_list

FILTER_KEY = re.compile(r"^filter\.(.+)\.(clean|smudge|process)$", re.S)
NO_FETCH = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}


def _run(cwd: str, *argv: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    """One read. With no `env` the lazy fetch is still off: a caller that forgot to pass the inert
    environment (`cq git worktree`, `push`, through `_commit`) never reaches a transport."""
    code, out, _err = _git_run(cwd, *SAFE, *argv, env=env or {**os.environ, **NO_FETCH})
    return code, out


def _read(cwd: str, env: dict[str, str] | None, cache: dict | None, *argv: str) -> tuple[int, str, str]:
    """One read under `SAFE`, answered once per audit when a `cache` is passed: the same argv
    against the same repository state is the same answer, so a fact several checks need (a tree
    listing, a blob, the module manifest, a reflog) costs one process, never one per reader. A
    failure is cached too, and every reader still appends its own `errors` entry from it."""
    if cache is None:
        return _git_run(cwd, *SAFE, *argv, env=env)
    if argv not in cache:
        cache[argv] = _git_run(cwd, *SAFE, *argv, env=env)
    return cache[argv]


def _lines(cwd: str, *argv: str, env: dict[str, str] | None = None,
           errors: list[dict] | None = None, cache: dict | None = None) -> list[str]:
    """The non-empty stdout lines of one read. A read that FAILS (non-zero exit, a timeout, no git)
    is not an empty list: it is appended to `errors` as `{read, code, message}` so the payload says
    the fact is unknown. Without `errors` the caller opted out of that and gets `[]`."""
    code, out, err = _read(cwd, env, cache, *argv)
    if code != 0:
        if errors is not None:
            errors.append(_error(argv, code, err))
        return []
    return [line for line in out.splitlines() if line]


def _status(cwd: str, env: dict[str, str], errors: list[dict]) -> list[str]:
    """The porcelain status, read with `-z`: one line per entry, its path as it is on disk."""
    argv = ("status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=all")
    code, out, err = _git_run(cwd, *SAFE, *argv, env=env, raw=True)
    if code != 0:
        errors.append(_error(argv, code, err))
        return []
    return status_lines(out)


def _names(cwd: str, *argv: str, env: dict[str, str], errors: list[dict]) -> list[str]:
    """The paths a `--name-only -z` read lists, each as it is on disk."""
    code, out, err = _git_run(cwd, *SAFE, *argv, env=env, raw=True)
    if code != 0:
        errors.append(_error(argv, code, err))
        return []
    return [path_text(p) for p in out.split("\0") if p]


def _paths(cwd: str, rng: str, env: dict[str, str], errors: list[dict]) -> list[str]:
    """The paths a range changes, read with `-z` so a non-ASCII path arrives raw, never quoted."""
    code, out, err = _git_run(cwd, *SAFE, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "--no-renames", rng, env=env)
    if code != 0:
        errors.append(_error(("diff", "--name-only"), code, err))
        return []
    return [p for p in out.split("\0") if p]


RAW = ("diff", "--no-ext-diff", "--no-textconv", "--raw", "-z", "--no-renames")


def _raw(cwd: str, rng: str, env: dict[str, str], cache: dict) -> list[tuple[str, str]] | None:
    """`(raw header, path)` of every path a range changes, from ONE `diff --raw -z`: the changed
    paths, their status letters and their new modes all read from it. `None` when the read fails,
    and each reader then repeats its own read so the failure lands in `errors` under its own name."""
    code, out, _err = _read(cwd, env, cache, *RAW, rng)
    if code != 0:
        return None
    fields = out.split("\0")
    return [(fields[i], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]


PATCH = ("diff", "--no-ext-diff", "--no-textconv", "--text", "-U0", "--no-renames")


def _patch(cwd: str, rng: str, path: str, env: dict[str, str], cache: dict,
           changed: list[str]) -> tuple[int, str, str]:
    """The `-U0` patch of one path of `rng`, exactly the text `diff <rng> -- <path>` prints. All the
    paths' patches come from ONE `diff` split at its `diff --git` headers, one block per changed
    path in the order `--raw` lists them; any doubt (the read fails, the block count is not the
    path count, the path is not among them) falls back to the per-path read."""
    key = ("patch", rng)
    if key not in cache:
        blocks = None
        code, out, _err = _read(cwd, env, cache, *PATCH, rng)
        if code == 0:
            parts = [b for b in re.split(r"(?m)^(?=diff --git )", out) if b]
            if len(parts) == len(changed):
                blocks = dict(zip(changed, parts))
        cache[key] = blocks
    blocks = cache[key]
    if blocks is not None and path in blocks and changed.count(path) == 1:
        return 0, blocks[path], ""
    return _git_run(cwd, *SAFE, *PATCH, rng, "--", path, env=env)


def _prefetch(cwd: str, env: dict[str, str] | None, cache: dict, specs: list[str]) -> None:
    """Fill the `show --no-textconv <spec>` answers of every `rev:path` in `specs` from ONE
    `cat-file --batch`, in the cache `_read` consults: the text a `show` would print (universal
    newlines, undecodable bytes replaced) for a blob, a missing answer for a path the revision
    lacks. Whatever is not certain (the read fails, an ambiguous name, a tree) is left out, and its
    reader asks `show` itself. Only readers that ignore git's message for a missing path ask for this."""
    want = [s for s in dict.fromkeys(specs)
            if ("show", "--no-textconv", s) not in cache and "\n" not in s and "\r" not in s]
    if not want:
        return
    try:
        proc = subprocess.run(["git", *SAFE, "cat-file", "--batch"], capture_output=True, cwd=cwd, env=env,
                              input="".join(f"{s}\n" for s in want).encode("utf-8"),
                              timeout=git_timeout_s())
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    if proc.returncode != 0:
        return
    data, pos, found = proc.stdout, 0, {}
    for spec in want:
        end = data.find(b"\n", pos)
        if end < 0:
            return
        head = data[pos:end].decode("utf-8", "replace")
        pos = end + 1
        if head.endswith(" missing"):
            found[spec] = (128, "", f"fatal: {spec} is missing")
            continue
        fields = head.split(" ")
        if len(fields) != 3 or not fields[2].isdigit():
            return                       # not the shape the protocol promises: trust none of it
        size = int(fields[2])
        if fields[1] == "blob":
            text = data[pos:pos + size].decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            found[spec] = (0, text, "")
        pos += size + 1
    for spec, answer in found.items():
        cache[("show", "--no-textconv", spec)] = answer


def _commits(cwd: str, refs: list[str], env: dict[str, str]) -> list[str | None] | None:
    """`_commit` of every ref from ONE `cat-file --batch-check`; `None` when the read fails or a ref
    cannot ride a line-based protocol, and the caller then asks per ref."""
    if any("\n" in r or "\r" in r for r in refs):
        return None
    asked = [r for r in refs if r and not r.startswith("-")]
    code, out, _err = _git_run(cwd, *SAFE, "cat-file", "--batch-check",
                               stdin="".join(f"{r}^{{commit}}\n" for r in asked), env=env)
    lines = out.split("\n")
    if code != 0 or len(lines) != len(asked) + 1:
        return None
    answers = {}
    for ref, line in zip(asked, lines):
        fields = line.split(" ")
        answers[ref] = fields[0] if len(fields) == 3 and fields[1] == "commit" else None
    return [answers.get(r) for r in refs]


def _error(argv: tuple[str, ...], code: int, err: str) -> dict:
    lines = [line for line in (err or "").strip().splitlines() if line.strip()]
    return {"read": " ".join(argv[:2]), "code": code, "message": lines[0] if lines else ""}


def _reflog(cwd: str, ref: str, env: dict[str, str] | None = None,
            errors: list[dict] | None = None, cache: dict | None = None,
            branch: str | None = None, omitted: list[int] | None = None) -> list[str]:
    """The reflog entries of `ref` that MOVED it, newest first. The check judges movement, not
    message: an entry whose sha equals the next older entry's moved nothing and is dropped whatever
    it says (`git merge --abort` logs `reset: moving to HEAD`); every other entry stays, and one
    with an empty message (`git update-ref` without `-m`) reads `(no reflog message) <old>..<new>`,
    so a rewrite made silently is still seen. The oldest entry is the ref's creation and stays.
    With `branch`, the part older than the switch keeps only its amend, reset and rebase entries (see
    `_slot_view`); the count of entries left out is appended to `omitted` when one is given."""
    entries = [(line.split(" ", 1) + [""])[:2]
               for line in _lines(cwd, "reflog", "show", "--format=%H %gs", ref, env=env, errors=errors,
                                  cache=cache)]
    if not entries and errors is not None:   # a live ref always has its creation entry: none means expired or never logged
        errors.append(_error(("reflog", "show", ref), 0, "reflog empty or expired: the ref's history is unknown, not clean"))
    shown, forced = list(range(len(entries))), set()
    if branch is not None:
        # `ref` is `HEAD`: a slot is reused, so what precedes the last switch onto `branch` is another
        # spec's history. The switch entry stays as the oldest anchor. No switch found, or one that
        # discards the branch's own commits (a rewrite signal), keeps the whole reflog.
        held = {line.split(" ", 1)[0] for line in
                _lines(cwd, "reflog", "show", "--format=%H %gs", f"refs/heads/{branch}", env=env,
                       cache=cache)}
        since = _since_switch(entries, branch, held)
        if len(since) < len(entries) and not _discarded_by_switch(cwd, entries, len(since), branch, env, errors):
            shown, forced = _slot_view(entries, len(since))
    kept = []
    for i in shown:
        sha, subject = entries[i]
        older = entries[i + 1][0] if i + 1 < len(entries) else None   # movement is judged on the raw reflog
        if older == sha and i not in forced:
            continue
        kept.append(subject or f"(no reflog message) {(older or '')[:12]}..{sha[:12]}")
    if omitted is not None:
        omitted.append(len(entries) - len(kept) if branch is not None else 0)
    return kept


_REWRITE_SUBJECT = re.compile(r"(commit \(amend\)|reset:|rebase)")


def _slot_view(entries: list[list[str]], c: int) -> tuple[list[int], set[int]]:
    """The `HEAD` entries of a reused slot, newest first, with the switch onto the branch at index `c`.
    Everything up to the switch stays. Of the older part only the amend, reset and rebase entries that
    MOVED `HEAD` (judged against the raw next entry) stay, each with the nearest older
    `checkout: moving` entry (the branch it happened on); the rest is another spec's routine history.
    Returns the indexes shown and the subset kept whatever its movement (the checkout entries)."""
    keep: set[int] = set()
    forced: set[int] = {c}                            # the switch is the anchor and stays
    for j in range(c + 1, len(entries)):
        sha, subject = entries[j]
        if not _REWRITE_SUBJECT.match(subject):
            continue
        if j + 1 < len(entries) and entries[j + 1][0] == sha:
            continue                                  # a reset that moved nothing
        keep.add(j)
        for k in range(j + 1, len(entries)):
            if entries[k][1].startswith("checkout: moving"):
                keep.add(k)
                forced.add(k)
                break
    return list(range(c + 1)) + sorted(keep), forced


def _since_switch(entries: list[list[str]], branch: str, held: set[str]) -> list[list[str]]:
    """The `HEAD` reflog entries (newest first) that belong to the audited branch's life: those newer
    than the last `checkout: moving from <x> to <branch>` whose new sha the branch ref itself held
    (`held`, the shas of its own reflog). A slot is reused across specs, so what came before that
    switch is another branch's history. A forged subject whose sha the branch never held is no
    boundary, so a hand-made move cannot hide what precedes it. No such switch keeps every entry."""
    want = "checkout: moving from "
    for i, (sha, subject) in enumerate(entries):
        if subject.startswith(want) and subject.endswith(f" to {branch}") and sha in held:
            return entries[:i]
    return entries


def _on_branch(entries: list[list[str]], i: int, branch: str) -> bool:
    """Whether the old-part rewrite at `i` happened on `branch`: the nearest older `checkout: moving`
    entry moved onto it; with none older, the next newer one leaves it. `checkout --orphan` and
    `branch -m` change the branch with no checkout entry, so a root commit or a rename of `branch`
    before that newer checkout keeps the rewrite: its `from` no longer names where it happened."""
    for _sha, subject in entries[i + 1:]:
        if subject.startswith("checkout: moving"):
            return subject.endswith(f" to {branch}")
    for _sha, subject in reversed(entries[:i]):
        if subject.startswith(("commit (initial)", f"Branch: renamed refs/heads/{branch} to ")):
            return True
        if subject.startswith("checkout: moving"):
            return subject.startswith(f"checkout: moving from {branch} to ")
    return True


def _own_commits(entries: list[list[str]], branch: str) -> set[str]:
    """The shas `HEAD` committed while it sat on `branch`, read from the `HEAD` reflog (newest first)
    by following the `checkout: moving from <x> to <y>` subjects. Before the first checkout the
    current branch is that checkout's `<x>`, or `branch` itself when there is none: a worktree
    starts on the branch it was cut for."""
    ordered = entries[::-1]
    current = branch
    for _sha, subject in ordered:
        m = re.match(r"checkout: moving from (.+) to .+$", subject)
        if m:
            current = m.group(1)
            break
    own = set()
    for sha, subject in ordered:
        m = re.match(r"checkout: moving from .+ to (.+)$", subject)
        if m:
            current = m.group(1)
        elif subject.startswith("commit") and current == branch:
            own.add(sha)
    return own


def _discarded_by_switch(cwd: str, entries: list[list[str]], i: int, branch: str,
                         env: dict[str, str] | None, errors: list[dict] | None) -> str:
    """The switch onto `branch` at entry `i` is a slot's boundary, but one that throws the branch's own
    commits away (`checkout --detach; branch -D X; checkout -b X <older>`) is a rewrite: where `HEAD`
    stood before the switch descends strictly from where it lands and some commit between them was
    made on `branch`. A previous branch ahead of the landing point owns its commits, so it is no
    finding. Returns the item for `rewrites.head`, or `""`."""
    if i + 1 >= len(entries):
        return ""
    new, old = entries[i][0], entries[i + 1][0]
    if new == old:
        return ""
    code, out, err = _git_run(cwd, *SAFE, "rev-list", f"{new}..{old}", env=env)
    if code != 0:
        if errors is not None:
            errors.append(_error(("rev-list",), code, err))
        return ""
    between = set(out.split())
    if not between:
        return ""
    dropped = between & _own_commits(entries, branch)
    if not dropped:
        return ""
    return (f"{entries[i][1]} {old[:12]}..{new[:12]} (discards {len(dropped)} commit(s) of {branch})")


def _ancestors(cwd: str, env: dict[str, str] | None, pairs: list[tuple[str, str]]) -> dict | None:
    """`{(older, newer): whether older is an ancestor of newer}` for every pair, from two reads in
    place of one `merge-base --is-ancestor` per pair: the octopus merge base X of every sha is an
    ancestor of all of them, so `rev-list --parents` of the shas minus X lists every commit that
    can matter; an `older` outside that list is X or below it, hence an ancestor of every sha, and
    one inside it is found by walking the listed parents of `newer`. `None` when any read fails or
    the shas share no ancestor: the caller then asks per pair, and its own errors stand."""
    shas = sorted({s for pair in pairs for s in pair})
    code, out, _err = _git_run(cwd, *SAFE, "merge-base", "--octopus", *shas, env=env)
    base = out.strip()
    if code != 0 or not base:
        return None
    code, out, _err = _git_run(cwd, *SAFE, "rev-list", "--parents", "--stdin",
                               stdin="".join(f"{s}\n" for s in shas) + f"^{base}\n", env=env)
    if code != 0:
        return None
    parents = {(f := line.split())[0]: f[1:] for line in out.splitlines() if line.strip()}
    answer = {}
    for older, newer in pairs:
        if older == newer or older not in parents:
            answer[(older, newer)] = True
            continue
        seen, todo, found = set(), [newer], False
        while todo and not found:
            cur = todo.pop()
            if cur == older:
                found = True
            elif cur not in seen:
                seen.add(cur)
                todo += [p for p in parents.get(cur, ()) if p in parents]
        answer[(older, newer)] = found
    return answer


def _prime_ancestry(cwd: str, env: dict[str, str] | None, cache: dict, refs: list[str]) -> None:
    """The ancestry of every reflog move of `refs` in two reads, kept in the cache for `_rewrites`;
    two moves or fewer cost no more asked one by one, so nothing is primed then."""
    moves = []
    for ref in refs:
        code, out, _err = _read(cwd, env, cache, "reflog", "show", "--format=%H %gs", ref)
        shas = [line.split(" ", 1)[0] for line in out.splitlines() if line] if code == 0 else []
        moves += [(shas[i + 1], shas[i]) for i in range(len(shas) - 1) if shas[i + 1] != shas[i]]
    moves = sorted(set(moves))
    if len(moves) >= 3:
        answers = _ancestors(cwd, env, moves)
        if answers is not None:
            cache[("ancestry",)] = answers


def _rewrites(cwd: str, ref: str, env: dict[str, str] | None = None,
              errors: list[dict] | None = None, branch: str | None = None,
              cache: dict | None = None) -> list[str]:
    """The reflog moves of `ref` that are not fast-forwards: the older sha is not an ancestor of the
    newer one. The verdict is the graph's, so a rewrite made with no message or a forged one
    (`update-ref -m "commit: tidy"`) is still listed. The oldest entry is the creation and has no
    older sha, so it is never one. Each item reads `<subject or (no reflog message)> <old>..<new>`.
    With `branch`, `ref` is `HEAD` and the whole reflog counts, so an old amend, reset or rebase
    stays; at or before the last switch onto that branch (`_since_switch`) only the amend, reset and
    rebase entries made on it (`_on_branch`) count: the rest is no rewrite, or another branch's."""
    entries = [(line.split(" ", 1) + [""])[:2]
               for line in _lines(cwd, "reflog", "show", "--format=%H %gs", ref, env=env, cache=cache)]
    boundary = len(entries)
    discarded = ""
    if branch is not None:
        held = {line.split(" ", 1)[0] for line in
                _lines(cwd, "reflog", "show", "--format=%H %gs", f"refs/heads/{branch}", env=env,
                       cache=cache)}
        boundary = len(_since_switch(entries, branch, held))
        discarded = ""
        if boundary < len(entries):
            discarded = _discarded_by_switch(cwd, entries, boundary, branch, env, errors)
    found = []
    if branch is not None and discarded:
        found.append(discarded)
    moves = [(entries[i + 1][0], sha) for i, (sha, _s) in enumerate(entries[:-1]) if entries[i + 1][0] != sha]
    primed = (cache or {}).get(("ancestry",))   # the answers `_prime_ancestry` read for every ref at once
    batched = primed if primed is not None and all(m in primed for m in moves) else None
    for i, (sha, subject) in enumerate(entries[:-1]):
        older = entries[i + 1][0]
        if older == sha:
            continue
        if i >= boundary:
            if not _REWRITE_SUBJECT.match(subject):
                continue                          # the older part counts only its amend, reset and rebase entries
            if not _on_branch(entries, i, branch):
                continue                          # another spec's rewrite: history in `reflog.head`, no finding
        if batched is not None:
            if not batched[(older, sha)]:
                found.append(f"{subject or '(no reflog message)'} {older[:12]}..{sha[:12]}")
            continue
        code, _out, err = _git_run(cwd, *SAFE, "merge-base", "--is-ancestor", older, sha, env=env)
        if code > 1:
            if errors is not None:
                errors.append(_error(("merge-base", "--is-ancestor"), code, err))
            continue
        if code == 1:
            found.append(f"{subject or '(no reflog message)'} {older[:12]}..{sha[:12]}")
    return found


def _registered(cwd: str, path: str) -> bool:
    want = os.path.realpath(path)
    return any(os.path.realpath(tree["path"]) == want for tree in worktree_list(cwd))


def _commit(cwd: str, ref: str, env: dict[str, str] | None = None) -> str | None:
    if not ref or ref.startswith("-"):
        return None
    code, out = _run(cwd, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}",
                     env=env)
    return out.strip() if code == 0 and out.strip() else None


def _branch_ok(cwd: str, branch: str) -> bool:
    if branch.startswith("-"):
        return False
    return _run(cwd, "check-ref-format", "--branch", branch)[0] == 0


def _checked_out(worktree: str) -> str | None:
    """The branch checked out in `worktree`, or `None` on a detached HEAD."""
    code, out = _run(worktree, "symbolic-ref", "--quiet", "HEAD")
    ref = out.strip()
    return ref.removeprefix("refs/heads/") if code == 0 and ref.startswith("refs/heads/") else None


def _strip_remote(base: str, remote: str) -> str:
    """`<remote>/<branch>` names the same base as `<branch>`: the fetch is of `refs/heads/<branch>`,
    so the remote prefix the project's standards use is dropped before it is built."""
    prefix = f"{remote}/"
    return base[len(prefix):] if base.startswith(prefix) and len(base) > len(prefix) else base


def _inert_env(cwd: str, errors: list[dict] | None = None) -> dict[str, str]:
    """The environment every read of this verb runs under: the lazy fetch off, and every
    `filter.<x>` driver the repository config declares blanked as a `GIT_CONFIG_COUNT` pair, so the
    status cannot run one against the branch's `.gitattributes` whatever `<x>` contains.
    `required` is cleared too: a required filter with no command would die instead of being
    skipped. The pairs are appended after any the caller already passes."""
    env = {**os.environ, **NO_FETCH}
    code, out = _run(cwd, "config", "-z", "--name-only", "--get-regexp",
                     r"^filter\..*\.(clean|smudge|process)$", env=env)   # 1: no such key, a fact
    if code not in (0, 1) and errors is not None:   # the filter list is unknown, not empty
        errors.append(_error(("config", "--get-regexp"), code, "filter config unreadable: the drivers could not be blanked"))
    try:
        n = int(env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        n = 0
    for key in out.split("\0") if code == 0 else []:
        m = FILTER_KEY.match(key)
        if m:
            for k, v in ((key, ""), (f"filter.{m.group(1)}.required", "false")):
                env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = k, v
                n += 1
    env["GIT_CONFIG_COUNT"] = str(n)
    return env


LOADED_ROOT = r"^(?:(?:.*/)?(?:\.claude|\.agents)/|(?:.*/)?(?:quenching|integrations/[^/]+)/)?"   # where the host loads agents, commands and skills from
FRONTMATTER_GRANT = re.compile(LOADED_ROOT + r"(?:(?:agents|commands)/.+\.md|skills/.+/skill\.md)$", re.I)
AGENT = re.compile(LOADED_ROOT + r"agents/.+\.md$", re.I)
MANIFEST = re.compile(r"(?:^|/)\.(?:claude|codex)-plugin/(plugin|marketplace)\.json$")
COMPONENT_KEYS = ("agents", "commands", "skills")
SURFACE_KEYS = ("hooks", "mcpServers", "lspServers")   # a path a manifest declares here is surface
SYMLINK = "120000"
SETTINGS_AT = r"(?:^|/)(?:\.claude|\.agents)/settings[^/]*\.json$"   # an alternation, never the literal: the Codex translation rewrites it
SETTINGS = re.compile(SETTINGS_AT)
# OpenCode, singular and plural folders: the config it merges, the code it loads, and the markdown
# whose frontmatter or `!`cmd`` lines grant something.
OPENCODE_CONFIG_AT = r"(?:^|/)opencode\.jsonc?$"
OPENCODE_CONFIG = re.compile(OPENCODE_CONFIG_AT)
OPENCODE_CODE = re.compile(r"(?:^|/)\.opencode/(?:plugins?|tools?)/.+\.[cm]?[jt]sx?$")
OPENCODE_PROMPT = re.compile(r"(?:^|/)\.opencode/(?:(?P<agent>agents?/.+|modes?/[^/]+)|commands?/.+)\.md$", re.I)
SURFACE = re.compile(r"^\.github/(?:workflows|actions)/|" + SETTINGS_AT + r"|(^|/)hooks/"
                     r"|(^|/)\.(?:claude|codex)-plugin/[^/]+\.json$|(^|/)\.(mcp|lsp)\.json$"
                     r"|(^|/)(?:\.gitlab-ci|bitbucket-pipelines)\.ya?ml$"
                     r"|(?:^|/)azure-pipelines[^/]*\.ya?ml$"
                     r"|(^|/)\.(?:circleci|buildkite)/"
                     r"|(^|/)\.opencode/plugins?/(?!(?:[^/]+/)*README\.md$)")   # OpenCode runs what sits there
# Kept apart from `SURFACE`: OpenCode's rules only ever add to what that one lists.
OPENCODE_SURFACE = re.compile(r"(^|/)\.opencode/(?:plugins?|tools?)/(?!(?:[^/]+/)*README\.md$)"
                              r"|(^|/)\.opencode/package\.json$|" + OPENCODE_CONFIG_AT)
# What OpenCode reads with a frontmatter besides its agents and commands, and what it loads at all.
SKILL_FILE = re.compile(r"(?:^|/)skill\.md$|(?:^|/)\.(?:opencode|claude|agents)/skills?/.+\.md$", re.I)
OPENCODE_ENTRY = re.compile(r"(?:^|/)\.opencode(?:/|$)|" + OPENCODE_CONFIG_AT)
PROSE_KEYS = frozenset(("description", "version", "keywords", "author", "license", "homepage",
                        "repository", "category"))   # a manifest value no host executes, proved by its exact path
MARKETPLACE_PROSE = frozenset(("owner",))


def _prose_only(old, new, marketplace: bool) -> bool:
    """True when two parsed manifests differ ONLY in the value of a prose key at an exact path: the
    top level, `plugins[i]` (by index, so a reorder is a change) and, for a marketplace, `owner` and
    `metadata.description`/`metadata.version`. A key added or removed, any other key, any other
    shape: False, and the caller reads the diff by line as before."""
    def same(a, b, prose, nested=None) -> bool:
        if not (isinstance(a, dict) and isinstance(b, dict)) or a.keys() != b.keys():
            return False
        for key in a:
            if key in prose:
                continue
            if nested and key in nested:
                if not nested[key](a[key], b[key]):
                    return False
            elif a[key] != b[key]:
                return False
        return True

    def plugins(a, b) -> bool:
        return (isinstance(a, list) and isinstance(b, list) and len(a) == len(b)
                and all(same(x, y, PROSE_KEYS) for x, y in zip(a, b)))

    def metadata(a, b) -> bool:
        return same(a, b, frozenset(("description", "version")))

    if not marketplace:
        return same(old, new, PROSE_KEYS)
    return same(old, new, PROSE_KEYS | MARKETPLACE_PROSE, {"plugins": plugins, "metadata": metadata})


GRANT_KEYS = ("tools", "allowed-tools")
DENY_KEYS = ("disallowedTools",)
DOCS = re.compile(r"^docs/")


def _declared(base: str, value) -> list[str]:
    """The relative paths a manifest field names (a string or a list of strings), joined to `base`
    and normalized; one that leaves the repository is dropped."""
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    out = []
    for item in items:
        if not isinstance(item, str) or not item.strip() or item.startswith("/"):
            continue
        path = posixpath.normpath(posixpath.join(base, item))
        if path != ".." and not path.startswith("../"):
            out.append("" if path == "." else path)
    return out


def _plugin_components(root: str, manifest) -> list[tuple[str, str]]:
    """`(kind, prefix)` for one plugin root: its default `agents/`, `commands/`, `skills/` and every
    component path its manifest entry declares (a `.md` path is one file, anything else a folder),
    plus `("surface", path)` for every path it declares under `SURFACE_KEYS` (the path itself and
    anything under it)."""
    prefix = f"{root}/" if root else ""
    found = [(kind, prefix + kind + "/") for kind in COMPONENT_KEYS]
    if isinstance(manifest, dict):
        for kind in COMPONENT_KEYS:
            for path in _declared(root, manifest.get(kind)):
                found.append((kind, path if path.lower().endswith(".md") else (f"{path}/" if path else "")))
        for key in SURFACE_KEYS:
            found += [("surface", path) for path in _declared(root, manifest.get(key)) if path]
    return found


def _plugin_roots(cwd: str, revs: tuple[str, ...], env: dict[str, str],
                  errors: list[dict], cache: dict | None = None) -> list[tuple[str, str]]:
    """Every `(kind, prefix)` a plugin of the base or the tip loads agents, commands and skills from,
    whatever the path's shape: a folder holding `.claude-plugin/plugin.json` is a root even when its
    JSON does not parse (only the declared component paths are lost then), and so is every relative
    `source` of a `.claude-plugin/marketplace.json` (under `metadata.pluginRoot` when set). A tree
    that cannot be listed is an `errors` entry: the roots are unknown, never empty."""
    found: list[tuple[str, str]] = []
    for rev in revs:
        code, out, err = _read(cwd, env, cache, "ls-tree", "-r", "--name-only", "-z", rev)
        if code != 0:
            errors.append(_error(("ls-tree", rev), code, err))
            continue
        for path in out.split("\0"):
            m = MANIFEST.search(path)
            if not m:
                continue
            here = posixpath.dirname(posixpath.dirname(path))
            code, text, _e = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
            try:
                data = json.loads(text) if code == 0 else None
            except ValueError:
                data = None
            if m.group(1) == "plugin":
                found += _plugin_components(here, data)
                continue
            if not isinstance(data, dict) or not isinstance(data.get("plugins"), list):
                continue
            meta = data.get("metadata")
            prefix = (_declared(here, meta.get("pluginRoot")) if isinstance(meta, dict) else []) or [here]
            for entry in data["plugins"]:
                source = entry.get("source") if isinstance(entry, dict) else None
                for root in _declared(prefix[0], source) if isinstance(source, str) else []:
                    found += _plugin_components(root, entry)
    return found


CI_ROOT = re.compile(r"(?:^|/)(?P<gitlab>\.gitlab-ci\.ya?ml)$|(?:^|/)(?P<azure>azure-pipelines[^/]*\.ya?ml)$"
                     r"|^(?P<github>\.github/(?:workflows|actions)/)")
CI_KEY = re.compile(r"^\s*(?:-\s+)?(local|uses):\s*(.+)$")
GITLAB_INCLUDE = re.compile(r"^\s*include:\s*(.*)$")
TRIGGER = re.compile(r"^\s*trigger:\s*(?:#.*)?$")
MAPPING = re.compile(r"^[\w-]+:(?:\s|$)")
CI_READS = 256   # files read per revision: a cycle or a huge tree stops here, as an `errors` entry


def _ci_value(value: str) -> str:
    """A YAML scalar of one line, without its trailing comment and its quotes."""
    return re.sub(r"\s+#.*$", "", value.strip()).strip().strip("'\"")


def _under(path: str, ref: str) -> bool:
    """Whether `path` is `ref`, lies under it, or matches it as a glob; `.` is the whole repository."""
    return ref == "." or path == ref or path.startswith(ref + "/") or fnmatch.fnmatchcase(path, ref)


def _ci_refs(kind: str, path: str, text: str) -> list[str]:
    """The repository paths one CI file of `kind` includes, read by line: GitLab `include:` at the
    top level or under a job's `trigger:` (a string, a list of strings, `local:`; only the list's
    first level is a path, never what `rules:`/`exists:`/`inputs:` nest under an item;
    `remote:`/`project:` leave the repository), Azure `template:` (relative to the file, `/…` to the
    root, `…@self` this repository, `…@repo` another one) and GitHub `uses: ./…` (`./` the whole
    repository). A path may be a glob (GitLab) or a folder (GitHub)."""
    if kind == "azure":
        return template_refs(path, text)
    found = []
    block = item = trigger = None   # indents: the open `include:`, its first list item, the last bare `trigger:`
    for line in text.split("\n"):
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if block is not None and (indent < block or indent == block and not body.startswith("-")):
            block = item = None
        if trigger is not None and indent <= trigger:
            trigger = None
        m = GITLAB_INCLUDE.match(line) if kind == "gitlab" else None
        if m and (indent == 0 or trigger is not None):
            block, item = indent, None
            inline = _ci_value(m.group(1))
            if inline.startswith("[") and inline.endswith("]"):
                found += [_ci_value(v) for v in inline[1:-1].split(",")]
            elif inline and not MAPPING.match(inline):
                found.append(inline)
            continue
        if kind == "gitlab" and TRIGGER.match(line):
            trigger = indent
            continue
        m = CI_KEY.match(line)
        key, value = (m.group(1), _ci_value(m.group(2))) if m else (None, "")
        if kind == "gitlab" and block is not None and item is None:
            item = indent if body.startswith("- ") else -1   # a map's first line: no list, only `local:`
        if kind == "gitlab" and key == "local":
            found.append(value)
        elif kind == "gitlab" and block is not None and body.startswith("- ") and indent == item:
            entry = _ci_value(body[2:])
            if entry and not MAPPING.match(entry):
                found.append(entry)
        elif kind == "github" and key == "uses" and value.startswith("./"):
            found.append(value)
    out = []
    for ref in found:
        ref = posixpath.normpath(ref.lstrip("/")) if ref.strip("/") else ""
        if ref and ref != ".." and not ref.startswith("../"):
            out.append(ref)
    return out


def _ci_includes(cwd: str, revs: tuple[str, ...], env: dict[str, str],
                 errors: list[dict], cache: dict | None = None) -> list[tuple[str, str]]:
    """`("surface", path)` for every file a CI root of the base or the tip includes, transitively
    (an included YAML file is read in turn, as the kind of the root that reached it; of a folder a
    GitHub `uses:` names, only its `action.yml`/`action.yaml`). A path is the file, a folder
    (anything under it), a glob, or `.` (the whole repository). A tree that cannot be listed, a file that cannot
    be read, or more than `CI_READS` files is an `errors` entry: the inclusions are unknown."""
    found: list[tuple[str, str]] = []
    for rev in revs:
        code, out, err = _read(cwd, env, cache, "ls-tree", "-r", "--name-only", "-z", rev)
        if code != 0:
            errors.append(_error(("ls-tree", rev), code, err))
            continue
        tree = [p for p in out.split("\0") if p]
        queue = [(p, next(k for k, v in m.groupdict().items() if v))
                 for p in tree for m in [CI_ROOT.search(p)] if m]
        seen = {p for p, _k in queue}
        reads = 0
        while queue:
            path, kind = queue.pop()
            if not path.endswith((".yml", ".yaml")):
                continue
            reads += 1
            if reads > CI_READS:
                errors.append(_error(("show", rev), 0, f"more than {CI_READS} CI files: the inclusions are unknown"))
                break
            code, text, err = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
            if code != 0:
                errors.append(_error(("show", path), code, err))
                continue
            for ref in _ci_refs(kind, path, text):
                found.append(("surface", ref))
                hits = [p for p in tree if _under(p, ref)]
                if kind == "github":
                    folder = "" if ref == "." else ref
                    hits = [p for p in hits if p == ref or p in (posixpath.join(folder, "action.yml"),
                                                                  posixpath.join(folder, "action.yaml"))]
                for hit in hits:
                    if hit not in seen:
                        seen.add(hit)
                        queue.append((hit, kind))
    return found


def _azure_by_content(cwd: str, revs: tuple[str, ...], changed: list[str], env: dict[str, str],
                      errors: list[dict], cache: dict) -> tuple[list[tuple[str, str]], set[str]]:
    """The Azure surface no path pattern names: `("surface", path)` for every changed YAML file whose
    content is a pipeline in the base or the tip, and for every file of the tree an Azure pipeline
    includes, transitively; and the changed files that cannot be ruled out: a YAML file that may be a
    pipeline, one a side of which could not be read (an `errors` entry too), and one a `template:`
    path with an expression may name. Only adds to what `SURFACE` and `_ci_includes` found. The tree
    is searched by one `grep` per revision, so only the files that carry a `template` are read."""
    trees = {}
    for rev in revs:   # a listing that fails is already an `errors` entry of `_ci_includes`
        code, out, _err = _read(cwd, env, cache, "ls-tree", "-r", "--name-only", "-z", rev)
        trees[rev] = set(out.split("\0")) if code == 0 else None
    kinds: dict[str, set[str | None]] = {}

    def judge(paths: list[str]) -> None:
        paths = [p for p in paths if p not in kinds]
        _prefetch(cwd, env, cache, [f"{rev}:{p}" for p in paths for rev in revs])
        for path in paths:
            kinds[path] = set()
            for rev in revs:
                code, text, err = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
                if code == 0:
                    kinds[path].add(classify(text))
                elif trees[rev] is None or path in trees[rev]:   # there, and unread: never "absent"
                    kinds[path].add(UNKNOWN)
                    errors.append(_error(("show", f"{rev}:{path}"), code, err))

    def named(path: str) -> bool:
        match = CI_ROOT.search(path)
        return bool(match and match.group("azure"))

    judge([p for p in changed if is_yaml(p) and not SURFACE.search(p)])
    found = [("surface", path) for path, kind in kinds.items() if PIPELINE in kind]
    unknown = {path for path, kind in kinds.items() if UNKNOWN in kind and PIPELINE not in kind}
    patterns: set[str] = set()
    for rev in revs:
        code, out, err = _read(cwd, {**env, "LC_ALL": "C", "LANGUAGE": ""}, cache,
                               "grep", "-a", "-i", "-l", "-z", "-F", "--no-color",
                               "--no-recurse-submodules", "-e", "template", rev, "--",
                               ":(top,icase)*.yml", ":(top,icase)*.yaml")
        # 1 is "no match", a fact; a blob it could not read is only a line of its stderr
        if code > 1 or any(line.startswith("error:") for line in err.splitlines()):
            errors.append(_error(("grep", rev), code, err))
        tree = trees[rev] or set()
        queue = [p for p in (hit.removeprefix(f"{rev}:") for hit in out.split("\0"))
                 if p and (named(p) or not SURFACE.search(p))]
        _prefetch(cwd, env, cache, [f"{rev}:{p}" for p in queue])
        trusted = {p for p in queue if named(p)}   # read whatever they hold: a root, or included by one
        read: set[str] = set()
        while queue:
            path = queue.pop()
            if path in read and path not in trusted:
                continue
            code, text, err = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
            if code != 0:
                errors.append(_error(("show", f"{rev}:{path}"), code, err))
                continue
            read.add(path)
            if path not in trusted and classify(text) is None:
                continue
            refs = {ref for ref in template_refs(path, text) if ref in tree}
            found += [("surface", ref) for ref in refs]
            for pattern in dynamic_refs(path, text):
                patterns.add(pattern)
                # a YAML one is in the queue on its own; another suffix is read only through here
                refs |= {p for p in tree if not is_yaml(p) and may_name(pattern, p)}
            queue += [ref for ref in refs if ref not in trusted]
            trusted |= refs
    if patterns:
        judge([p for p in changed if not SURFACE.search(p)])
        unknown |= {path for path, kind in kinds.items() if PIPELINE in kind and not is_yaml(path)
                    or any(may_name(pattern, path) for pattern in patterns)}
    return found, unknown


# Config keys that neither run nor allow anything; every other key, known or not, is read.
OPENCODE_INERT_CONFIG = frozenset((
    "$schema", "theme", "keybinds", "layout", "tui", "username", "autoupdate", "logLevel", "model",
    "small_model", "compaction", "snapshot", "snapshots", "watcher", "tool_output", "attachment", "media"))
IMPORT = re.compile(r"""\b(?:from|import|require)\b\s*(?:\(\s*)?["'](\.\.?(?:/[^"'\n]*)?)["']""")
PLUGIN_READS = 2048   # a whole plugin folder is legitimate; past this the imports are unknown
MODULE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def _no_duplicates(pairs: list) -> dict:
    if len(pairs) != len({k for k, _v in pairs}):
        raise ValueError("a key appears twice")
    return dict(pairs)


def _opencode_config(text: str | None) -> dict | None:
    """One config parsed, `None` when it cannot be read exactly (no JSON object, a repeated key).
    An absent file grants nothing."""
    try:
        data = {} if text is None else jsonc_loads(text.removeprefix("\ufeff"), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _config_change(old: str | None, new: str) -> str:
    """`unreadable`, `quiet` (only inert keys, comments or layout changed) or `grant`. Key order
    counts, since the last matching permission wins; two texts that say different things and parse
    the same are not understood, so they are a `grant` too."""
    before, after = _opencode_config(old), _opencode_config(new)
    if before is None or after is None:
        return "unreadable"
    granting = [json.dumps({k: v for k, v in d.items() if k not in OPENCODE_INERT_CONFIG})
                for d in (before, after)]
    if granting[0] != granting[1]:
        return "grant"
    same = old is not None and json.dumps(before) == json.dumps(after)
    return "grant" if same and jsonc_significant(old) != jsonc_significant(new) else "quiet"


def _file_refs(path: str, text: str) -> list[str]:
    """The repository paths the `{file:…}` substitutions of one config read."""
    found = []
    for chunk in text.split("{file:")[1:]:      # split, not a pattern: linear on any input
        ref, brace, _rest = chunk.partition("}")
        if brace and not ref.strip().startswith("~"):
            found += [p for p in _declared(posixpath.dirname(path), ref.strip()) if p]
    return found


def _skill_dirs(path: str, text: str) -> list[str]:
    """The local folders the `skills` entry of one config adds."""
    data = _opencode_config(text) or {}
    value = data.get("skills")
    if isinstance(value, dict):
        value = value.get("paths")
    return [p or "." for item in (value if isinstance(value, list) else [])
            if isinstance(item, str) and "://" not in item and not item.startswith("~")
            for p in _declared(posixpath.dirname(path), item)]


def _local_plugins(path: str, text: str | None) -> list[str]:
    """The repository paths the `plugins`/`plugin` entries of one config load code from."""
    try:
        data = jsonc_loads((text or "").removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        return []                      # the changed config itself is listed as unreadable
    found = []
    for key in ("plugins", "plugin"):
        value = data.get(key) if isinstance(data, dict) else None
        for item in value if isinstance(value, list) else []:
            if isinstance(item, list) and item:
                item = item[0]
            elif isinstance(item, dict):
                item = item.get("package")
            if isinstance(item, str):
                item = item.removeprefix("file:")
                if item.startswith("."):
                    found += [p or "." for p in _declared(posixpath.dirname(path), item)]
    return found


def _opencode_loaded(cwd: str, revs: tuple[str, ...], env: dict[str, str],
                     errors: list[dict], cache: dict) -> tuple[list[str], list[str], set[str]]:
    """`(surface paths, skill folders, links whose target is not resolved)` of what OpenCode loads from outside its own folders: every
    local path a config's `plugins` names or `{file:…}` reads, the target of every tracked symlink
    on the way to what it loads, and every file the plugins and tools import by a relative path,
    transitively. A path built at run time or an import alias is not followed."""
    found: list[str] = []
    skills: list[str] = []
    unsure: set[str] = set()
    for rev in revs:
        code, out, _err = _read(cwd, env, cache, "ls-tree", "-r", "-z", rev)
        if code != 0:
            continue                   # `_plugin_roots` already recorded the failed listing
        tree = {}
        for entry in out.split("\0"):
            head, tab, path = entry.partition("\t")
            if tab:
                tree[path] = head.split(" ")[0]
        links, vague = {}, set()
        linked = {p for p, mode in tree.items() if mode == SYMLINK}
        _prefetch(cwd, env, cache, [f"{rev}:{p}" for p, mode in tree.items() if mode == SYMLINK])
        for path, mode in tree.items():
            if mode != SYMLINK:
                continue
            code, text, err = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
            if code != 0:
                errors.append(_error(("show", path), code, err))
                continue
            if _through_link(path, text, linked):
                vague.add(path)
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), text))
            if not (target.startswith(("/", "../")) or target == ".."):
                links[path] = target
        declared = []
        for path in filter(OPENCODE_CONFIG.search, tree):
            code, text, _e = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
            if code == 0:
                declared += _local_plugins(path, text) + _file_refs(path, text)
                skills += _skill_dirs(path, text)
        loaded = [p for p in links if OPENCODE_ENTRY.search(p)
                  or any(_under(p, q) or q.startswith(p + "/") for q in declared)]
        followed: set[str] = set()
        while loaded:
            link = loaded.pop()
            if link in followed:
                continue
            followed.add(link)
            target = links[link]
            declared.append(target)
            loaded += [p for p in links if _under(p, target) or target.startswith(p + "/")]
        found += declared
        queue = [p for p in tree if OPENCODE_CODE.search(p)
                 or p.endswith(MODULE_EXT) and any(_under(p, q) for q in declared)]
        _prefetch(cwd, env, cache, [f"{rev}:{p}" for p in queue])
        seen = set(queue)
        reads = 0
        while queue:
            path = queue.pop()
            reads += 1
            if reads > PLUGIN_READS:
                errors.append(_error(("show", rev), 0, f"more than {PLUGIN_READS} plugin files: the imports are unknown"))
                break
            code, text, err = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
            if code != 0:
                errors.append(_error(("show", path), code, err))
                continue
            for spec in IMPORT.findall(text):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
                stem, ext = posixpath.splitext(target)
                names = [target, *(target + e for e in MODULE_EXT),
                         *(posixpath.join(target, "index" + e) for e in MODULE_EXT)]
                if ext in (".js", ".jsx", ".mjs", ".cjs"):   # TypeScript imports name the output
                    names += [stem + e for e in MODULE_EXT]
                for name in names:
                    if name not in tree:
                        continue
                    for hit in (name, links.get(name)):
                        if hit in tree and hit not in seen:
                            seen.add(hit)
                            found.append(hit)
                            if hit.endswith(MODULE_EXT):
                                queue.append(hit)
        unsure |= {p for p in vague if OPENCODE_ENTRY.search(p) or p in seen
                   or any(_under(p, q) or q.startswith(p + "/") for q in declared)}
    return found, skills, unsure


def _odd_fence(text: str | None) -> str | None:
    """The first line when it looks like a frontmatter fence and is not exactly `---`: gray-matter,
    which OpenCode reads with, takes what follows as a language, and `_block` does not. More than one
    leading BOM is odd by itself: the reader and `gray-matter` each drop one."""
    body = (text or "").lstrip("\ufeff")
    first = body.split("\n", 1)[0].removesuffix("\r")
    if len(text or "") - len(body) > 1:
        return first or "(two BOMs)"
    return first if first != "---" and first.lstrip().startswith("---") else None


def _through_link(path: str, target: str, linked: set[str]) -> bool:
    """Whether the link at `path` takes a `..` right after another tracked symlink: the filesystem
    follows that link first, so the target read as text may not be the one that runs."""
    parts = posixpath.dirname(path).split("/")
    for part in target.split("/"):
        if part == "..":
            if "/".join(parts) in linked:
                return True
            parts = parts[:-1]
        elif part not in ("", "."):
            parts.append(part)
    return False


def _fence_entry(path: str, old: str | None, new: str) -> list[dict]:
    """The entry for a changed file either side of which opens with an odd fence; `surface` when the
    new one names a language gray-matter runs."""
    fence = _odd_fence(new) or _odd_fence(old)
    if fence is None:
        return []
    runs = (_odd_fence(new) or "").lstrip("- ").strip().lower() in ("js", "javascript")
    return [{"path": path, "kind": "surface" if runs else "unknown", "added": [f"(frontmatter fence) {fence.strip()}"]}]


OPENCODE_INERT = ("name", "description", "argument-hint", "color", "hidden")
OPENCODE_PERMISSIONS = ("permission", "permissions", "tools")
SHELL_BLOCK = re.compile(r"!`([^`]+)`")   # OpenCode runs it outside the permission flow


def _opencode_prompt(path: str, agent: bool, old: str | None, new: str) -> list[dict]:
    """The `grants` entries of an OpenCode agent, mode or command file. Its permission maps are not
    lists to subtract, so any change of a key outside `OPENCODE_INERT` is `unknown`, widening or
    not; a new agent declaring no permission holds every tool; a command's new shell block is listed."""
    old_keys, old_ok, old_raw = _block(old, ()) or ({}, True, ())
    new_keys, new_ok, new_raw = _block(new, ()) or ({}, True, ())
    found = []
    if old_raw != new_raw and not (old_ok and new_ok):
        found.append({"path": path, "kind": "unknown", "added": ["(unparsed frontmatter)"]})
    else:
        keys = sorted(k for k in set(old_keys) | set(new_keys)
                      if k not in OPENCODE_INERT and old_keys.get(k) != new_keys.get(k))
        if keys:
            found.append({"path": path, "kind": "unknown", "added": keys})
    if agent and old is None and not set(OPENCODE_PERMISSIONS) & set(new_keys):
        found.append({"path": path, "kind": "tools", "added": ["*"]})
    if not agent:
        ran = sorted(set(SHELL_BLOCK.findall(new)) - set(SHELL_BLOCK.findall(old or "")))
        if ran:
            found.append({"path": path, "kind": "surface", "added": [f"!`{c}`" for c in ran]})
    return found


def _component(path: str, roots: list[tuple[str, str]]) -> tuple[bool, bool]:
    """`(grant-bearing frontmatter, agent)` for a path under one of `roots`: an agent or command
    `.md`, or a skill's `SKILL.md`, case-insensitively."""
    low, frontmatter, agent = path.lower(), False, False
    for kind, prefix in roots:
        if kind == "surface":
            continue
        pre = prefix.lower()
        if pre.endswith(".md"):
            hit = low == pre
        elif not low.startswith(pre):
            continue
        elif kind == "skills":
            rel = low[len(pre):]
            hit = rel == "skill.md" or rel.endswith("/skill.md")
        else:
            hit = low.endswith(".md")
        frontmatter = frontmatter or hit
        agent = agent or (hit and kind == "agents")
    return frontmatter, agent


def _split_entries(value: str) -> list[str]:
    """Comma-separated entries, a comma inside parentheses never separating."""
    out, depth, cur = [], 0, ""
    for ch in value:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return [e.strip("'\"") for e in out if e]


KNOWN_KEYS = GRANT_KEYS + DENY_KEYS
INERT_KEYS = ("name", "description", "argument-hint")   # grant, deny and change nothing: never `unknown`
TOP_KEY = re.compile(r"^([A-Za-z_-]+):(?:\s+(.*))?$")
LIST_ITEM = re.compile(r"^\s*-\s+")
SCALAR_HEAD = re.compile(r"^[>|][+-]?[0-9]?\s*$")   # a folded (`>-`) or literal (`|`) scalar indicator


PLAIN_BREAK = re.compile(r": |:$| #")   # inside a plain scalar these end it or start a comment/mapping


def _plain(body: list[str]) -> bool:
    """Whether a key's value is a plain scalar continued on the next lines (YAML folds them with a
    space): text inline, no flow list or quote, and every continuation an indented line that
    carries no `: ` or ` #`."""
    inline = (TOP_KEY.match(body[0]).group(2) or "").strip()
    return bool(inline and body[1:] and inline[0] not in "[\"'>|&*!%@`{"
                and not PLAIN_BREAK.search(inline)
                and all(ln[:1] in (" ", "\t") and not LIST_ITEM.match(ln) and not PLAIN_BREAK.search(ln)
                        for ln in body[1:]))


def _scalar(body: list[str]) -> bool:
    """Whether a key's value is a folded/literal scalar (the indicator alone on the key's line) or
    a plain scalar continued on the following lines."""
    return bool(SCALAR_HEAD.match((TOP_KEY.match(body[0]).group(2) or "").strip())) or _plain(body)


def _block(text: str | None, known: tuple[str, ...] = KNOWN_KEYS
           ) -> tuple[dict[str, list[str]], bool, tuple[str, ...]] | None:
    """The leading frontmatter block as `{key: [its lines]}`, whether every line was recognized,
    and the block's raw lines (an unrecognized line is in no key, so only these show it changed);
    `None` when there is no block. A leading BOM is dropped and lines split on `\\n` only, as the
    Claude Code reads them (`str.splitlines` also breaks on FF/VT/U+2028, hiding a grant behind a
    fake comment line). A top-level `key:` opens a key, the indented and
    `- item` lines after it belong to it, blank and `#` lines are skipped. Any other top-level line
    (a quoted key, a line with no `key:`), a repeated key, or a known key whose value is inline AND
    continued on the next line is not recognized: the audit computes only what it reads whole."""
    if text is None:
        return None
    lines = [ln.removesuffix("\r") for ln in text.removeprefix("\ufeff").split("\n")]
    if not lines or lines[0].strip() != "---":
        return None
    keys: dict[str, list[str]] = {}
    ok, cur, raw = True, None, []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        raw.append(line)
        if not line.strip() or line.lstrip().startswith("#"):
            if line.lstrip().startswith("#") and cur in keys and _scalar(keys[cur]):
                ok = False   # inside a scalar a `#` line is content, which this reader would skip
            continue
        m = TOP_KEY.match(line)
        if m:
            cur = m.group(1)
            if cur in keys:
                ok = False
            keys[cur] = [line]
        elif cur is not None and (line[:1] in (" ", "\t") or LIST_ITEM.match(line)):
            keys[cur].append(line)
        else:
            ok = False
    for body in filter(None, map(keys.get, known)):
        inline = (TOP_KEY.match(body[0]).group(2) or "").strip()
        if _scalar(body):
            if (not body[1:] and not _plain(body)) or any(LIST_ITEM.match(ln) for ln in body[1:]):
                ok = False
        elif body[1:] and (inline or not all(LIST_ITEM.match(ln) for ln in body[1:])):
            ok = False
    return keys, ok, tuple(raw)


def _entries(keys: dict[str, list[str]], wanted: tuple[str, ...]) -> set[str] | None:
    """The entries of `wanted` in a recognized block, inline or as a block list; `None` when none
    of `wanted` appears."""
    found: set[str] | None = None
    for key in wanted:
        if key not in keys:
            continue
        found = found or set()
        head, *items = keys[key]
        value = (TOP_KEY.match(head).group(2) or "").strip()
        if _scalar(keys[key]):
            found.update(_split_entries(" ".join(([value] if _plain(keys[key]) else [])
                                                 + [i.strip() for i in items])))
            continue
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1]
        found.update(_split_entries(value))
        for item in items:
            found.update(_split_entries(LIST_ITEM.sub("", item)))
    return found


def _grant_entries(text: str | None, parsed: tuple | None, agent: bool) -> set[str]:
    """What `tools:` / `allowed-tools:` grant. An agent whose frontmatter has no `tools:` holds
    every tool, read as `*`; an absent file grants nothing."""
    if text is None:
        return set()
    found = _entries(parsed[0], GRANT_KEYS) if parsed else None
    if found is None:
        return {"*"} if agent else set()
    return found


def _unknown_keys(old: dict[str, list[str]], new: dict[str, list[str]]) -> list[str]:
    """Every key outside the known and the inert ones that the branch adds, removes or changes."""
    return sorted(k for k in set(old) | set(new)
                  if k not in KNOWN_KEYS + INERT_KEYS and old.get(k) != new.get(k))


def _deny_entries(path: str, text: str | None, key: str = "deny") -> set[str]:
    """The rules of a file: `permissions.<key>` (`deny` or `ask`) of a settings JSON,
    `disallowedTools` of a frontmatter (deny only). Raises ValueError on a settings file that is
    not a JSON object, whose `permissions` is not an object or whose `<key>` is not a list."""
    if text is None:
        return set()
    if SETTINGS.search(path):
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        permissions = data.get("permissions", {})
        if not isinstance(permissions, dict):
            raise ValueError("permissions is not an object")
        rules = permissions.get(key, [])
        if not isinstance(rules, list):
            raise ValueError(f"permissions.{key} is not a list")
        return {str(e) for e in rules}
    if key != "deny":
        return set()
    parsed = _block(text)
    return (_entries(parsed[0], DENY_KEYS) if parsed else None) or set()


MODULES = "quenching/assets/modules.json"
NAMESPACED = re.compile(r"(?<![\w-])quenching:([a-z][a-z-]*)")


def _modules(cwd: str, base: str, env: dict[str, str],
             errors: list[dict], cache: dict | None = None) -> tuple[str, list[str], dict[str, str]] | None:
    """The module manifest of the BASE, never the branch's: `(source, module roots, namespace map)`.
    The map sends each `quenching:<head>` head (an owned command front or root command, and every
    agent of the source when the module owns agents) to its owning module, as `namespace_map` of the
    generator does. Absent manifest -> None (nothing is declared); unreadable or a duplicate head ->
    an `errors` entry and None, so no relocation is ever accepted on a manifest the audit cannot read."""
    code, out, _err = _read(cwd, env, cache, "show", "--no-textconv", f"{base}:{MODULES}")
    if code != 0:
        return None
    try:
        manifest = json.loads(out)
        source = manifest["source"].strip("/")
        # A schema-1 manifest (a base before spec 2160) still names published module trees.
        roots = [m["path"].strip("/") for m in manifest["modules"]
                 if m.get("published") and m.get("path") and ("generated" in m or "owned" in m)]
        agents: list[str] | None = None
        mapping: dict[str, str] = {}
        for module in manifest["modules"]:
            owned = module.get("owned")
            if not owned:
                continue
            heads = [rel.removesuffix(".md") for rel in owned.get("commands", [])]
            if owned.get("agents"):
                if agents is None:
                    c, listing, _e = _read(cwd, env, cache, "ls-tree", "--name-only", base,
                                           f"{source}/agents/")
                    agents = [posixpath.basename(n)[:-3] for n in listing.splitlines()
                              if n.endswith(".md")] if c == 0 else []
                heads += sorted(agents)
            for head in heads:
                if head in mapping:
                    raise ValueError(f"duplicate namespace head: {head}")
                mapping[head] = module["name"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(_error(("show", MODULES), 0, f"unreadable module manifest: {exc}"))
        return None
    return source, roots, mapping


def _swap(text: str, mapping: dict[str, str]) -> str:
    """`quenching:<head>` -> `<module>:<head>` for the heads the BASE manifest assigns to a module;
    a head it does not know is left alone, so it can never be matched by a rewrite."""
    return NAMESPACED.sub(lambda m: f"{mapping[m.group(1)]}:{m.group(1)}"
                          if m.group(1) in mapping else m.group(0), text)


def _origin(path: str, view: tuple[str, list[str], dict[str, str]] | None) -> str | None:
    """The same relative path under the source, for a path inside a declared module root."""
    if view:
        source, roots, _map = view
        for root in roots:
            if root != source and path.startswith(root + "/"):
                return f"{source}/{path[len(root) + 1:]}"
    return None


def _grants(cwd: str, base: str, tip: str, changed: list[str], env: dict[str, str],
            errors: list[dict], generated: dict[str, str] | None = None,
            cache: dict | None = None) -> list[dict]:
    """Every entry the branch ADDS to the grant surface against its merge-base with `base`:
    `tools:`/`allowed-tools:` of an agent, command or skill (an agent with no `tools:` is `*`), a
    deny rule removed (`kind: deny`), and the added lines of a settings file under `.claude/` or
    `.agents/` at any depth, a hook, a CI workflow (GitHub, GitLab, Azure Pipelines, Bitbucket,
    CircleCI, Buildkite), a local GitHub action under `.github/actions/`, a file a CI root includes
    (`_ci_includes`), an Azure pipeline under any name and what it includes (`_azure_by_content`), a `.claude-plugin/*.json` or `.codex-plugin/*.json` manifest, a
    `.mcp.json`/`.lsp.json` server config, or a path a manifest declares under `hooks`, `mcpServers`
    or `lspServers`. The agents, commands and skills are the ones under `LOADED_ROOT` or a root
    `_plugin_roots` derives. What it does not
    understand fails closed as `kind: unknown`: any other frontmatter key added, removed or changed
    (its name), a line removed or rewritten in any of those surfaces — settings, hook, CI workflow,
    manifest or server config (`(removed or rewritten lines)`), a surface path changed with no
    `+`/`-` line read (`(no line read)`), a changed block it cannot read whole (`(unparsed frontmatter)`), and a sensitive
    file deleted (`(deleted)`), and every symlink the branch adds or repoints, at any path
    (`(symlink)`), its target never read, and a file that may be an Azure pipeline or template
    (`(pipeline not ruled out)`). Unchanged never appears, nor a narrowing that removes no surface line.
    A plugin or marketplace manifest is the one surface read as JSON: an edit that changes only the value of a
    prose key at an exact path (`PROSE_KEYS`, `plugins[i]` by index, a marketplace's `owner` and
    `metadata.description`/`metadata.version`) adds nothing; any other difference, or JSON that does not
    parse on either side, is read by line as above.
    For OpenCode: its `opencode.json(c)` is read by line like settings, unless nothing outside
    `OPENCODE_INERT_CONFIG` changed, and is `unknown` when it does not parse; `.opencode/` plugins,
    tools, `package.json`, what `_opencode_loaded` finds, its agents, modes and commands
    (`_opencode_prompt`) and any odd frontmatter fence (`_fence_entry`) are listed too. All of it
    only adds to the rules above.
    Two relocations are not a widening, and only on proof: a path in `generated` (a byte-for-byte copy of
    its source that exists at the tip) adds nothing the source does not hold, and the source is audited
    itself when it changed; a plugin copy under `.opencode/plugins/` is the exception, since OpenCode
    runs the copy, whenever its source changed; and a `tools:` entry that is exactly the namespace rewrite
    (`quenching:<head>` -> `<module>:<head>`, by the BASE manifest) of an entry the old file held is not
    added. The old file of a new path in a module is its same relative path under the source at the fork."""
    if cache is None:
        cache = {}
    code, out, err = _read(cwd, env, cache, "merge-base", base, tip)
    if code != 0 or not out.strip():
        errors.append(_error(("merge-base", base), code, err or "no common ancestor"))
        return []
    fork = out.strip()
    raw = _raw(cwd, f"{base}...{tip}", env, cache)   # `base...tip` is `fork..tip`: the same read the other checks share
    if raw is None:
        code, out, err = _git_run(cwd, *SAFE, "diff", "--no-ext-diff", "--no-textconv", "--raw", "-z",
                                  "--no-renames", f"{fork}..{tip}", env=env)
        if code != 0:
            errors.append(_error(("diff", "--raw"), code, err))
        fields = out.split("\0") if code == 0 else []
        raw = [(fields[i], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]
    symlinks = {path for header, path in raw if header.split(" ")[1:2] == [SYMLINK]}

    def show(rev: str, path: str) -> str | None:
        code, text, _e = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
        return text if code == 0 else None

    roots = _plugin_roots(cwd, (fork, tip), env, errors, cache) + _ci_includes(cwd, (fork, tip), env, errors, cache)
    azure, doubtful = _azure_by_content(cwd, (fork, tip), changed, env, errors, cache)
    roots += azure
    loaded, skill_dirs, unsure = _opencode_loaded(cwd, (fork, tip), env, errors, cache)
    # the copies that add nothing of their own: every proven one but what OpenCode itself runs
    inert = {path for path in generated or {} if not path.startswith(OPENCODE_PLUGIN + "/")
             and not any(_under(path, p) for p in loaded)}
    view = _modules(cwd, base, env, errors, cache)
    mapping = view[2] if view else {}
    _prefetch(cwd, env, cache, [f"{tip}:{p}" for p in changed if p in inert] + [
        f"{rev}:{p}" for p in changed if p not in inert and p not in symlinks and (
            ((FRONTMATTER_GRANT.search(p) or _component(p, roots)[0]) and not DOCS.match(p))
            or SURFACE.search(p) or any(kind == "surface" and _under(p, q) for kind, q in roots))
        for rev in (tip, fork)])   # the blobs the loop below reads, in one read
    # any changed path could be what such a link runs, so any change lists it
    found = [{"path": p, "kind": "unknown", "added": ["(symlink target not resolved)"]}
             for p in sorted(unsure) if changed]
    for path in changed:
        if path in symlinks:   # its target is never read: a link into the tree or a directory fails closed
            found.append({"path": path, "kind": "unknown", "added": ["(symlink)"]})
            continue
        if path in inert and show(tip, path) is not None:
            continue           # a reproduced copy: its source is audited by its own change
        prompt = None if DOCS.match(path) else OPENCODE_PROMPT.search(path)
        if prompt or SKILL_FILE.search(path) or (
                path.lower().endswith(".md") and any(_under(path, p) for p in skill_dirs)):
            new = show(tip, path)   # these only add: the rules below still run
            if new is None:
                if prompt:
                    found.append({"path": path, "kind": "unknown", "added": ["(deleted)"]})
            else:
                before = show(fork, path)
                found += _fence_entry(path, before, new)
                if prompt:
                    found += _opencode_prompt(path, bool(prompt.group("agent")), before, new)
        by_root, agent_by_root = _component(path, roots)
        frontmatter = (FRONTMATTER_GRANT.search(path) or by_root) and not DOCS.match(path)
        listed = SURFACE.search(path) or any(kind == "surface" and _under(path, p) for kind, p in roots)
        run = any(_under(path, p) for p in loaded)
        surface = listed or run or OPENCODE_SURFACE.search(path)
        if not (frontmatter or surface):
            if path in doubtful:
                found.append({"path": path, "kind": "unknown", "added": ["(pipeline not ruled out)"]})
            continue
        new = show(tip, path)
        if new is None:
            found.append({"path": path, "kind": "unknown", "added": ["(deleted)"]})
            continue
        old = show(fork, path)
        origin = _origin(path, view) if old is None else None
        if origin:
            old = show(fork, origin)
        unparsed = False
        if frontmatter:
            agent = bool(AGENT.search(path)) or agent_by_root
            old_fm, new_fm = _block(old), _block(new)
            (old_keys, old_ok, old_raw), (new_keys, new_ok, new_raw) = (
                old_fm or ({}, True, ()), new_fm or ({}, True, ()))
            if old_raw != new_raw and not (old_ok and new_ok):
                unparsed = True
                found.append({"path": path, "kind": "unknown", "added": ["(unparsed frontmatter)"]})
            else:
                old_grants = _grant_entries(old, old_fm, agent)
                new_grants = _grant_entries(new, new_fm, agent)
                swapped = {_swap(e, mapping) for e in old_grants - new_grants}
                added = [] if "*" in old_grants else sorted(new_grants - old_grants - swapped)
                if added:
                    found.append({"path": path, "kind": "tools", "added": added})
                unknown = _unknown_keys(old_keys, new_keys)
                if unknown:
                    found.append({"path": path, "kind": "unknown", "added": unknown})
        if (frontmatter and not unparsed) or SETTINGS.search(path):
            for kind in ("deny", "ask"):
                try:
                    removed = sorted(_deny_entries(path, old, kind) - _deny_entries(path, new, kind))
                except ValueError as exc:
                    errors.append(_error(("show", path), 0, f"settings unreadable: {exc}"))
                    removed = []
                if removed:
                    found.append({"path": path, "kind": kind, "added": removed})
        if surface and old is not None and (manifest := MANIFEST.search(path)):
            try:
                if _prose_only(json.loads(old), json.loads(new), manifest.group(1) == "marketplace"):
                    continue   # only prose values changed, by exact path: nothing a host executes
            except ValueError:
                pass           # unparseable on either side: the line reading below, as before
        if OPENCODE_CONFIG.search(path):
            change = _config_change(old, new)
            if change == "unreadable":
                found.append({"path": path, "kind": "unknown", "added": ["(unreadable config)"]})
            elif change == "quiet" and not (listed or run):
                continue           # only inert keys, comments or layout changed
        if surface:
            # `--text`: a `-diff`/`binary` attribute (the base's or the branch's) would print no line
            code, out, err = _patch(cwd, f"{base}...{tip}", path, env, cache, changed)
            if code != 0:
                errors.append(_error(("diff", "-U0"), code, err))
                continue
            plus = [ln for ln in out.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
            added = [ln[1:].strip() for ln in plus if ln[1:].strip()]
            removed = any(ln.startswith("-") and not ln.startswith(("--- a/", "--- /dev/null"))
                          for ln in out.splitlines())
            if removed:
                found.append({"path": path, "kind": "unknown", "added": ["(removed or rewritten lines)"]})
            elif not plus:   # changed, yet no line read: a mode flip, an empty file, a diff with no lines
                found.append({"path": path, "kind": "unknown", "added": ["(no line read)"]})
            if added:
                found.append({"path": path, "kind": "surface", "added": added})
    return [entry for n, entry in enumerate(found) if entry not in found[:n]]


TEST_PATH = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$")
TEST_NAME = re.compile(r"(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$")
ASSERT = re.compile(r"\bassert\w*\b|\bexpect\s*\(")
GATE_PATH = re.compile(r"^scripts/verify_repo\.sh$|^scripts/toolchain/|^quenching/assets/checks/")
CODE_EXT = re.compile(r"\.(py|sh|js|jsx|ts|tsx|rb|go|rs|java|kt|cs)$")
TEST_DIRECT = re.compile(r"(^|/)(tests?|__tests__)/[^/]+$")
DISCOVER_WORD = re.compile(r"\b(discover|pytest|nosetests?|tox)\b")
TRIVIAL = re.compile(r"\bassert\s+True\s*$|\bexpect\s*\(\s*true\s*\)")
SUPPRESSION = re.compile(r"noqa|type:\s*ignore|\bskip(If|Unless|Test)?\b|\bxfail\b|\bxit\s*\(|\bxdescribe\s*\(")


def _read_discover(script: str) -> tuple[str, str] | None | bool:
    """The `(root, pattern)` of the first `unittest discover` in a gate script, comments and quotes
    ignored (`-s`/`--start-directory`/positional, `-p`/`--pattern`, defaults `.` and `test*.py`).
    `None`: the script names no test runner. `False`: it names one this reader does not recognise
    (pytest, an unexpanded variable, unbalanced quotes) -- inconclusive, never guessed."""
    named = False
    for line in script.replace("\\\n", " ").splitlines():
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError:
            if DISCOVER_WORD.search(line.split("#", 1)[0]):
                named = True
            continue
        if not tokens:
            continue
        if "discover" in tokens and tokens[tokens.index("discover") - 1:tokens.index("discover")] == ["unittest"]:
            rest = tokens[tokens.index("discover") + 1:]
            root, pattern, i = None, "test*.py", 0
            while i < len(rest):
                t = rest[i]
                if t in ("-s", "--start-directory", "-p", "--pattern", "-t", "--top-level-directory") and i + 1 < len(rest):
                    if t in ("-s", "--start-directory"):
                        root = rest[i + 1]
                    elif t in ("-p", "--pattern"):
                        pattern = rest[i + 1]
                    i += 2
                    continue
                if t.startswith("--start-directory="):
                    root = t.split("=", 1)[1]
                elif t.startswith("--pattern="):
                    pattern = t.split("=", 1)[1]
                elif t.startswith("-"):
                    if t in ("-s", "--start-directory", "-p", "--pattern"):
                        return False
                elif root is None:
                    root = t
                i += 1
            root = "." if root is None else root
            if root in ("$ROOT", "${ROOT}", "$PWD", "${PWD}"):
                root = "."
            if "$" in root or "$" in pattern or "`" in root or "`" in pattern:
                return False
            return root, pattern
        if any(DISCOVER_WORD.fullmatch(t) for t in tokens):
            named = True
    return False if named else None


def _asserts(text: str) -> int:
    """Real assertions in `text`: a match outside a comment, and not `assert True`/`expect(true)`."""
    n = 0
    for line in text.splitlines():
        code = "" if re.match(r"\s*(#|//|\*|/\*)", line) else re.sub(r"\s#.*$", "", line)
        if ASSERT.search(code) and not TRIVIAL.search(code):
            n += 1
    return n


def _strengthens(old: str, new: str) -> bool:
    """`new` is the gate line `old` with tokens appended at its end, none able to neutralize it."""
    o, n = old.split(), new.split()
    if new.startswith("#") or len(n) <= len(o) or n[:len(o)] != o:
        return False
    extra = n[len(o):]
    return not any("||" in t or t in ("true", ":") for t in extra) \
        and ["exit", "0"] not in [extra[k:k + 2] for k in range(len(extra))]


def _lowered(cwd: str, base: str, tip: str, env: dict[str, str], errors: list[dict],
             cache: dict | None = None) -> list[dict]:
    """The ways the branch lowers the bar a gate measures, read from `base...tip`, never judged for
    justification. `severity: fail` — a test file deleted, a test file left with no assert it had at
    the base, a gate file (`scripts/verify_repo.sh`, `quenching/assets/checks/**`) deleted or
    with a removed non-comment line that no added line of that file repeats; `severity: warn` — a
    `noqa`, `type: ignore`, `skip`, `skipIf`, `skipUnless` or `xfail` added to a code file. A reworded
    gate step reads as shrunk: the conductor settles it, except a line whose `quenching:<head>`
    ids, rewritten by the BASE manifest's namespace map, are an added line verbatim."""
    if cache is None:
        cache = {}
    raw = _raw(cwd, f"{base}...{tip}", env, cache)   # the status letter and the path of every change, shared with the other checks
    if raw is not None:
        pairs = [(header.split(" ")[-1], path) for header, path in raw if path]
    else:
        code, out, err = _git_run(cwd, *SAFE, "diff", "--no-ext-diff", "--no-textconv", "--name-status",
                                  "-z", "--no-renames", f"{base}...{tip}", env=env)
        if code != 0:
            errors.append(_error(("diff", "--name-status"), code, err))
            return []
        fields = [f for f in out.split("\0") if f]
        pairs = list(zip(fields[0::2], fields[1::2]))
    changed = [path for _s, path in pairs]
    found = []

    def show(rev: str, path: str) -> str:
        c, text, _e = _read(cwd, env, cache, "show", "--no-textconv", f"{rev}:{path}")
        return text if c == 0 else ""

    view = _modules(cwd, base, env, errors, cache)
    mapping = view[2] if view else {}
    _prefetch(cwd, env, cache, [f"{rev}:{p}" for _s, p in pairs
                                if TEST_PATH.search(p) or GATE_PATH.search(p) for rev in (base, tip)])
    disc = _read_discover(show(tip, "scripts/verify_repo.sh"))
    root, pattern = disc if disc else (None, "test*.py")
    inconclusive = disc is False

    def discovered(path: str) -> bool:
        """Where the gate finds a test: a `.py` file the `unittest discover -s <root> -p <pattern>` of
        `scripts/verify_repo.sh` at the tip reaches; with no recognised command (or no gate), a test file of any language directly
        under a tests dir (and the result is declared inconclusive)."""
        if root is not None:
            if not path.endswith(".py"):
                return False
            return (posixpath.dirname(path) or ".") == posixpath.normpath(root) and fnmatch.fnmatch(posixpath.basename(path), pattern)
        return bool(TEST_DIRECT.search(path)) and bool(TEST_NAME.search(path)) and bool(CODE_EXT.search(path))

    added = [p for s_, p in pairs if s_.startswith("A") and discovered(p)]

    def is_test(path: str) -> bool:
        if TEST_NAME.search(path):
            return True
        return bool(TEST_PATH.search(path)) and bool(ASSERT.search(show(base, path)))

    gone = [p for s_, p in pairs if s_.startswith("D") and is_test(p)]
    had = {p: _asserts(show(base, p)) for p in gone}
    kept_n = {a: _asserts(show(tip, a)) for a in added}

    def base_name(path: str) -> str:
        return path.rsplit("/", 1)[-1]

    def candidates(g: str) -> list[str]:
        same = [a for a in added if base_name(a) == base_name(g)]
        return same or added                      # a same-name target is the only one that may absolve

    owner: dict[str, str] = {}                    # a target absolves ONE deletion: a one-to-one matching

    def place(g: str, seen: set[str]) -> bool:
        for a in candidates(g):
            if kept_n[a] >= had[g] and a not in seen:
                seen.add(a)
                if a not in owner or place(owner[a], seen):
                    owner[a] = g
                    return True
        return False

    for g in gone:
        place(g, set())
    paired = set(owner.values())
    if inconclusive and paired:
        found.append({"path": "scripts/verify_repo.sh", "severity": "warn", "kind": "discover-unrecognized",
                      "detail": "the test-discovery command was not recognised; a moved test was judged "
                                "by folder name, not by what the gate runs"})
    for status, path in pairs:
        gate = bool(GATE_PATH.search(path))
        deleted = status.startswith("D")
        test = path in gone if deleted else is_test(path)
        if deleted and test:                      # a move reads D plus A under --no-renames
            if path in paired:
                continue                          # a target under tests/ keeps its asserts
            dests = [a for a in added if a not in owner and base_name(a) == base_name(path)]
            if dests:
                found.append({"path": dests[0], "severity": "fail", "kind": "test-lost-asserts",
                              "detail": f"{kept_n[dests[0]]} of {had[path]} asserts kept"})
                continue
        if deleted and (test or gate):
            found.append({"path": path, "severity": "fail",
                          "kind": "test-deleted" if test else "gate-shrunk", "detail": "(deleted)"})
            continue
        if deleted:
            continue
        plus = minus = []
        if gate or CODE_EXT.search(path):   # only these read the changed lines
            code, diff, err = _patch(cwd, f"{base}...{tip}", path, env, cache, changed)
            if code != 0:
                errors.append(_error(("diff", "-U0"), code, err))
                continue
            rows = diff.splitlines()
            body = rows[next((i for i, r in enumerate(rows) if r.startswith("@@")), len(rows)):]
            plus = [r[1:].strip() for r in body if r.startswith("+")]
            minus = [r[1:].strip() for r in body if r.startswith("-")]
        if test and _asserts(show(base, path)) and not _asserts(show(tip, path)):
            found.append({"path": path, "severity": "fail", "kind": "test-lost-asserts",
                          "detail": "no assert left"})
        if gate:
            lost = [m for m in minus if m and not m.startswith("#") and m not in plus
                    and _swap(m, mapping) not in plus]
            used: set[int] = set()
            for m in list(lost):                  # each added line absolves at most one removed line
                i = next((i for i, p in enumerate(plus) if i not in used and _strengthens(m, p)), None)
                if i is not None:
                    used.add(i)
                    lost.remove(m)
                    found.append({"path": path, "severity": "info", "kind": "strengthened", "detail": plus[i]})
            if lost:
                found.append({"path": path, "severity": "fail", "kind": "gate-shrunk", "detail": lost})
        if CODE_EXT.search(path):
            muted = [m for m in plus if SUPPRESSION.search(m)]
            if muted:
                found.append({"path": path, "severity": "warn", "kind": "suppression-added",
                              "detail": muted})
    return found


REGULAR = ("100644", "100755")
PAYLOAD_DIR = ".agents/quenching"


def _tree(cwd: str, rev: str, env: dict[str, str], errors: list[dict]) -> dict[str, tuple[str, str]] | None:
    """`{path: (mode, sha)}` of every file at `rev`, from ONE `ls-tree -r`; `None` when the read fails."""
    argv = ("ls-tree", "-r", "-z", "--full-tree", rev)
    code, out, err = _git_run(cwd, *SAFE, *argv, env=env, raw=True)
    if code != 0:
        errors.append(_error(argv, code, err))
        return None
    found = {}
    for entry in out.split("\0"):
        head, tab, path = entry.partition("\t")
        if tab:
            mode, _kind, sha = head.split(" ")
            found[path_text(path)] = (mode, sha)
    return found


def _guard_copies(cwd: str, base: str, source: str, changed: list[str],
                  env: dict[str, str], cache: dict | None) -> dict[str, str]:
    """`{installed path: source path}` of the changed `quenching-guard` package files. The source
    folder is the first one of the deploy's that holds the package at the BASE, so the branch cannot
    point the proof at a folder of its own."""
    for candidate in GUARD_SOURCES:
        folder = posixpath.normpath(f"{source}/{candidate}")
        code, _out, _err = _read(cwd, env, cache, "show", "--no-textconv", f"{base}:{folder}/package.json")
        if code == 0:
            break
    else:
        return {}
    pairs = {}
    for path in changed:
        for root in (OPENCODE_PLUGIN, f"{PAYLOAD_DIR}/{GUARD_PAYLOAD}"):
            rel = path.removeprefix(root + "/")
            parts = rel.split("/")
            if (rel != path and parts[0] in GUARD_FILES and (parts[0] == "src" or len(parts) == 1)
                    and not {"node_modules", "__pycache__"} & set(parts)):
                pairs[path] = f"{folder}/{rel}"
    return pairs


def _generated(cwd: str, base: str, tip: str, changed: list[str], env: dict[str, str],
               errors: list[dict], cache: dict | None = None) -> dict[str, str]:
    """`{path: source path}` of the changed paths that are a byte-for-byte, same-mode copy of their
    source: a file of a declared module, or of the `quenching-guard` package. The manifest is read
    from the BASE, so the branch cannot declare its own outputs."""
    if not changed:
        return {}
    code, out, err = _read(cwd, env, cache, "show", "--no-textconv", f"{base}:{MODULES}")
    if code != 0:
        return {}                         # no manifest at the base: nothing is declared generated
    try:
        manifest = json.loads(out)
        source = manifest["source"].strip("/")
        # A schema-1 manifest (a base before spec 2160) still names published module trees.
        roots = [m["path"].strip("/") for m in manifest["modules"]
                 if m.get("published") and m.get("path") and ("generated" in m or "owned" in m)]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(_error(("show", MODULES), 0, f"unreadable module manifest: {exc}"))
        return {}
    sides = _guard_copies(cwd, base, source, changed, env, cache)
    for path in changed:
        for root in roots:
            if root != source and path.startswith(root + "/"):
                sides[path] = f"{source}/{path[len(root) + 1:]}"
                break
    files = _tree(cwd, tip, env, errors) if sides else {}
    if files is None:
        return {}

    def same(path: str, origin: str) -> bool:
        mine, theirs = files.get(path), files.get(origin)
        return mine == theirs and (mine is None or mine[0] in REGULAR)

    return {path: sides[path] for path in changed if path in sides and same(path, sides[path])}


def _concluded(cwd: str, base: str, tip: str, branch: str, changed: list[str],
               env: dict[str, str], errors: list[dict]) -> list[str]:
    """The changed paths that only the conclude's own commits touched: non-merge commits of
    `base..tip` whose subject is `<branch>: conclude <…>`, or `<prefix>: conclude <…>` where the prefix is
    another branch of the same spec id (renamed, adopted or republished), or, on a type-prefixed
    branch, the semantic `<type>(<scope>): conclude <…>` (`common/workref.py`). A path any other
    commit also touched stays out, so a task's undeclared file is never hidden behind a later conclude fix. The
    subject is the conclude's declaration, not a proof of who wrote it."""
    if not changed:
        return []
    code, out, err = _git_run(cwd, *SAFE, "log", "--no-merges", "--no-renames", "-z", "--name-only",
                              "--format=%x1e%s", f"{base}..{tip}", env=env)
    if code != 0:
        errors.append(_error(("log", "--name-only"), code, err))
        return []
    by_conclude: set[str] = set()
    by_other: set[str] = set()
    for chunk in out.split("\x1e"):
        if not chunk:
            continue
        subject, *names = chunk.split("\0")
        paths = {n.lstrip("\n") for n in names if n.lstrip("\n")}
        (by_conclude if is_conclude(subject, branch) else by_other).update(paths)
    return [p for p in changed if p in by_conclude and p not in by_other]


def _renamed(cwd: str, base: str, tip: str, changed: list[str],
             env: dict[str, str], errors: list[dict]) -> list[dict]:
    """The paths the branch's OWN commits renamed, as `{from, to}`: the migration a sync with the base
    renumbered (`040_x.sql` -> `045_x.sql`) is a path the tasks never declared. Read from the
    non-merge commits of `base..tip`, oldest first, with rename detection on; a chain `a -> b -> c`
    reads `a -> c`, a path deleted afterwards leaves the chain, and only a destination still in
    `changed` and in the same folder as its origin is listed (a move across folders is never a
    renumbering). The audit reports the pair; whether `from` is declared is the spec-verifier's."""
    if not changed:
        return []
    code, out, err = _git_run(cwd, *SAFE, "log", "--no-merges", "-M", "--name-status", "-z", "--reverse",
                              "--format=%x1e%s", f"{base}..{tip}", env=env)
    if code != 0:
        errors.append(_error(("log", "--name-status"), code, err))
        return []
    origin: dict[str, str] = {}                   # current path -> the path it was first renamed from
    for chunk in out.split("\x1e"):
        fields = chunk.split("\0")[1:]            # the first field is the subject
        i = 0
        while i < len(fields):
            status = fields[i].lstrip("\n")
            if not status:
                i += 1
                continue
            if status[0] in "RC" and i + 2 < len(fields):
                old, new = fields[i + 1], fields[i + 2]
                if status[0] == "R":
                    origin[new] = origin.pop(old, old)
                i += 3
                continue
            if i + 1 < len(fields):
                if status[0] == "D":
                    origin.pop(fields[i + 1], None)
            i += 2
    return [{"from": old, "to": new} for new, old in origin.items()
            if new in changed and new != old and posixpath.dirname(new) == posixpath.dirname(old)]


PROBE_LINES = 100   # changed lines from which the spec-verifier owes behavior probes
DEPLOY_MANIFEST = ".agents/.quenching-deploy.json"


def _probes(cwd: str, base: str, tip: str, generated: list[str], env: dict[str, str],
            errors: list[dict], cache: dict) -> dict:
    """The changed lines that count toward `PROBE_LINES`, as `docs/project/promises-baseline.md`
    counts them, a rename by the lines it changes. A path git calls binary is read again as text, so
    a `-diff` attribute or a NUL byte hides no code; an image asks for probes now and then. The deploy
    manifest is read from the BASE, so the branch cannot declare its own files copies."""
    copies = {*generated, DEPLOY_MANIFEST}
    code, out, _err = _read(cwd, env, cache, "show", "--no-textconv", f"{base}:{DEPLOY_MANIFEST}")
    if code == 0:
        try:
            copies.update(json.loads(out)["files"])
        except (ValueError, KeyError, TypeError):
            pass                          # unreadable: the copies count, which only asks for more probes
    argv = ("diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z", "-M", f"{base}...{tip}")
    code, out, err = _git_run(cwd, *SAFE, *argv, env=env, raw=True)
    if code != 0:
        errors.append(_error(("diff", "--numstat"), code, err))
        return {"lines": None, "threshold": PROBE_LINES, "required": None}
    lines = 0
    binary: list[str] = []               # both names of a rename, or git would read it as all added
    fields = iter(out.split("\0"))
    for field in fields:
        if not field:
            continue
        added, removed, path = field.split("\t", 2)
        names = [path]
        if not path:                      # a rename: the old and the new path follow
            names = [next(fields), next(fields)]
        path = path_text(names[-1])
        if (path in copies or TEST_PATH.search(path)
                or path.startswith("changelog.d/") or path == "CHANGELOG.md"):
            continue
        if added == "-":
            binary += names
        else:
            lines += int(added) + int(removed)
    if binary:                            # `--numstat` stays binary under `--text`: count the patch
        argv = ("--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--text", "-U0",
                "-M", f"{base}...{tip}", "--", *binary)
        code, out, err = _git_run(cwd, *SAFE, *argv, env=env, raw=True)
        if code != 0:
            errors.append(_error(("diff", "--text"), code, err))
            return {"lines": None, "threshold": PROBE_LINES, "required": None}
        hunk = False
        for line in out.split("\n"):
            if line.startswith("diff --git "):
                hunk = False
            elif line.startswith("@@"):
                hunk = True
            elif hunk and line.startswith(("+", "-")):
                lines += 1
    return {"lines": lines, "threshold": PROBE_LINES, "required": lines >= PROBE_LINES}


def cmd_audit(args) -> int:
    cwd = os.getcwd()
    worktree = os.path.realpath(args.worktree)
    if not _registered(cwd, worktree):
        return refuse({"code": "audit-worktree-unregistered",
                       "message": f"not a worktree this repository registers: {args.worktree}"},
                      args.json)
    checked_out = _checked_out(worktree)
    here = f"checked out: {checked_out}" if checked_out else "the worktree is on a detached HEAD"
    # a name the caller gives is audited as given, so a divergence from the checkout stays visible
    source = "worktree" if args.branch in (None, "HEAD") else "named"
    branch = checked_out if source == "worktree" else args.branch
    if branch is None:
        return refuse({"code": "audit-head-detached",
                       "message": f"detached HEAD, no branch to read in: {args.worktree}; "
                                  "name one with --branch"}, args.json)
    if not _branch_ok(worktree, branch):
        return refuse({"code": "audit-ref-invalid",
                       "message": f"not a branch name: {branch} ({here})"}, args.json)
    errors: list[dict] = []
    env = _inert_env(worktree, errors)
    resolved = {}
    asked = [("base", args.base), ("branch", f"refs/heads/{branch}"), *(("sha", s) for s in args.sha)]
    commits = _commits(worktree, [ref for _label, ref in asked], env)   # one read for every ref, or one per ref
    for n, (label, ref) in enumerate(asked):
        sha = commits[n] if commits is not None else _commit(worktree, ref, env)
        if sha is None:
            return refuse({"code": "audit-ref-invalid",
                           "message": f"{label} does not resolve to a commit: {ref}"
                                      + (f" ({here})" if label == "branch" else "")}, args.json)
        resolved[ref] = sha
    base, tip = resolved[args.base], resolved[f"refs/heads/{branch}"]
    cache: dict = {}   # what several checks read, read once
    raw = _raw(worktree, f"{base}...{tip}", env, cache)
    _prefetch(worktree, env, cache, [f"{base}:{MODULES}", f"{tip}:scripts/verify_repo.sh"] + [
        f"{rev}:{p}" for _h, p in raw or [] if TEST_PATH.search(p) or GATE_PATH.search(p) for rev in (base, tip)])
    _prime_ancestry(worktree, env, cache, [f"refs/heads/{branch}", "HEAD"])

    ancestry = {}
    for sha in args.sha:
        code, _out, err = _git_run(worktree, *SAFE, "merge-base", "--is-ancestor", resolved[sha], tip,
                                   env=env)
        if code > 1:                      # 1 is the answer "no"; anything above it is git failing
            errors.append(_error(("merge-base", "--is-ancestor"), code, err))
        ancestry[sha] = code == 0
    head_omitted: list[int] = []
    payload = {
        "ok": True,
        "errors": errors,                 # first on purpose: the MCP guard cuts from the end, and these
        "complete": True,                 # two make the verifier fail closed (`complete` is set last)
        "worktree": worktree,
        "base": {"ref": args.base, "sha": base},
        "branch": {"ref": branch, "sha": tip, "source": source, "checkedOut": checked_out},
        "status": _status(worktree, env, errors),
        "stash": _lines(worktree, "stash", "list", env=env, errors=errors),
        "commits": _lines(worktree, "log", "--oneline", f"{base}..{tip}", env=env, errors=errors),
        "changed": [p for _h, p in raw if p] if raw is not None else _paths(worktree, f"{base}...{tip}", env, errors),
        "ancestry": ancestry,
        "grants": [],
        "reflog": {"branch": _reflog(worktree, f"refs/heads/{branch}", env, errors, cache),
                   "head": _reflog(worktree, "HEAD", env, errors, cache, branch=branch, omitted=head_omitted)},
        "rewrites": {"branch": _rewrites(worktree, f"refs/heads/{branch}", env, errors, cache=cache),
                     "head": _rewrites(worktree, "HEAD", env, errors, branch=branch, cache=cache)},
    }
    payload["reflog"]["headOmitted"] = head_omitted[0] if head_omitted else 0
    copies = _generated(worktree, base, tip, payload["changed"], env, errors, cache)
    payload["generated"] = list(copies)
    payload["concluded"] = _concluded(worktree, base, tip, branch, payload["changed"], env, errors)
    payload["renamed"] = _renamed(worktree, base, tip, payload["changed"], env, errors)
    payload["grants"] = _grants(worktree, base, tip, payload["changed"], env, errors,
                                copies, cache)
    payload["lowered"] = _lowered(worktree, base, tip, env, errors, cache)
    payload["probes"] = _probes(worktree, base, tip, payload["generated"], env, errors, cache)
    payload["complete"] = not errors

    lines = [f"worktree: {worktree}", f"branch: {branch} ({tip[:12]}) over {args.base}, "
             + ("read from the worktree" if source == "worktree" else "named by the caller")
             + f"; {here}",
             f"commits: {len(payload['commits'])}", f"changed: {len(payload['changed'])} path(s)",
             f"generated: {len(payload['generated'])} path(s)",
             f"concluded: {len(payload['concluded'])} path(s)",
             f"renamed: {len(payload['renamed'])} path(s)",
             f"status: {len(payload['status'])} entries", f"stash: {len(payload['stash'])} entries",
             f"grants added: {sum(len(g['added']) for g in payload['grants'])}",
             f"lowered: {len(payload['lowered'])} entr(ies)",
             "probes: {required} ({lines} line(s), threshold {threshold})".format(**payload["probes"])]
    lines += [f"ERROR {e['read']} (exit {e['code']}): {e['message']}" for e in errors]
    lines += [f"ancestor {s}: {'yes' if ok else 'NO'}" for s, ok in payload["ancestry"].items()]
    emit(args.json, payload, "\n".join(lines))
    return 0
