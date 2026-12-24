"""`cq git promotion-branch` — the branch a selective promotion opens its PR from (spec 2696).

Cuts `--name` from `<remote>/<releaseBranch>` and copies, with `cherry-pick -x`, the pending commits
of the chosen specs in the integration branch's own order (`at` in the inventory), interleaved between
specs: any other order makes a false conflict. It never fetches and never pushes: the caller fetches
`<remote>` first and pushes through `cq git push`.

Generated files (`shared.git.generated`, globs) and their command (`shared.git.regenerate`, run
without a shell at the repository root, with a timeout): on a conflict touching only generated
files the branch's own version stays, and every copy that touches a generated file is regenerated,
the result entering that same commit. Those commits — the one that concludes a picked conflict and
the amend of a regeneration — run with the repository's hooks on; a hook that refuses stops the run
(`git-promotion-hook-refused`) with its output, the branch as it stands.

A record inside the git directory keeps what the branch cannot say: the commit it was `cut` from, the
copies that came out `empty` and the one `unfinished`, a clean copy whose commit is being completed.
A commit is handled once: the trailers since the cut and `empty` say which are. With one still to
copy, `--resume` refuses (`git-promotion-state-unknown`) without the record, or when the integration
branch has it before one already copied. It rewrites a commit only when `unfinished` names HEAD, HEAD
carries the copy's trailer and no remote-tracking ref contains it, else refuses
(`git-promotion-regenerate-unfinished`). After a refused amend, it takes the fix staged in files of
that commit.

A conflict on a source file stops the run (`git-promotion-conflict`) with the files and the original
commit's diff; the person promoting resolves it — the primary prevails, so a hotfix already there is
kept — stages it and reruns with `--resume`.

A chosen spec in doubt (an equal patch on the primary with no trailer, or a trailer on a copy that
brought only part of the commit) refuses
(`git-promotion-doubtful-spec`) before anything is cut; a spec with only some commits in doubt goes
on only when each of those changes nothing on the primary, and the payload's `doubts` says so.

A run that leaves the branch with no commit over the primary is refused by the command
(`git-promotion-nothing-to-apply`): there is no PR to open.

Exit 0 ok · 2 refusal or a stop the caller resolves."""
from __future__ import annotations

import json
import os
import shlex
import subprocess

from quenching.common.config import GitFlowRefusal, declared_generated, load_config, resolve_promotion
from quenching.common.output import OK, REFUSAL, emit, emit_err, refuse
from quenching.common.remote import without_credentials
from quenching.git.copies import is_generated
from quenching.git.inventory import (TRAILER_RE, InventoryRefusal, build_inventory, copied_from,
                                     doubt_text, reverted_text)

REGENERATE_TIMEOUT_S = 900
DIFF_LIMIT = 20000
_ABSENT_REMEDY = ("a spec merged on the integration branch and not listed is already on the primary by "
                  "a `(cherry picked from commit <sha>)` line; to bring it again, cherry-pick it on a "
                  "branch cut from the primary and open its PR")


class PromotionStop(Exception):
    def __init__(self, err: dict) -> None:
        super().__init__(err["message"])
        self.err = err


def _stop(code: str, message: str, **extra) -> PromotionStop:
    return PromotionStop({"code": code, "exit": REFUSAL, "message": message, **extra})


def _run(repo: str, *argv: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    """One git command with no timeout of its own: a commit runs the repository's hooks."""
    return subprocess.run(["git", *argv], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", input=input_text)


def _out(repo: str, *argv: str) -> str:
    proc = _run(repo, *argv)
    return proc.stdout if proc.returncode == 0 else ""


def _git_path(repo: str, name: str) -> str:
    path = _out(repo, "rev-parse", "--git-path", name).strip()
    return path if os.path.isabs(path) else os.path.join(repo, path)


def _picking(repo: str) -> str | None:
    """The sha `CHERRY_PICK_HEAD` names while a pick is in progress, else None."""
    if not os.path.exists(_git_path(repo, "CHERRY_PICK_HEAD")):
        return None
    return _out(repo, "rev-parse", "CHERRY_PICK_HEAD").strip() or None


def _paths(repo: str, *argv: str) -> list[str]:
    """A git path list read with `-z`: git quotes and escapes a non-ASCII name otherwise."""
    return [p for p in (chunk.lstrip("\n") for chunk in _out(repo, *argv).split("\0")) if p]


def _status(repo: str, untracked: str) -> list[tuple[str, str]]:
    """`(XY, path)` of every entry of `git status`."""
    return [(entry[:2], entry[3:]) for entry in _paths(
        repo, "status", "--porcelain", "-z", "--no-renames", f"--untracked-files={untracked}")]


def _dirty(repo: str) -> list[str]:
    return [path for _, path in _status(repo, "no")]


def _unmerged(repo: str) -> list[str]:
    return _paths(repo, "diff", "--name-only", "-z", "--diff-filter=U")


def _resumable(repo: str, source: str, globs: list[str]) -> bool:
    """What a refused amend may leave for `--resume`: generated files, and changes to the files of
    the commit in progress that are wholly staged."""
    mine = set(_touched(repo, "HEAD")) | set(_touched(repo, source))
    return (all(is_generated(path, globs) or (xy[1] == " " and path in mine)
                for xy, path in _status(repo, "no"))
            and not any(xy == "??" and path in mine and not is_generated(path, globs)
                        for xy, path in _status(repo, "all")))


def _touched(repo: str, sha: str) -> list[str]:
    return _paths(repo, "show", "--no-renames", "--name-only", "-z", "--format=", sha)


def _applied_sources(repo: str, base: str, tip: str = "HEAD") -> set[str]:
    """The integration shas the promotion branch already carries, by trailer."""
    return set().union(*(copied_from(repo, body, strict=True) for body in _out(
        repo, "log", "--format=%B%x1e", f"{base}..{tip}").split("\x1e")))


def _record_path(repo: str, branch: str) -> str:
    """The record of `branch`, shared by every worktree of the clone."""
    common = _out(repo, "rev-parse", "--git-common-dir").strip()
    return os.path.join(repo, common, "quenching-promotion", branch.replace("/", "%2F"))


def _record(repo: str, branch: str) -> dict | None:
    """`{cut, empty, unfinished}`, None when this clone holds no readable record of the branch."""
    try:
        with open(_record_path(repo, branch), encoding="utf-8") as fh:
            return {"cut": None, "empty": [], "unfinished": None, **json.load(fh)}
    except (OSError, ValueError, TypeError):
        return None


def _note(repo: str, branch: str, **changes) -> None:
    path = _record_path(repo, branch)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.tmp", "w", encoding="utf-8") as fh:
        json.dump({**(_record(repo, branch) or {}), **changes}, fh)
    os.replace(f"{path}.tmp", path)


def _unfinished(repo: str, base: str, branch: str, globs: list[str]) -> str | None:
    """The source of the copy on `branch` whose commit is not whole, None when there is none.
    Raises when that copy may not be rewritten."""
    record = _record(repo, branch)
    if not record or not record["unfinished"]:
        return None
    sha, source = record["unfinished"]
    tip = _out(repo, "rev-parse", f"refs/heads/{branch}").strip()
    if source not in _applied_sources(repo, record["cut"] or base, tip):
        _note(repo, branch, unfinished=None)   # the copy left the branch
        return None
    if tip == sha and source in TRAILER_RE.findall(_out(repo, "log", "-1", "--format=%B", tip)):
        remote = _run(repo, "for-each-ref", "--contains", sha, "--format=%(refname)", "refs/remotes")
        if remote.returncode == 0 and not remote.stdout.strip():
            return source
    later = _paths(repo, "log", "--no-renames", "--name-only", "-z", "--format=", f"{sha}..{tip}")
    if any(is_generated(p, globs) for p in later):
        _note(repo, branch, unfinished=None)   # the person committed the generator's output on top
        return None
    raise _stop("git-promotion-regenerate-unfinished",
                "a copy was never completed and its commit can no longer be rewritten (pushed, or "
                "not HEAD)", source=source, commit=sha,
                remedy="run the generator, commit the result on top, then rerun with --resume; if "
                       f"it changes nothing, set `unfinished` to null in {_record_path(repo, branch)}")


def _regenerate(repo: str, command: str | None, globs: list[str]) -> None:
    """Run the declared command and stage what it changed among the generated files.
    A failure raises `git-promotion-regenerate-failed`."""
    if command:
        try:
            proc = subprocess.run(shlex.split(command), cwd=repo, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=REGENERATE_TIMEOUT_S)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise _stop("git-promotion-regenerate-failed",
                        f"shared.git.regenerate could not run: {exc}", command=command)
        if proc.returncode != 0:
            raise _stop("git-promotion-regenerate-failed",
                        f"shared.git.regenerate exited {proc.returncode}", command=command,
                        output=without_credentials(proc.stdout + proc.stderr)[-DIFF_LIMIT:])
    if globs:
        picked = [p for _, p in _status(repo, "all") if is_generated(p, globs)]
        if picked:
            _run(repo, "add", "-A", "--", *picked)


def _message(repo: str, source: str) -> str:
    """The pick's message without git's commented lines, with the `-x` trailer guaranteed."""
    try:
        with open(_git_path(repo, "MERGE_MSG"), encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        text = _out(repo, "log", "-1", "--format=%B", source)
    lines = [ln for ln in text.splitlines() if not ln.startswith("#")]
    text = "\n".join(lines).strip()
    trailer = f"(cherry picked from commit {source})"
    if trailer not in text:
        text = f"{text}\n\n{trailer}"
    return text + "\n"


def _commit(repo: str, argv: list[str], source: str, spec: str,
            input_text: str | None = None) -> None:
    proc = _run(repo, "commit", *argv, input_text=input_text)
    if proc.returncode != 0:
        raise _stop("git-promotion-hook-refused",
                    "a hook refused the promotion commit; the branch is left as it stands",
                    spec=spec, source=source, output=without_credentials(proc.stdout + proc.stderr)[-DIFF_LIMIT:],
                    remedy="fix what the hook names, stage it, then rerun with --resume")


def _finish(repo: str, source: str, spec: str, globs: list[str], command: str | None,
            picking: bool, resuming: bool = False) -> bool | None:
    """Regenerate when the copy touches a generated file, then conclude the commit: the pick's
    own when one is in progress, else an amend of the clean copy. True when the command ran; None
    when the copy ended empty, was recorded and dropped (skipped, or the clean copy just made taken
    back; `resuming` never drops a commit)."""
    touches = any(is_generated(p, globs) for p in _touched(repo, source)) if globs else False
    branch = _out(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    record = _record(repo, branch) or {"empty": []}
    empty = [*record["empty"], source]
    if touches:
        if not picking:
            _note(repo, branch, unfinished=[_out(repo, "rev-parse", "HEAD").strip(), source])
        _regenerate(repo, command, globs)
    if picking:
        if _run(repo, "diff", "--cached", "--quiet").returncode == 0:
            _note(repo, branch, empty=empty)
            _run(repo, "cherry-pick", "--skip")
            return None
        _commit(repo, ["--cleanup=verbatim", "-F", "-"], source, spec,
                input_text=_message(repo, source))
    elif _run(repo, "diff", "--cached", "--quiet").returncode != 0:
        amend = ["--amend", "--no-edit"]
        if _run(repo, "diff", "--cached", "--quiet", "HEAD~1").returncode == 0:
            # regenerated back to the branch's own content: the copy carries nothing
            if not resuming:
                _run(repo, "reset", "-q", "--soft", "HEAD~1")
                _note(repo, branch, empty=empty, unfinished=None)
                return None
            amend.append("--allow-empty")
        _commit(repo, amend, source, spec)
    if touches and not picking:
        _note(repo, branch, unfinished=None)
    return touches and command is not None


def _pick(repo: str, source: str, spec: str, globs: list[str], command: str | None) -> dict:
    proc = _run(repo, "cherry-pick", "-x", source)
    if proc.returncode == 0:
        regenerated = _finish(repo, source, spec, globs, command, picking=False)
        if regenerated is None:
            return {"spec": spec, "source": source, "sha": None, "regenerated": False,
                    "skipped": "empty"}
        return {"spec": spec, "source": source, "sha": _out(repo, "rev-parse", "HEAD").strip(),
                "regenerated": regenerated}
    if not _picking(repo):
        raise _stop("git-promotion-pick-failed", "git cherry-pick failed without a pick in progress",
                    spec=spec, source=source, output=without_credentials(proc.stdout + proc.stderr)[-DIFF_LIMIT:])
    return _settle(repo, source, spec, globs, command)


def _settle(repo: str, source: str, spec: str, globs: list[str], command: str | None) -> dict:
    """A pick in progress: keep the branch's side of generated conflicts, stop on a source one,
    else conclude it (`_finish` drops a copy that turned out empty)."""
    conflicts = _unmerged(repo)
    generated = [p for p in conflicts if is_generated(p, globs)]
    for path in generated:
        if _run(repo, "checkout", "--ours", "--", path).returncode != 0:
            # deleted on the branch: leaves the tree too, or the regeneration's add brings it back
            _run(repo, "rm", "-q", "-f", "--", path)
        else:
            _run(repo, "add", "--", path)
    source_conflicts = [p for p in conflicts if p not in generated]
    if source_conflicts:
        diff = _out(repo, "show", "--format=%H %s%n", source)
        raise _stop("git-promotion-conflict",
                    "a source file conflicts; the primary prevails — resolve keeping a hotfix "
                    "already on it, stage the result, then rerun with --resume",
                    spec=spec, source=source, files=source_conflicts, generatedKept=generated,
                    diff=diff[:DIFF_LIMIT], truncated=len(diff) > DIFF_LIMIT)
    regenerated = _finish(repo, source, spec, globs, command, picking=True)
    if regenerated is None:
        return {"spec": spec, "source": source, "sha": None, "regenerated": False,
                "skipped": "empty"}
    return {"spec": spec, "source": source, "sha": _out(repo, "rev-parse", "HEAD").strip(),
            "regenerated": regenerated}


def _complete(repo: str, source: str, spec: str, globs: list[str],
              command: str | None) -> dict | None:
    """HEAD is the unfinished copy of `source` (a regeneration that failed, a hook that refused the
    amend): regenerate it again and amend only when something differs."""
    unstaged = [path for xy, path in _status(repo, "no") if xy[1] != " "]
    if unstaged:
        _run(repo, "add", "-A", "--", *unstaged)
    before = _out(repo, "rev-parse", "HEAD").strip()
    regenerated = _finish(repo, source, spec, globs, command, picking=False, resuming=True)
    after = _out(repo, "rev-parse", "HEAD").strip()
    if after == before:
        return None
    return {"spec": spec, "source": source, "sha": after, "regenerated": bool(regenerated)}


def _changes_primary(repo: str, release: str, sha: str) -> bool | None:
    """Whether applying `sha` alone on the tip of `release` would change it, a conflict included.
    Below git 2.40 there is no `merge-tree --merge-base`: then only a primary that already holds
    every path as `sha` left it answers False, and anything else is None, git cannot tell."""
    proc = _run(repo, "merge-tree", "--write-tree", f"--merge-base={sha}^1", release, sha)
    if proc.returncode in (0, 1):
        return (proc.returncode == 1
                or proc.stdout.split()[:1] != _out(repo, "rev-parse", f"{release}^{{tree}}").split())
    paths = _touched(repo, sha)
    same = _run(repo, "ls-tree", "-z", release, "--", *paths), _run(repo, "ls-tree", "-z", sha, "--", *paths)
    return False if all(p.returncode == 0 for p in same) and same[0].stdout == same[1].stdout else None


def _refuse_doubts(repo: str, release: str, inventory: dict, wanted: list[str]) -> None:
    """A chosen spec in doubt stops the run for a person: all of its pending commits matched by
    patch, or one of them that would change the primary (it may restore what was deleted there)."""
    held = [row for row in inventory["doubtful"] if row["spec"] in wanted]
    unsure: list[str] = []
    for row in inventory["specs"]:
        if row["spec"] in wanted and row["doubts"]:
            answers = {d["sha"]: _changes_primary(repo, release, d["sha"]) for d in row["doubts"]}
            unsure += [sha[:9] for sha, changes in answers.items() if changes is None]
            if any(changes is not False for changes in answers.values()):
                held.append(row)
    if held:
        reason = (f"this git cannot tell whether applying {', '.join(unsure)} would change the primary "
                  "(`git merge-tree --merge-base` needs git 2.40), so it is a doubt. ") if unsure else ""
        raise _stop("git-promotion-doubtful-spec",
                    "what the primary has of it is a doubt, not a proof; a person decides",
                    doubtful=[{"spec": r["spec"], "doubts": r["doubts"]} for r in held],
                    remedy=reason + "; ".join(doubt_text(row) for row in held))


def _left(repo: str, name: str, base: str, todo: dict[str, str], listed: set[str],
          picking: str | None) -> tuple[list[str], dict[str, str]]:
    """`(sources still to copy, {source handled: why})` of an existing branch, `todo` in the
    integration's order. Raises when the branch is not a run this clone recorded over that order."""
    record = _record(repo, name)
    cut = (record or {}).get("cut") or base
    handled = dict.fromkeys(_applied_sources(repo, cut, f"refs/heads/{name}"), "already-applied")
    handled.update(dict.fromkeys((record or {}).get("empty", []), "empty"))
    current = {picking} if picking else set()
    left = [s for s in todo if s not in handled and s not in current]
    strange = [s for s in (*handled, *current) if s in listed | current and s not in todo]
    late = [s for s in list(todo)[list(todo).index(left[0]):] if s not in left] if left else []
    if strange or late or (left and record is None):
        why = ("it carries commits the chosen specs do not" if strange else
               "the integration branch has what is left before what was copied" if late else
               "this clone has no record of what was already handled")
        raise _stop("git-promotion-state-unknown", f"`{name}` cannot be continued: {why}",
                    branch=name, sources=strange or late or left,
                    remedy="build the promotion again under another --name, without --resume")
    return left, handled


def promote(repo: str, cfg: dict, flow: dict, specs: list[str], name: str,
            remote: str = "origin", resume: bool = False) -> dict:
    """Build or resume the promotion branch; raises `GitFlowRefusal`, `InventoryRefusal` or
    `PromotionStop`."""
    if resolve_promotion(cfg, flow) != "selective":
        raise _stop("git-promotion-not-selective",
                    "shared.git.promotion is `merge`: /quenching-git promote merges the whole "
                    "integration branch, there is no promotion branch to build",
                    remedy="declare shared.git.promotion: selective")
    picking = _picking(repo)
    if picking and not resume:
        raise _stop("git-promotion-pick-in-progress",
                    "a cherry-pick is in progress; finish it with --resume or abort it",
                    source=picking)
    current = _out(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    exists = bool(_out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}").strip())
    if exists and not resume:
        raise _stop("git-promotion-branch-exists", f"branch `{name}` already exists",
                    branch=name, remedy="pass --resume to continue it, or choose another --name")
    globs, command = declared_generated(cfg)
    base = f"{remote}/{flow['releaseBranch']}"
    unfinished = _unfinished(repo, base, name, globs) if resume and exists and not picking else None
    dirty = _dirty(repo)
    pending_amend = bool(unfinished and current == name and dirty
                         and _resumable(repo, unfinished, globs))
    if dirty and not picking and not pending_amend:
        raise _stop("git-promotion-dirty", "the working tree has uncommitted changes",
                    paths=dirty, remedy="commit or set them aside first")
    if picking and current != name:
        raise _stop("git-promotion-pick-in-progress",
                    f"a cherry-pick is in progress on `{current}`, not on `{name}`",
                    source=picking)
    inventory = build_inventory(repo, cfg, flow, remote)
    listed = {row["spec"]: row for row in inventory["specs"]}
    wanted = [str(s).strip().lstrip("#") for s in specs if str(s).strip()]
    _refuse_doubts(repo, base, inventory, wanted)
    unknown = [s for s in wanted if s not in listed]
    if unknown or not wanted:
        held = [reverted_text(row) for row in inventory["reverted"] if row["spec"] in unknown]
        raise _stop("git-promotion-unknown-spec",
                    "every --specs id must be listed by `cq git inventory`",
                    unknown=unknown, listed=list(listed), remedy="; ".join(held) or _ABSENT_REMEDY)
    rows = [row for row in inventory["specs"] if row["spec"] in wanted]
    order = sorted((c["at"], c["sha"], row["spec"]) for row in reversed(rows) for c in row["commits"])
    todo = {sha: spec for _, sha, spec in order}
    left, handled = list(todo), {}
    if exists:
        left, handled = _left(repo, name, base, todo,
                              {c["sha"] for row in inventory["specs"] for c in row["commits"]}, picking)
    else:
        _note(repo, name, cut=_out(repo, "rev-parse", base).strip(), empty=[], unfinished=None)
    if current != name:
        proc = _run(repo, "switch", *([] if exists else ["--no-track", "-c"]), name,
                    *([] if exists else [base]))
        if proc.returncode != 0:
            raise _stop("git-promotion-cut-failed", f"could not switch to `{name}` from `{base}`",
                        output=without_credentials(proc.stdout + proc.stderr))
    applied = []
    if picking:
        if _unmerged(repo):
            raise _stop("git-promotion-conflict", "the pick in progress still has unmerged files",
                        source=picking, files=_unmerged(repo),
                        remedy="resolve and stage them, then rerun with --resume")
        applied.append(_settle(repo, picking, todo[picking], globs, command))
    elif unfinished:
        completed = _complete(repo, unfinished, todo.get(unfinished, "?"), globs, command)
        if completed:
            applied.append(completed)
    applied += [_pick(repo, sha, todo[sha], globs, command) for sha in left]
    skipped = [{"spec": spec, "source": sha, "reason": handled[sha]} for sha, spec in todo.items()
               if sha in handled and all(a["source"] != sha for a in applied)]
    return {"branch": name, "base": base, "specs": [row["spec"] for row in rows],
            "resumed": bool(resume and exists),
            "doubts": [{"spec": row["spec"], **d} for row in rows for d in row["doubts"]],
            "applied": [a for a in applied if a.get("sha")],
            "skipped": skipped + [{"spec": a["spec"], "source": a["source"], "reason": "empty"}
                                  for a in applied if not a.get("sha")]}


def cmd_promotion_branch(args) -> int:
    from quenching.git.base import branch_flow
    cwd = os.getcwd()
    top = _out(cwd, "rev-parse", "--show-toplevel").strip()
    if not top:
        return emit_err(args.json, {"code": "git-promotion-no-repo", "exit": REFUSAL,
                                    "message": "not inside a git repository"})
    cfg = load_config(top, detect_provider_info=False)
    specs = [s for chunk in args.specs for s in chunk.split(",")]
    try:
        flow = branch_flow(top, cfg, remote=args.remote)
        payload = promote(top, cfg, flow, specs, args.name, args.remote, args.resume)
        if not _out(top, "rev-list", "--max-count=1", f"{payload['base']}..{payload['branch']}").strip():
            raise _stop("git-promotion-nothing-to-apply",
                        "every copy came out empty: the primary already has what these specs write, "
                        "and the branch has no commit to open a PR from", branch=payload["branch"],
                        skipped=payload["skipped"],
                        remedy="open no PR and stamp nothing; compare the specs with the primary and "
                               "delete the branch")
    except PromotionStop as exc:
        return refuse({k: v for k, v in exc.err.items() if k != "exit"}, args.json, [])   # with the remedy
    except (GitFlowRefusal, InventoryRefusal) as exc:
        return emit_err(args.json, exc.err)
    lines = [f"branch: {payload['branch']} (from {payload['base']})"]
    lines += [f"applied {a['source'][:7]} -> {a['sha'][:7]} spec {a['spec']}"
              + (" (regenerated)" if a["regenerated"] else "") for a in payload["applied"]]
    lines += [f"skipped {s['source'][:7]} spec {s['spec']} ({s['reason']})" for s in payload["skipped"]]
    lines += [f"in doubt {d['sha'][:7]} spec {d['spec']}: same patch as "
              f"{', '.join(p[:7] for p in d['primary'])}, and it changes nothing on the primary"
              for d in payload["doubts"]]
    emit(args.json, {"ok": True, **payload}, "\n".join(lines))
    return OK
