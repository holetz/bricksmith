"""`note`, `notes` and `note-read` — notes between agents and managers (`quenching.specs.notes`).

`note` writes one, `notes` reads and filters them, `note-read` marks them read for the current
person. Reading never marks: only `note-read` does, with the ids the caller showed. A note is
public where the store is, so its text and its refs pass the leak gate and take no e-mail."""
from __future__ import annotations

import json

from quenching.common.leak import guard_store_write
from quenching.specs import notes as model
from quenching.specs.activity import now_utc, parse_when, stamp
from quenching.specs.areas import resolve_person
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter, refuse_omitted
from quenching.specs.commands.plan import _emit_json, _ids, unknown
from quenching.specs.config import load_config
from quenching.specs.directory import resolve_actor
from quenching.specs.okrs import printable, writable
from quenching.specs.parse.fields import has_email
from quenching.specs.roles import is_agent_run


def _refusal(code: str, message: str, **extra) -> dict:
    return {"ok": False, "code": code, "exit": 2, "message": message, **extra}


def _store(root: str):
    backend, err = open_backend(root)
    if not err and backend is None:
        err = _refusal("sp-note-no-store", "this repository declares no specs store, so there "
                       "are no notes")
    return backend, err


def _reader(root: str, cfg: dict) -> tuple[str | None, bool]:
    """`(reader, single)`: the current person, or the store's one reader when the directory is
    empty. None: a directory that does not know who is asking."""
    if not cfg["people"]:
        return model.STORE_READER, True
    person = resolve_actor(root, cfg)["actor"]
    return (person["id"] if person else None), False


def _project_ids(backend, cfg: dict) -> set[str]:
    from quenching.specs.commands.projects import read_projects
    return {p["id"] for p in read_projects(backend, cfg)[0]}


def _target(backend, cfg: dict, raw: str) -> tuple[dict | None, dict | None]:
    """`<spec id>`, a milestone id or a project id; `spec:`, `milestone:` and `project:` say
    which when an id serves two."""
    kind, sep, ident = raw.strip().partition(":")
    if not sep:
        kind, ident = None, kind
    elif kind not in model.TARGETS:
        return None, _refusal("sp-note-bad-target", f"a target is {', '.join(model.TARGETS)}, "
                              f"not `{printable(kind)}`")
    number = ident.removeprefix("#")
    if kind in (None, "spec") and number.isascii() and number.isdigit():
        info, err = backend.read_spec(int(number))
        return (None, {**err, "exit": 2}) if err else ({"kind": "spec", "id": int(number)}, None)
    found = []
    if kind in (None, "milestone") and ident in {m["id"] for m in cfg["milestones"]}:
        found.append("milestone")
    if kind in (None, "project") and ident in _project_ids(backend, cfg):
        found.append("project")
    if len(found) == 1:
        return {"kind": found[0], "id": ident}, None
    if found:
        return None, _refusal("sp-note-ambiguous-target", f"`{printable(ident)}` is a milestone "
                              "and a project: write `milestone:` or `project:` before it")
    if kind == "milestone":
        return None, {**unknown("milestone", ident, cfg), "exit": 2}
    return None, _refusal("sp-note-bad-target", f"`{printable(ident)}` is no spec, milestone or "
                          "project of this store")


def _inherited(parent: dict, raw: str) -> dict | None:
    """The target of the note answered, when `raw` names it: a reply needs no lookup, so it
    still reaches a milestone or a project that is gone."""
    kind, sep, ident = raw.strip().partition(":")
    if not sep:
        kind, ident = None, kind
    held = parent["target"]
    if kind not in (None, held["kind"]) or ident.removeprefix("#") != str(held["id"]):
        return None
    return dict(held)


def _clean(root: str, value: str) -> str:
    """One free value of a note through the leak gate; refused with nothing written."""
    if not writable(value):
        raise BackendRefusal(_refusal("sp-note-invalid", "a lone surrogate is no text"))
    if has_email(value):
        raise BackendRefusal(_refusal("sp-email-in-text", "a note is public where the store is and "
                                      "takes no e-mail; nothing was written"))
    return guard_store_write(value, root, None, BackendRefusal)


def cmd_note(args, root: str, out: Emitter) -> int:
    text = _clean(root, args.text.strip())
    if not text or len(text) > model.MAX_TEXT:
        return out.emit_err(args.json, _refusal("sp-note-invalid", f"the text takes 1 to "
                            f"{model.MAX_TEXT} characters; the detail lives in the spec",
                            length=len(text)))
    if model.only_placeholder(text):
        return out.emit_err(args.json, _refusal("sp-note-invalid", "the text is only a "
                            "placeholder: write the fact, the effect and a suggestion"))
    refs = [_clean(root, r) for r in _ids(args.refs or [])]
    if any(len(r) > model.MAX_REF or r.split() != [r] for r in refs):
        return out.emit_err(args.json, _refusal("sp-note-invalid", f"each of `--refs` is one "
                            f"item id of at most {model.MAX_REF} characters"))
    if len(",".join(refs)) > model.MAX_LINE // 2:
        return out.emit_err(args.json, _refusal("sp-note-invalid", "too many `--refs` for one "
                            "note"))
    if code := refuse_omitted(args, out, text):
        return code
    reply = (args.reply or "").strip() or None
    if args.by and not reply:
        return out.emit_err(args.json, _refusal("sp-note-invalid", "`--by` says how a reply was "
                            "given: it goes with `--reply`"))
    cfg = load_config(root)
    backend, err = _store(root)
    if err:
        return out.emit_err(args.json, err)
    reply = (args.reply or "").strip() or None
    parent = next((n for n in model.parse_notes(backend.read_log("notes"))
                   if n["id"] == reply), None) if reply else None
    target = _inherited(parent, args.target) if parent else None
    if target is None:
        target, err = _target(backend, cfg, args.target)
        if err:
            return out.emit_err(args.json, err)
    if reply:
        if parent is None:
            return out.emit_err(args.json, _refusal("sp-note-unknown",
                                f"no note `{printable(reply)}` to reply to", ids=[reply]))
        if not model.is_target(parent, target["kind"], target["id"]):
            held = parent["target"]
            return out.emit_err(args.json, _refusal("sp-note-bad-target", "a reply goes to the "
                                f"target of its note: {held['kind']}:{held['id']}"))
    person = resolve_actor(root, cfg)["actor"] if cfg["people"] else None
    moment = now_utc()
    at = stamp(moment)
    prefix = moment.strftime("%Y%m%dT%H%M%S%fZ")

    def rows(writer: str) -> list[dict]:
        return [{"id": f"{prefix}-{writer}", "at": at,
                 "author": person["id"] if person else None, "agent": is_agent_run(),
                 "subject": args.subject, "target": target, "refs": refs, "text": text,
                 "replyTo": reply, **({"by": args.by} if args.by else {})}]

    note = backend.append_log("notes", at, rows)[0]
    out.emit(args.json, out.announced({"ok": True, "note": note}),
             f"noted on {target['kind']} {target['id']}: {model.line_of(note)}")
    return 0


def cmd_notes(args, root: str, out: Emitter) -> int:
    cfg = load_config(root)
    backend, err = _store(root)
    if err:
        return out.emit_err(args.json, err)
    since = None
    if args.since:
        try:
            since = parse_when(args.since, now_utc())
        except ValueError:
            return out.emit_err(args.json, _refusal("sp-note-bad-date", "`--since` takes `7d`, "
                                "`2w`, `YYYY-MM-DD` or an ISO timestamp"))
    reader, single = _reader(root, cfg)
    author = None
    if args.author:
        me = resolve_actor(root, cfg)["actor"] if args.author.strip() == "@me" else None
        author = resolve_person(args.author, cfg["people"], me)
        if author is None:
            return out.emit_err(args.json, _refusal("sp-unknown-person", "`--author @me` needs a "
                                "current actor: no person of the directory matches this identity"))
    logged, reads = backend.read_log("notes"), backend.read_log("reads")
    every = model.parse_notes(logged)
    marks = model.read_marks(reads, reader)
    unanswered = model.open_ids(every)
    wanted = [(kind, value.removeprefix("#")) for kind in model.TARGETS
              if (value := getattr(args, kind, None))]
    rows = [{**n, "unread": model.is_unread(n, marks, reader), "open": n["id"] in unanswered}
            for n in every
            if (not since or n["at"] >= since)
            and (not args.subject or n["subject"] == args.subject)
            and (not author or n.get("author") == author)
            and all(model.is_target(n, kind, value) for kind, value in wanted)]
    rows = [r for r in rows if (r["unread"] or not args.unread) and (r["open"] or not args.open)]
    obj = {"ok": True, "reader": {"id": reader, "single": single}, "count": len(rows),
           "skipped": model.skipped_lines(logged, reads), "notes": rows}
    if args.json:
        return _emit_json(out.announced(obj), "noteList", args)
    who = "the store's one reader (no `specs.people`)" if single else \
        reader or "unknown — nothing is marked read"
    lines = [f"notes ({len(rows)}) — reader: {who}"]
    if obj["skipped"]:
        lines.append(f"  ({obj['skipped']} stored line(s) could not be read and were skipped)")
    lines += [f"  {'*' if r['unread'] else ' '} {r['target']['kind']} {r['target']['id']}  "
              f"{model.line_of(r)}{'  [open]' if r['open'] else ''}" for r in rows]
    print("\n".join(lines))
    return 0


def cmd_note_read(args, root: str, out: Emitter) -> int:
    ids = _ids(args.ids)
    cfg = load_config(root)
    backend, err = _store(root)
    if err:
        return out.emit_err(args.json, err)
    reader, single = _reader(root, cfg)
    if reader is None:
        return out.emit_err(args.json, _refusal("sp-note-no-reader", "no person of "
                            "`specs.people` matches this identity, so there is no one to mark "
                            "the notes read for; set QUENCHING_ACTOR"))
    held = {n["id"] for n in model.parse_notes(backend.read_log("notes"))}
    missing = [i for i in ids if i not in held]
    if missing or not ids:
        return out.emit_err(args.json, _refusal("sp-note-unknown", "no note "
                            f"`{printable(', '.join(missing))}`; nothing was marked",
                            ids=missing))
    moment = now_utc()
    at = stamp(moment)
    prefix = moment.strftime("%Y%m%dT%H%M%S%fZ")

    seen = model.read_marks(backend.read_log("reads"), reader)
    new = [i for i in ids if i not in seen]

    def rows(writer: str) -> list[dict]:
        return [{"id": f"{prefix}-{writer}-{n:03d}", "at": at, "note": note, "reader": reader,
                 "agent": is_agent_run()} for n, note in enumerate(new)]

    marked = [m["note"] for m in backend.append_log("reads", at, rows)]
    obj = {"ok": True, "reader": {"id": reader, "single": single}, "marked": marked,
           "already": [i for i in ids if i not in marked]}
    if args.json:
        print(json.dumps(out.announced(obj), indent=2, ensure_ascii=False))
        return 0
    print(f"marked {len(marked)} note(s) read for {reader}"
          + (f"; {len(obj['already'])} already read" if obj["already"] else ""))
    return 0
