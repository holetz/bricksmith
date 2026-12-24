"""The executor's two verbs — `task` and `discover`.

`task` flips a checkbox MECHANICALLY and records the anchor of the commit that implements it;
`--uncheck --reason` reopens a task and records why in `## Discoveries`;
`--add-files` only adds paths to the `files:` of an open task;
`--descope` closes a task as deliberately out of scope and records why in `## Outcome`;
`discover` appends one line to `## Discoveries`. Both are written during a build, and both exist
so nothing does string surgery on a spec from the caller's side."""
from __future__ import annotations

import os

from quenching.specs import activity
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter, read_one, refuse_omitted
from quenching.specs.config import load_config
from quenching.specs.notehint import hint_line, note_hint
from quenching.specs.okrhint import okr_hint, okr_line
from quenching.specs.parse.derive import derive_info
from quenching.specs.parse.edit import upsert_section
from quenching.specs.parse.edit import nested_heading
from quenching.specs.parse.epics import open_block, parse_items, unblock_command
from quenching.specs.parse.fields import SCALAR_LINE_BREAKS, has_email, scalar_break
from quenching.specs.parse.sections import versions_answer
from quenching.specs.parse.text import section_text, split_lines
from quenching.specs.parse.tasks import (BLOCKED_REASON_RE, INLINE_META_RE, CHECKBOX_RE, COMMIT_SHA_RE,
                                         FILES_ANNOTATION_RE, SUBJECT_RE, TASK_META_RE,
                                         verify_pipe_masked,
                                         PIPE_FORM)


def _email_refusal(args, out: Emitter, what: str) -> int:
    msg = (f"{what} carries no e-mail: it is stored in the spec and is public where the store "
           "is; name the person another way")
    out.emit(args.json, {"ok": False, "code": "sp-email-in-text", "message": msg},
             f"error: {msg}")
    return 2


def _find_task(tasks: list[dict], ident: str) -> dict | None:
    for t in tasks:
        if t["id"] == ident or str(t["index"]) == ident:
            return t
    return None


def _refuse(args, out: Emitter, code: str, message: str, text: str, status: int = 1,
            **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, **extra, "message": message}, text)
    return status


def _path_refusal(entry: str, root: str) -> str | None:
    """Why `entry` is not the literal path of one file of the repository, or None."""
    if (entry != entry.strip() or scalar_break(entry) or any(c in entry for c in ",()`\"'\\—:")
            or entry.count("[") != entry.count("]") or has_email(entry)):
        return "carries a character a `files:` entry cannot hold"
    if any(c in entry for c in "*?{") or entry.endswith("/"):
        return "is a glob or a directory, not a file path"
    if entry.startswith("~") or any(p in ("", ".", "..", ".git") for p in entry.split("/")):
        return "is not a relative path inside the repository"
    real = os.path.realpath(root)
    target = os.path.realpath(os.path.join(real, entry))
    if not target.startswith(real + os.sep):
        return "resolves outside the repository"
    return "is a directory, not a file path" if os.path.isdir(target) else None


def add_files_refusal(t: dict, entries: list[str], root: str) -> tuple[str, str] | None:
    """`(code, message)` when `entries` may not be added to the task `t`, or None."""
    if t["state"] == "x" or t["dropped"] or t["operational"]:
        return ("sp-task-not-open", f"task {t['id']} is checked, dropped or `(operational)` — "
                "`files:` grows only on an open task that writes files; append a task instead")
    if not entries:
        return ("sp-files-none", "name at least one path the task does not declare yet")
    declared = {FILES_ANNOTATION_RE.sub("", f) for f in t["files"]}
    for entry in entries:
        why = ("is already declared" if entry in declared
               else _path_refusal(entry, root))
        if why:
            return ("sp-files-path-refused", f"`{entry}` {why}; nothing was written")
    return None


def _with_files(lines: list[str], t: dict, entries: list[str]) -> list[str]:
    added = ", ".join(entries)
    lines = list(lines)
    n = t["filesLineno"]
    if n is None:
        at = t["metaInsertAt"]
        if not lines[at - 1].endswith("\n"):
            lines[at - 1] += "\n"
        lines.insert(at, f"{t['metaIndent']}files: {', '.join(t['files'] + entries)}\n")
        return lines
    line = lines[n].rstrip("\r\n")
    end, value = lines[n][len(line):], TASK_META_RE.match(line).group(3)
    line = line.rstrip()
    if value.startswith("[") and value.endswith("]"):
        line = f"{line[:-1]}, {added}]"
    else:
        line = f"{line}, {added}"
    lines[n] = line + end
    return lines


def _add_files(args, out: Emitter, backend, info: dict, t: dict, ident: str, root: str) -> int:
    entries = list(dict.fromkeys(args.file or []))
    if refusal := add_files_refusal(t, entries, root):
        code, message = refusal
        return _refuse(args, out, code, message, f"error: {message}", status=2, task=ident)
    lines = _with_files(split_lines(info["text"], keepends=True), t, entries)
    edited = derive_info(info, "".join(lines))
    after = _find_task(edited["tasks"], ident)
    if not after or after["files"] != t["files"] + entries:
        message = f"the `files:` of task {ident} cannot be extended mechanically"
        return _refuse(args, out, "sp-line-drift", message, f"error: {message}", task=ident)
    # When and by whom, as the store's events and element history write them; `author()` never
    # answers an e-mail, and the feed's `actor` is null without a people directory.
    who = getattr(backend, "author", lambda: None)()
    if who and (scalar_break(who) or "(" in who or ")" in who):
        who = None      # git's name is free text: one that breaks the line or mimics a stamp is left out
    entry = (f"files-added: task {ident} + {', '.join(entries)} — {args.reason.strip()} "
             f"({', '.join(filter(None, (activity.stamp(activity.now_utc()), who)))})")
    backend.write_spec(info, "".join(_record_discovery(info, lines, entry)))
    hint = note_hint(backend, load_config(root), root, info["id"], info["frontmatter"])
    out.emit(args.json,
             {"ok": True, "id": info["id"], "task": ident, "action": "files-added",
              "added": entries, "files": after["files"], **hint}, entry + hint_line(hint))
    return 0


def _flag_refusal(args, out: Emitter) -> int | None:
    """The first flag-combination refusal, already emitted, or None when the flags are legal."""
    # The subject names WHICH COMMIT IMPLEMENTS THIS TASK, so it is meaningful only on the
    # transition that says the task is done. On --uncheck any recorded anchor is dropped
    # rather than left behind pointing at work the checkbox no longer claims.
    if args.subject and not args.check:
        return _refuse(args, out, "sp-subject-without-check",
                       "--subject records the commit that implements a task, so it goes "
                       "with --check",
                       "error: --subject goes with --check")
    # `SUBJECT_RE` alone lets a trailing `\n` and every break other than `\r`/`\n` through.
    if args.subject is not None and (not SUBJECT_RE.match(args.subject.strip())
                                     or scalar_break(args.subject)):
        return _refuse(args, out, "sp-bad-subject",
                       "a commit subject must be one non-empty line",
                       "error: a commit subject must be one non-empty line", status=2,
                       subject=args.subject)
    # --commit is the sha form of the SAME anchor, meant to be called AFTER the commit that
    # implements the task already exists — the CLI never invents or looks up a sha, it only
    # records the one the caller already has. Same rule as --subject: meaningful only on the
    # transition that says the task is done, so it goes with --check too. It is additive,
    # not a replacement: a caller may still pass --subject alone, exactly as before.
    if args.commit and not args.check:
        return _refuse(args, out, "sp-commit-without-check",
                       "--commit records the sha of the commit that implements a task, so it "
                       "goes with --check",
                       "error: --commit goes with --check")
    if args.commit is not None and not COMMIT_SHA_RE.match(args.commit.strip()):
        return _refuse(args, out, "sp-bad-commit-sha",
                       "--commit takes a git sha (hex, 7-40 characters), not free text",
                       "error: --commit takes a git sha (hex, 7-40 characters), not free text",
                       commit=args.commit)
    # Ahead of every refusal that quotes part of the reason: the address is never repeated back.
    if has_email(args.reason or ""):
        return _email_refusal(args, out, "--reason")
    # A reason is spliced into `## Outcome` / `## Discoveries` / the task line: a `## ` line of its
    # own would open a second top-level section there.
    bad = nested_heading(args.reason or "")
    if bad:
        return _refuse(args, out, "sp-write-nested-heading",
                       f"--reason carries `{bad}` — it would open a second top-level section",
                       f"error: --reason carries `{bad}` — demote it to `###` or drop it")
    # The reason is one line on all three routes: a break would forge the lines after it.
    bad = scalar_break(args.reason or "")
    if bad:
        return _refuse(args, out, "sp-bad-scalar",
                       f"--reason is one line with no control character — got {bad}",
                       f"error: --reason is one line with no control character — got {bad}",
                       status=2, field="reason", char=bad)
    # ...and it carries no `— <key>:` marker either: on that line it would read as the task's own
    # `files:`/`verify:`/`after:`, forging the contract the approval froze.
    if (args.block or args.descope) and args.reason:
        mark = INLINE_META_RE.search(f" {args.reason}")
        if mark:
            found = mark.group(0).strip()
            return _refuse(args, out, "sp-reason-marker",
                           f"--reason carries the marker `{found}` — it would read as a task key",
                           f"error: --reason carries the marker `{found}` — rewrite it without "
                           f"a `— <key>:` (an em dash, a word, a colon)",
                           status=2, field="reason", marker=found)
    add = getattr(args, "add_files", None)
    if add and (args.check or args.uncheck or args.block or args.descope):
        return _refuse(args, out, "sp-flag-mismatch", "--add-files takes no other action",
                       "error: --add-files takes no other action")
    if getattr(args, "file", None) and not add:
        return _refuse(args, out, "sp-flag-mismatch", "--file goes with --add-files",
                       "error: --file goes with --add-files")
    if add and (args.reason or "").strip() in ("", "<why>"):
        return _refuse(args, out, "sp-no-reason", "--add-files requires --reason",
                       "error: --add-files requires --reason (written into ## Discoveries)")
    if args.block and not args.reason:
        return _refuse(args, out, "sp-no-reason", "--block requires --reason",
                       "error: --block requires --reason (a blocked task without a reason is "
                       "the hidden state this replaced)")
    if args.descope and not args.reason:
        return _refuse(args, out, "sp-no-reason", "--descope requires --reason",
                       "error: --descope requires --reason (the reason is written into "
                       "## Outcome)")
    replaced_by = getattr(args, "replaced_by", None)
    if replaced_by is not None and not args.descope:
        return _refuse(args, out, "sp-flag-mismatch", "--replaced-by goes with --descope",
                       "error: --replaced-by goes with --descope")
    if args.uncheck and not args.reason:
        return _refuse(args, out, "sp-no-reason", "--uncheck requires --reason",
                       "error: --uncheck requires --reason (the reason is written into "
                       "## Discoveries)")
    return None


def _upsert_anchors(lines: list[str], t: dict, args) -> tuple[str | None, str | None]:
    """Upsert the `subject:`/`commit:` metadata lines of one task, in place.

    Replace one that is already there, otherwise append it after the task's last metadata line
    (or right under the checkbox). The two anchors are independent: passing one never disturbs
    an existing line for the other, and both may be written in the same call while a spec
    transitions from the subject anchor to the sha one. New lines are inserted together in ONE
    slice so inserting one never shifts the position computed for the other."""
    subject = None
    commit = None
    new_entries: list[str] = []
    if args.subject:
        subject = args.subject.strip()
        entry = f"{t['metaIndent']}subject: {subject}\n"
        if t["subjectLineno"] is not None:
            lines[t["subjectLineno"]] = entry
        else:
            new_entries.append(entry)
    if args.commit:
        commit = args.commit.strip()
        entry = f"{t['metaIndent']}commit: {commit}\n"
        if t["commitLineno"] is not None:
            lines[t["commitLineno"]] = entry
        else:
            new_entries.append(entry)
    if new_entries:
        lines[t["metaInsertAt"]:t["metaInsertAt"]] = new_entries
    if not args.subject and not args.commit and args.uncheck:
        # Drop whichever anchor the line carries — `subject:`, `commit:` written by
        # `--commit`, or the legacy `commit:` on a spec written before either form applied
        # to it. Highest offset first, so deleting one cannot shift the index of the other.
        for off in sorted((o for o in (t["subjectLineno"], t["commitLineno"])
                           if o is not None), reverse=True):
            del lines[off]
    return subject, commit


def _record_discovery(info: dict, lines: list[str], entry: str) -> list[str]:
    # Anchor removal may shift every section below the task. Re-derive before the splice;
    # using the first read's line numbers here would insert the discovery into the wrong
    # section whenever the task carried metadata and `## Discoveries` followed it.
    edited_info = derive_info(info, "".join(lines))
    discoveries = edited_info["sections"].get("Discoveries")
    prior = discoveries["body"].rstrip() if discoveries and discoveries["filled"] else ""
    entry = f"- {entry}"
    discovery_body = f"## Discoveries\n{prior}\n{entry}\n" if prior else \
        f"## Discoveries\n\n{entry}\n"
    edited, _ = upsert_section(edited_info, "Discoveries", discovery_body)
    return edited.splitlines(keepends=True)


def _record_descope(info: dict, lines: list[str], ident: str, reason: str) -> list[str]:
    # A descoped task is closed in the checklist, but its reason belongs to the close-out
    # narrative too. Replace an empty guidance block; otherwise append without losing prior
    # outcome facts or a reason recorded for another descoped task.
    info["text"] = "".join(lines)
    outcome = info["sections"].get("Outcome")
    prior = section_text("Outcome", outcome["body"]) if outcome and outcome["filled"] else ""
    entry = f"- task {ident} descoped: {reason}"
    outcome_body = f"{prior}\n\n{entry}" if prior else entry
    edited, _ = upsert_section(info, "Outcome", f"## Outcome\n\n{outcome_body}\n")
    return edited.splitlines(keepends=True)


def _retick_line(m, args) -> str:
    body = BLOCKED_REASON_RE.sub("", m.group(3).rstrip()).rstrip()   # drop any stale blocked suffix
    if args.block:
        body = f"{body} — blocked: {args.reason.strip()}"
    elif args.descope:
        replaced_by = getattr(args, "replaced_by", None)
        marker = f" (dropped → {replaced_by.strip()})" if replaced_by else ""
        body = f"{body}{marker} — descoped: {args.reason.strip()}"
    return body


def cmd_task(args, root: str, out: Emitter) -> int:
    """Flip a checkbox MECHANICALLY — never by string surgery on the caller's side.

    `--block` writes the reason into the line itself. That visibility is the whole point:
    v1 kept an attempt counter in `.specs.json` that nobody read, and a task went quiet
    after five failures with no trace of why.

    `--descope` writes a checked box with a visible `descoped:` suffix and appends the reason
    to `## Outcome`. It is a closed task, not a blocked one: `promote --outcome done` can
    archive it without `--force`, while the Outcome remains the durable explanation.

    `--uncheck` requires `--reason`. It removes any stale `subject:`/`commit:` anchor and
    appends the reason to `## Discoveries` in the same backend write. A revert therefore leaves
    the task open without losing the explanation or pretending that the reverted commit still
    implements it.

    `--check` may carry `--subject`, `--commit`, both, or neither. `--commit <sha>` is
    called AFTER the commit implementing the task already exists — the CLI records the sha
    it is given, it never resolves or invents one — and is additive: `--subject` keeps
    working exactly as before for any caller that has not moved to the sha anchor. Whichever
    write actually lands the anchor (`backend.write_spec`, below) is where a failure — a
    `gh api` call included — is reported, never swallowed."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    add = getattr(args, "add_files", None)
    ident = args.check or args.uncheck or args.block or args.descope or add
    if ident and any(str(i["label"]) == str(ident) for i in parse_items(info)):
        # A spec item is DERIVED from its member — a box written here would be a second,
        # stale copy of a fact the member already holds. Ordinary tasks in the same
        # document stay tickable.
        return out.emit_err(args.json, {
            "code": "sp-link-derived-task", "exit": 2, "id": info["id"], "task": ident,
            "message": f"'{ident}' in '{info['id']}' is a spec item — its state is derived "
                       f"from the member spec and never ticked; act on the member spec "
                       f"(`cq specs status --spec {info['id']}`)"})
    if not ident:
        out.emit(args.json, {"ok": False, "code": "sp-no-action",
                             "message": "pass --check, --uncheck, --block, --descope or "
                                        "--add-files"},
                 "error: pass --check, --uncheck, --block, --descope or --add-files")
        return 1
    refused = _flag_refusal(args, out)
    if refused is not None:
        return refused
    t = _find_task(info["tasks"], ident)
    if not t:
        return _refuse(args, out, "sp-unknown-task", f"no task '{ident}' in {info['id']}",
                       f"error: no task '{ident}' in {info['id']}", task=ident)
    if add:
        return _add_files(args, out, backend, info, t, ident, root)

    # A `verify:` behind a pipe returns the last stage's exit, so a green tick would rest on a
    # command whose own exit nobody read (spec 750, commit 397b23e). The tick is refused until
    # the declaration runs without the pipe or under `pipefail`.
    masked = verify_pipe_masked(t.get("verify")) if args.check else None
    if masked:
        return _refuse(args, out, "sp-verify-pipe-masked",
                       f"task '{ident}' declares `verify: {t['verify']}` — {masked}",
                       f"error: task '{ident}' verify: is behind a pipe — {masked}; run it with "
                       f"no pipe or under `set -o pipefail` with {PIPE_FORM}", task=ident)

    replaced_by = (getattr(args, "replaced_by", None) or "").strip()
    if replaced_by:
        target = _find_task(info["tasks"], replaced_by)
        if not target or target is t:
            return _refuse(args, out, "sp-unknown-task",
                           f"--replaced-by names {'the task itself' if target else 'no task'} "
                           f"'{replaced_by}' in {info['id']}",
                           f"error: --replaced-by '{replaced_by}' is not another task of {info['id']}",
                           task=replaced_by)

    lines = split_lines(info["text"], keepends=True)
    m = CHECKBOX_RE.match(lines[t["lineno"]].rstrip("\n"))
    if not m:
        return _refuse(args, out, "sp-line-drift",
                       "the parsed line is not a checkbox — the file changed",
                       "error: the parsed line is not a checkbox — re-read the spec",
                       task=ident, lineno=t["lineno"])
    action = ("check" if args.check else "uncheck" if args.uncheck else
              "block" if args.block else "descope")
    mark = {"check": "x", "uncheck": " ", "block": "!", "descope": "x"}[action]
    body = _retick_line(m, args)
    lines[t["lineno"]] = f"{m.group(1)}- [{mark}] {body}\n"

    subject, commit = _upsert_anchors(lines, t, args)
    if args.uncheck:
        lines = _record_discovery(info, lines, f"task {ident} unchecked: {args.reason.strip()}")
    if args.descope:
        lines = _record_descope(info, lines, ident, args.reason.strip())
    # THE FAILURE-REPORTING CONTRACT: this call is the one that can fail out from under a
    # tick that already looks applied to `lines`. The backend either persists the document or
    # raises (`GitHubBackend` raises `BackendRefusal` the instant `gh api` fails). `main()` is
    # the one place that exception becomes an exit code and an `ok: false` JSON body; nothing
    # here catches it and nothing here prints a success message before this line returns.
    backend.write_spec(info, "".join(lines))

    verb = ("checked" if args.check else "unchecked" if args.uncheck else
            "blocked" if args.block else "descoped")
    anchor_lines = ((f"\n  subject: {subject}" if subject else "") +
                    (f"\n  commit: {commit}" if commit else ""))
    warnings = []
    if args.check:
        warnings = (_no_files_warning(t, ident)
                    or ([] if args.commit or args.subject else _no_commit_warning(t, ident)))
        warnings += _open_block_warning(info, ident)
    hint = note_hint(backend, load_config(root), root, info["id"], info["frontmatter"],
                     subject="risk") if args.block else {}
    okr = okr_hint(args, backend, root, info) if args.descope else {}
    out.emit(args.json,
             {"ok": True, "id": info["id"], "task": ident, "action": verb,
              "state": mark, "text": body, "subject": subject, "commit": commit,
              "reason": args.reason.strip() if args.block or args.descope or args.uncheck else None,
              "warnings": warnings, **hint, **okr},
             f"task {ident} {verb}: {body}" + anchor_lines +
             "".join(f"\nwarning: {w['message']} — {w['remedy']}" for w in warnings) + hint_line(hint)
             + okr_line(okr))
    return 0


def _no_files_warning(t: dict, ident: str) -> list[dict]:
    """A checked task that declares no `files:` and is not `(operational)` gives the verifier an
    empty union to compare the branch with, so every path its commit touched FAILs scope. The
    tick still lands — `## Tasks` is append-only after `approved` — and the warning names the
    one way out while the runner can still take it."""
    # `files: []` parses to no entries; a quoted `"[]"` or `` `[]` `` still parses as the single
    # entry `[]`, an explicit empty declaration that is still empty.
    if any(f.strip() != "[]" for f in t["files"]) or t["operational"]:
        return []
    return [{"code": "sp-task-no-files", "task": ident,
             "message": f"task {ident} declares no `files:` — the verifier FAILs the scope of "
                        f"every path its commit touched",
             "remedy": "append a task declaring the paths (or `files: (operational)` when it "
                       "wrote none) and descope this one with `--replaced-by <id>`"}]


def _open_block_warning(info: dict, ident: str) -> list[dict]:
    """A tick answers nothing: the open block still holds the spec, and only its answer closes it."""
    if (why := open_block(info)) is None:
        return []
    return [{"code": "sp-open-block", "task": ident,
             "message": f"the open block still holds spec {info['id']}: {why}",
             "remedy": f"once a person answers: `{unblock_command(info['id'])}`"}]


def _no_commit_warning(t: dict, ident: str) -> list[dict]:
    """A task that declares paths and is ticked with no anchor owes the verifier a sha it does
    not have. The approved `files:` cannot be rewritten, so the warning names the way out that
    keeps `## Tasks` append-only."""
    if (not any(f.strip() != "[]" for f in t["files"])
            or t["subjectLineno"] is not None or t["commitLineno"] is not None):
        return []
    return [{"code": "sp-task-no-commit", "task": ident,
             "message": f"task {ident} declares `files:` and was ticked with no commit — the "
                        f"verifier FAILs a sha it owes",
             "remedy": "tick it again with `--commit <sha>`; when it wrote no file, append a "
                       "`files: (operational)` task, tick it, and run `task --descope "
                       f"{ident} --reason <why> --replaced-by <new-id>`"}]


def cmd_discover(args, root: str, out: Emitter) -> int:
    """Append one line to `## Discoveries`, creating the section when absent.

    Captured INDISCRIMINATELY during execution — whether a discovery is worth acting on is
    triage's judgment, not the executor's, and the cost of asking mid-build is a human
    interrupted for something that may not matter."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    if has_email(args.text):
        return _email_refusal(args, out, "the finding")
    bad = nested_heading(args.text)
    if bad:
        msg = f"the finding carries `{bad}` — it would open a second top-level section"
        out.emit(args.json, {"ok": False, "code": "sp-write-nested-heading", "line": bad,
                             "message": msg}, f"error: {msg}")
        return 2
    if any(c in SCALAR_LINE_BREAKS for c in args.text.strip()):
        msg = "the finding carries a line break — one discovery is one line"
        out.emit(args.json, {"ok": False, "code": "sp-discover-multiline", "message": msg},
                 f"error: {msg}")
        return 2
    if args.text.strip() == "unblocked:":
        msg = ("`unblocked:` with no answer closes nothing — write what was decided: "
               f"`{unblock_command(info['id'])}`")
        out.emit(args.json, {"ok": False, "code": "sp-discover-unblock-empty", "message": msg},
                 f"error: {msg}")
        return 2
    if code := refuse_omitted(args, out, args.text.strip(), info["id"]):
        return code
    entry = f"- {args.text.strip()}"
    sec = info["sections"].get("Discoveries")
    if sec and sec["filled"]:
        block = f"## Discoveries\n{sec['body'].rstrip()}\n{entry}\n"
    else:
        block = f"## Discoveries\n\n{entry}\n"
    new_text, _ = upsert_section(info, "Discoveries", block)
    backend.write_spec(info, new_text)
    # Captured apart, the base's red, declined by the sweep or a PO's note followed: nothing to
    # tell the PO. Any other line may be grown scope, a `decision:` one too.
    silent = ("promoted:", "declined:", "BASE-RED:", "decision: followed")
    hint = {} if args.text.strip().startswith(silent) else \
        note_hint(backend, load_config(root), root, info["id"], info["frontmatter"])
    out.emit(args.json,
             {"ok": True, "id": info["id"], "entry": args.text.strip(),
              **versions_answer(args, info, new_text, "Discoveries", root), **hint},
             f"recorded in ## Discoveries: {args.text.strip()}" + hint_line(hint))
    return 0
