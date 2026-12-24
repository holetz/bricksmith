"""`cq git commit` — the one deterministic commit boundary of `/quenching-specs execute`.

Commits the index with the subject the caller passes: it never amends and never passes
`--no-verify`, so the repository's hooks run. The caller resolves the subject
(`.agents/quenching/references/git/commit.md` §Commit messages); this verb refuses a blank one rather than
derive a generic one, refuses an empty index, and reports the subject git actually recorded.

`--path` stages exactly the named paths first, and refuses when the index already holds a staged
path outside them. A refusal or a commit git rejects puts the index back as it was.

Whether this call committed is read from HEAD before and after, not from `git commit` returning:
unmoved, nothing was committed; moved to a commit on the same ref, over the old HEAD, with the
subject asked for, that is it; moved any other way (`head-unclear`), nothing is undone or ticked.
When only the subject differs after a `git commit` that succeeded, a hook rewrote it: a plain call
answers `ok` with `subjectMatches: false`, a `--spec` call leaves the task unticked and names the
call that ticks it.

`--spec` with `--task` ticks the task with the recorded subject and sha once the commit exists;
whatever the tick would refuse is refused before anything is staged. `--renew` (CLI only) then
renews the spec's reservation.

Exit 0 committed · 1 git refused the commit (HEAD unchanged), HEAD moved some other way
(`head-unclear`), or it landed and the tick or the reservation did not follow or anything else
raised (`sha` in the payload: never commit again) ·
2 refusal: a present `index.lock` (`git-index-lock`), blank or missing option value, nothing
staged, a path or task refused, or an unreadable `--body-file` · 130 interrupted (after a commit,
with the same answer).

`--body-file <path>` adds a body (provenance, co-authors, an ADR reference) after a blank line; the
subject check stays: `subjectMatches` compares the recorded first line with the subject passed."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from types import SimpleNamespace

from quenching.common.config import find_repo_root
from quenching.common.output import FINDINGS, OK, REFUSAL, emit, emit_err, refuse, shell_line
from quenching.common.output import caller_root
from quenching.common.remote import without_credentials


def _git(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *argv], capture_output=True, text=True, encoding="utf-8", errors="replace")


def _index_lock_refusal(as_json: bool) -> int | None:
    """A present `index.lock` refuses by name, before git's raw fatal; the verb never removes it."""
    lock = os.path.abspath(_git("rev-parse", "--git-path", "index.lock").stdout.strip() or ".git/index.lock")
    if not os.path.exists(lock):
        return None
    remove = shell_line(["del" if os.name == "nt" else "rm", lock])
    return refuse({"code": "git-index-lock", "lock": lock,
                   "ageSeconds": int(time.time() - os.path.getmtime(lock)), "remove": remove,
                   "message": "index.lock exists; remove it only when no git process runs in "
                              f"this worktree: {remove}"}, as_json)


def _refused(as_json: bool, message: str, code: str | None = None, **extra) -> int:
    return emit_err(as_json, {**({"code": code} if code else {}), **extra,
                              "message": message, "exit": REFUSAL})


def _listed(*argv: str) -> list[str]:
    """The NUL-separated names a git command prints."""
    return [name for name in _git(*argv).stdout.split("\0") if name]


def _named_paths(paths: list[str]) -> tuple[str, list[str], str | None]:
    """`(toplevel, names relative to it, refusal)` for the `--path` values."""
    top = os.path.realpath(_git("rev-parse", "--show-toplevel").stdout.strip() or ".")
    names = []
    for path in paths:
        full = os.path.abspath(path)
        # The parent is resolved and the name is not: a symlink named here is staged as the link.
        full = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        try:
            name = os.path.relpath(full, top).replace(os.sep, "/")
        except ValueError:      # another drive on Windows
            name = ".."
        if not path.strip() or name in (".", "..") or name.startswith("../"):
            return top, [], (f"--path {path!r} is blank, the repository root or outside the "
                             "worktree; name the files to commit")
        names.append(name)
    return top, names, None


def _covers(names: list[str], path: str) -> bool:
    return any(path == name or path.startswith(name + "/") for name in names)


def _stage(top: str, names: list[str], as_json: bool) -> int | None:
    """Stage exactly `names`; a refusal when the index already holds anything else."""
    # `diff.relative` and a submodule's `ignore` setting would hide what is staged.
    staged = _listed("diff", "--cached", "--no-relative", "--ignore-submodules=none", "--name-only",
                     "--no-renames", "-z")
    others = [path for path in staged if not _covers(names, path)]
    if others:
        return _refused(as_json, "the index already holds staged paths that --path does not name, "
                                 f"and the commit would carry them: {', '.join(others)}",
                        "git-commit-staged-outside", paths=others)
    # A removal already staged (`git rm`) is in neither tree: `git add` would refuse its name.
    add = [n for n in names
           if os.path.lexists(os.path.join(top, n)) or _listed("-C", top, "ls-files", "-z", "--", n)
           or not any(_covers([n], path) for path in staged)]
    if not add:
        return None
    done = _git("-C", top, "--literal-pathspecs", "add", "-A", "--", *add)
    if done.returncode != 0:
        return _refused(as_json, f"git add failed: {without_credentials(done.stderr).strip()}", "git-commit-path")
    return None


def _index_snapshot() -> tuple[str, bytes | None, int]:
    index = os.path.abspath(_git("rev-parse", "--git-path", "index").stdout.strip())
    try:
        with open(index, "rb") as handle:
            return index, handle.read(), os.fstat(handle.fileno()).st_mtime_ns
    except FileNotFoundError:
        return index, None, 0


def _restore_index(snapshot: tuple[str, bytes | None, int]) -> None:
    """Put the index back byte for byte, under git's own lock. The mtime goes back too: a newer
    one would make git trust the stat of a file changed in the same instant it was staged."""
    index, data, mtime = snapshot
    try:
        if data is None:
            if os.path.exists(index):
                os.remove(index)
            return
        with open(index + ".lock", "xb") as handle:
            handle.write(data)
        os.utime(index + ".lock", ns=(mtime, mtime))
        os.replace(index + ".lock", index)
    except OSError as exc:      # another git holds the lock: the refusal still gets said
        print(f"warning: the index was not put back: {exc}", file=sys.stderr)


INTERRUPTED = 130    # the shell's code for a run ended by SIGINT


def _head() -> tuple[str, str] | None:
    """`(ref, sha)` of HEAD: ref `""` when detached, sha `""` before the first commit; None when
    git cannot say."""
    ref = _git("symbolic-ref", "-q", "HEAD")
    sha = _git("rev-parse", "-q", "--verify", "HEAD")
    codes = (ref.returncode, sha.returncode)
    if any(code not in (0, 1) for code in codes) or codes == (1, 1):
        return None
    return ref.stdout.strip(), sha.stdout.strip()


def _merge_heads() -> list[str]:
    """The other parents a merge in progress gives the next commit."""
    path = _git("rev-parse", "--git-path", "MERGE_HEAD").stdout.strip()
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().split()
    except FileNotFoundError:
        return []


def _read_commit(sha: str) -> tuple[list[str], str] | None:
    """`(parents, subject)` from the raw object, which no configuration converts. The message is
    the UTF-8 this verb wrote, whatever `i18n.commitEncoding` labelled it; bytes that are not
    UTF-8 are read by that label."""
    done = subprocess.run(["git", "cat-file", "commit", sha], capture_output=True)
    if done.returncode != 0:
        return None
    header, _, message = done.stdout.partition(b"\n\n")
    fields = [line.partition(b" ") for line in header.split(b"\n")]
    parents = [value.decode("ascii") for name, _, value in fields if name == b"parent"]
    encoding = next((value.decode("ascii", "replace") for name, _, value in fields
                     if name == b"encoding"), "utf-8")
    try:
        text = message.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = message.decode(encoding, "replace")
        except LookupError:
            text = message.decode("utf-8", "replace")
    # `%s`: the first paragraph on one line.
    first = text.lstrip("\n").split("\n\n")[0]
    return parents, " ".join(line.rstrip() for line in first.split("\n")).rstrip()


def _placed_subject(before: tuple[str, str], after: tuple[str, str],
                    merged: list[str]) -> str | None:
    """The subject of the new HEAD when it sits where this call's commit would: the same ref and
    the old HEAD as first parent (every parent, in a merge). None anywhere else."""
    shown = None if after[0] != before[0] else _read_commit(after[1])
    if shown is None:
        return None
    parents, recorded = shown
    old = [before[1]] if before[1] else []
    over = parents == old + merged if merged else parents[:1] == old
    return recorded if over else None


def _asked(subject: str, recorded: str) -> bool:
    """Whether `recorded` carries the subject asked for; a hook may add to it."""
    return " ".join(subject.split("\n\n")[0].split()) in " ".join(recorded.split())


def _where(head: tuple[str, str] | None) -> str:
    if head is None:
        return "unreadable"
    return f"{head[0].removeprefix('refs/heads/') or 'detached'} at {head[1][:7] or 'no commit'}"


def _unclear(args, spec: str | None, before: tuple[str, str], after: tuple[str, str] | None,
             done: subprocess.CompletedProcess | None, interrupted: bool,
             changed: str | None = None) -> int:
    """HEAD moved in a way that is not this call's commit, or cannot be read: nothing is undone
    and nothing is ticked; say what HEAD was and is, and how to look and finish. `changed` is the
    subject a hook gave the commit of a `--spec` call, when only that differs."""
    from quenching.common.workspace import CQ

    branch = before[0].removeprefix("refs/heads/")
    inspect = [shell_line(["git", "status"]), shell_line(["git", "reflog", "-10"])]
    if branch and before[1]:
        inspect.append(shell_line(["git", "log", "--oneline", "-5", branch]))
    message = (f"HEAD was {_where(before)} and is {_where(after)}, so this call cannot tell whether "
               f"its commit is there: the index was not put back and nothing was ticked. Do not "
               f"commit again before looking: {'; '.join(inspect)}")
    if done is not None and done.returncode != 0:
        detail = without_credentials(done.stderr or done.stdout).strip()
        message += f". git commit exited {done.returncode}: {detail}"
    payload = {"ok": False, "reason": "head-unclear", "inspect": inspect}
    for name, head in (("headBefore", before), ("headAfter", after)):
        payload[name] = None if head is None else {"ref": head[0], "sha": head[1]}
    if spec is not None and changed is not None:
        ident = args.task.strip()
        payload.update(spec=spec, task=ident, sha=after[1], subject=changed)
        message = (f"committed {after[1][:7]}, but a hook changed the subject to '{changed}', so "
                   f"task {ident} is not ticked and nothing was undone. Do not commit again; "
                   f"tick it with: {_tick_call(payload, spec, ident, args.renew)}")
    elif spec is not None:
        ident = args.task.strip()
        call = shell_line([CQ, "specs", "task", spec, "--check", ident,
                           f"--subject={args.subject.strip()}"])
        payload.update(spec=spec, task=ident)
        message += (f". If your commit is there, tick task {ident} with its sha: "
                    f"{call} --commit <that sha>")
        if args.renew:
            message += f", then renew: {_renew_call(spec)}"
    payload["message"] = message
    emit(args.json, payload, f"error: {message}")
    return INTERRUPTED if interrupted else FINDINGS


def _task_refusal(spec: str, ident: str, subject: str, as_json: bool) -> tuple[str, int | None]:
    """`(spec id, None)` when `task --check` would accept this tick, asked before any write."""
    from quenching.git.pull import _spec_vs_head
    from quenching.specs.backends import open_backend
    from quenching.specs.commands.task import _find_task
    from quenching.specs.parse.epics import parse_items
    from quenching.specs.parse.fields import scalar_break
    from quenching.specs.parse.tasks import PIPE_FORM, SUBJECT_RE, verify_pipe_masked

    head = _git("symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    bad = _spec_vs_head(spec, head)
    if bad:
        return spec, _refused(as_json, bad["message"], bad["code"])
    backend, err = open_backend(find_repo_root(os.getcwd()))
    info, err = (None, err) if err else backend.read_spec(spec)
    if err or not info:
        return spec, _refused(as_json, (err or {}).get("message", "no such spec"),
                              (err or {}).get("code"))
    sid = str(info["id"])
    blocked = backend.write_blocker()
    if blocked:
        return spec, _refused(as_json, f"{blocked}; the tick would fail after the commit",
                              "sp-read-only")
    task = _find_task(info["tasks"], ident)
    if any(str(item["label"]) == ident for item in parse_items(info)):
        why = ("sp-link-derived-task", f"'{ident}' in {sid} is a member spec's item, never ticked")
    elif not task:
        why = ("sp-unknown-task", f"no task '{ident}' in {sid}")
    elif task["state"].lower() == "x":
        why = ("sp-task-already-checked", f"task '{ident}' of {sid} is already checked")
    elif verify_pipe_masked(task.get("verify")):
        why = ("sp-verify-pipe-masked", f"task '{ident}' declares `verify: {task['verify']}` — "
                                        f"{verify_pipe_masked(task['verify'])}; run it with no pipe or under "
                                        f"`set -o pipefail` with {PIPE_FORM}")
    elif not SUBJECT_RE.match(subject) or scalar_break(subject):
        why = ("sp-bad-subject", "a commit subject must be one non-empty line")
    else:
        return sid, None
    return sid, _refused(as_json, why[1], why[0])


def _tick(spec: str, ident: str, subject: str, sha: str) -> dict:
    """`cq specs task --check` in process. The commit exists: every failure is reported."""
    from quenching.git.pull import STALE_CODES, STALE_PAUSE_S, STALE_TRIES, _Quiet
    from quenching.specs.backends.base import BackendRefusal
    from quenching.specs.commands.task import cmd_task

    quiet = _Quiet()
    ns = SimpleNamespace(spec=spec, check=ident, uncheck=None, block=None, descope=None,
                         subject=subject, commit=sha, reason=None, replaced_by=None, json=True)
    try:
        for attempt in range(STALE_TRIES):
            try:
                code = cmd_task(ns, find_repo_root(os.getcwd()), quiet)
                break
            except BackendRefusal as exc:
                if exc.err.get("code") not in STALE_CODES or attempt == STALE_TRIES - 1:
                    raise
                time.sleep(STALE_PAUSE_S)
    except Exception as exc:  # noqa: BLE001 — a tick that blew up never hides the sha
        return {"ok": False, "message": str(exc)}
    if code != 0:
        return {"ok": False, "message": quiet.seen.get("message", f"task exited {code}")}
    return {"ok": True, "warnings": quiet.seen.get("warnings", [])}


def _renew_call(spec: str) -> str:
    from quenching.common.workspace import CQ

    return shell_line([CQ, "specs", "claim", "renew", spec])


def _tick_call(payload: dict, spec: str, ident: str, renew: bool) -> str:
    """The call that ticks an existing commit, under the target's own launcher; never commits.
    `renew` adds the reservation the run had still to renew."""
    from quenching.common.workspace import CQ

    sha, subject = payload["sha"], payload["subject"]
    payload["retry"] = retry = shell_line([CQ, "specs", "task", spec, "--check", ident,
                                           f"--subject={subject}", "--commit", sha])
    payload["retryTool"] = {"tool": "specs_write", "verb": "task", "spec": spec, "action": "check",
                            "task": ident, "subject": subject, "commit": sha, **caller_root()}
    if renew:
        payload["retry"] = retry = f"{retry} && {_renew_call(spec)}"
    return retry


def _broke_after_commit(args, spec: str | None, payload: dict, exc: Exception) -> int:
    """Anything that raised once the commit existed: the sha, what was done and what was not."""
    said = f"committed {payload['sha'][:7]}"
    if spec is not None:
        ident = args.task.strip()
        payload.update(spec=spec, task=ident)
        renew = args.renew and "claim" not in payload
        if not payload.get("ticked"):
            retry = _tick_call(payload, spec, ident, renew)
            said += f", task {ident} not ticked; finish with: {retry}"
        elif renew:
            payload["retry"] = retry = _renew_call(spec)
            said += f", task {ident} ticked, reservation not renewed; finish with: {retry}"
        else:
            said += f", task {ident} ticked"
    message = f"{said}. Then this failed: {type(exc).__name__}: {exc}. Do not commit again."
    payload.update(ok=False, reason="after-commit-failed", message=message)
    emit(args.json, payload, f"error: {message}")
    return INTERRUPTED if isinstance(exc, KeyboardInterrupt) else FINDINGS


def _renew(spec: str) -> dict:
    """`cq specs claim renew`. No reservation to renew is not a failure."""
    from quenching.git.pull import _Quiet
    from quenching.specs.commands.claim import cmd_claim

    quiet = _Quiet()
    ns = SimpleNamespace(claim_action="renew", claim_id=spec, remote="origin", session=None,
                         label=None, json=True)
    code = cmd_claim(ns, find_repo_root(os.getcwd()), quiet)
    reason = quiet.seen.get("reason")
    if code == 0 or reason == "absent":
        return {"ok": True, "renewed": code == 0}
    holder = (quiet.seen.get("heldBy") or {}).get("holder")
    # Exit 2 (git could not answer) is reported and the build goes on, as execute does.
    return {"ok": code != 1, "renewed": False, "reason": reason, "heldBy": holder,
            "message": quiet.seen.get("message") or f"held by {holder or 'nobody'}"}


def _after_commit(args, spec: str, payload: dict, human: str) -> int:
    """The tick and the renewal of a commit that exists; `payload` already carries its sha."""
    sha, subject, ident = payload["sha"], payload["subject"], args.task.strip()
    payload.update(spec=spec, task=ident)

    def stop(reason: str, message: str) -> int:
        payload.update(ok=False, reason=reason, message=message)
        emit(args.json, payload, f"{human}\nerror: {message}")
        return FINDINGS

    tick = _tick(spec, ident, subject, sha)
    if not tick["ok"]:
        retry = _tick_call(payload, spec, ident, args.renew)
        return stop("tick-failed", f"committed {sha[:7]}, task {ident} not ticked: "
                                   f"{tick['message']}. Do not commit again; run: {retry}")
    payload.update(ticked=True, warnings=tick["warnings"])
    human += f"\ntask {ident} of {spec} checked" + "".join(
        f"\nwarning: {w['message']} — {w['remedy']}" for w in tick["warnings"])
    if args.renew:
        payload["claim"] = claim = _renew(spec)
        if not claim["ok"]:
            return stop(claim["reason"], f"committed {sha[:7]} and ticked {ident}, but the "
                                         f"reservation is not this machine's: {claim['message']}. "
                                         "Do not commit again; taking it is the human's call")
        if "message" in claim:
            claim["retry"] = _renew_call(spec)
            human += (f"\nwarning: the reservation was not renewed: {claim['message']} — "
                      f"{claim['retry']}")
    emit(args.json, payload, human)
    return OK


def cmd_commit(args) -> int:
    locked = _index_lock_refusal(args.json)
    if locked is not None:
        return locked
    subject = (args.subject or "").strip()
    if not subject:
        return _refused(args.json, "--subject is required and may not be blank")
    spec, task = args.spec, args.task
    if any(value is not None and not value.strip() for value in (spec, task)):
        return _refused(args.json, "--spec and --task may not be blank")
    if (spec is None) != (task is None):
        return _refused(args.json, "--spec and --task go together")
    if args.renew and spec is None:
        return _refused(args.json, "--renew goes with --spec and --task")
    message = subject
    if args.body_file:
        try:
            with open(args.body_file, encoding="utf-8") as handle:
                body = handle.read().strip()
        except (OSError, UnicodeDecodeError) as exc:
            return _refused(args.json, f"--body-file is unreadable: {exc}")
        if body:
            message = f"{subject}\n\n{body}"
    if spec is not None:
        from quenching.specs.backends.base import stamp_refusal

        if locked := stamp_refusal("the task tick", "--spec` and `--task"):
            return emit_err(args.json, locked)
        try:
            spec, refused = _task_refusal(spec.strip(), task.strip(), subject, args.json)
        except Exception as exc:  # noqa: BLE001 — nothing is written yet: any failure refuses
            err = getattr(exc, "err", {})
            return _refused(args.json, f"the task could not be checked, so nothing was committed: "
                                       f"{err.get('message', exc)}", err.get("code"))
        if refused is not None:
            return refused
    top, names, bad = _named_paths(args.paths or [])
    if bad:
        return _refused(args.json, bad, "git-commit-path")
    before = _head()
    if before is None:
        return _refused(args.json, "HEAD could not be read, so nothing was committed")
    merged = _merge_heads()
    snapshot = _index_snapshot() if names else None
    done = after = interrupted = None
    attempted = False
    try:
        try:
            if names:
                refused = _stage(top, names, args.json)
                if refused is not None:
                    return refused
            if _git("diff", "--cached", "--no-relative", "--ignore-submodules=none",
                    "--quiet").returncode == 0:
                return _refused(args.json, "nothing is staged; name what to commit with --path, "
                                           "or stage it first")
            attempted = True
            done = subprocess.run(["git", "commit", "-F", "-"], input=message + "\n",
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace")
        except KeyboardInterrupt as exc:
            interrupted = exc
        finally:
            # Whether it committed is HEAD's to say, never the subprocess's return.
            after = _head() if attempted else before
            if after == before and snapshot:
                _restore_index(snapshot)
    except KeyboardInterrupt as exc:      # a second one, while asking
        interrupted = exc
        after = after or (_head() if attempted else before)
    if after == before:
        if interrupted is not None:
            raise interrupted
        detail = without_credentials(done.stderr or done.stdout).strip()
        if done.returncode == 0:
            detail = ("git reported a commit, but HEAD is where it was: something undid it; "
                      "look in `git reflog`")
        return emit_err(args.json, {"message": f"git commit failed: {detail}", "exit": FINDINGS})
    try:
        recorded = None if after is None else _placed_subject(before, after, merged)
    except KeyboardInterrupt as exc:
        interrupted = exc
        recorded = None if after is None else _placed_subject(before, after, merged)
    # A `git commit` that refused created nothing: whatever moved HEAD is not this call's commit.
    refused = done is not None and done.returncode > 0
    ours = not refused and recorded is not None and _asked(subject, recorded)
    # A hook may rewrite the subject; only a `git commit` that succeeded vouches for that commit.
    changed = not ours and recorded is not None and done is not None and done.returncode == 0
    if changed and spec is None:
        ours = True
    if not ours:
        return _unclear(args, spec, before, after, done, interrupted is not None,
                        recorded if changed else None)
    sha = after[1]
    payload = {"ok": True, "sha": sha, "subject": subject}
    try:
        if interrupted is not None:
            raise interrupted
        payload["subject"] = recorded
        payload["subjectMatches"] = recorded == subject
        if names:
            # Plumbing: no user configuration (signatures, `log.showRoot`) changes its output.
            against = [before[1]] if before[1] else ["--root"]
            payload["paths"] = _listed("diff-tree", "-r", "--no-commit-id", "--name-only",
                                       "--no-renames", "--ignore-submodules=none", "-z",
                                       *against, sha)
        human = f"committed {sha[:7]} — {recorded}"
        if spec is not None:
            return _after_commit(args, spec, payload, human)
        emit(args.json, payload, human)
        return OK
    except (Exception, KeyboardInterrupt) as exc:  # the commit exists: the answer must carry it
        return _broke_after_commit(args, spec, payload, exc)
