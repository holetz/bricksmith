"""`okrs`, `okr-set` and `okr-link` — the store's objectives, their key results and what each
spec gave them (`quenching.specs.okrs`).

`okrs` lists them or, given an id, shows one, each key result with its totals. `okr-set` creates
or edits one objective, and one of its key results per call (`--kr`), writing the store element
with its history. `okr-link` records, corrects or retires what one spec gave one key result."""
from __future__ import annotations

import json

from quenching.specs import activity, iterations
from quenching.specs.areas import resolve_person
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter, read_one
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs.directory import resolve_actor
from quenching.specs.elements import absorb, declared_problem, render, revise, valid_id
from quenching.specs.okrs import (ARTIFACT, BASES, MAX_PER_SPEC, STATUSES, TEXT_FIELDS, apply_result,
                                  contribution_problem, contributions, corrected, described,
                                  has_email, is_contribution, locked_change, objective_problems,
                                  printable, result_problems, results_of, STATES, summary,
                                  totals, version_of, with_elements, writable)
from quenching.specs.parse.fields import scalar_break, set_frontmatter_record
from quenching.specs.roles import is_agent_run
from quenching.specs.schema import is_abandoned

_SET_FLAGS = ("name", "start", "end", "owner", "state", "text", "kr")


def _refusal(code: str, message: str, **extra) -> dict:
    return {"ok": False, "code": code, "exit": 2, "message": message, **extra}


def _objectives(root: str, cfg: dict) -> tuple[list[dict], list[str], bool, dict | None]:
    """`(objectives, unreadable ids, short, err)`; a store that holds no elements has the list
    alone. `short`: the git store could not give something, which `storeRead` says."""
    backend, err = open_backend(root)
    if err:
        return [], [], False, err
    read = getattr(backend, "read_elements", None)     # never raises; only the git store has it
    held, unreadable = read("okr") if read else ([], [])
    short = bool(read) and bool(backend.read_refusal or backend.element_refusals.get("okr"))
    return with_elements(cfg["okrs"], held), unreadable, short, None


def _line(item: dict) -> str:
    period = item.get("period")
    period = period if isinstance(period, dict) else {}
    return (f"{item['id']}  [{item['state']}]  {period.get('start') or '—'} → "
            f"{period.get('end') or '—'}  owner: {item.get('owner') or '—'}  "
            f"{item.get('name') or ''}")


def _result_line(result: dict) -> str:
    measure = (f" · {result.get('direction')} {result.get('baseline', '—')} → "
               f"{result.get('target', '—')} {result.get('unit')} ({result.get('combine')})"
               if result.get("kind") == "measure" else
               f" · target {result['target']} specs" if result.get("target") else "")
    return (f"  {result.get('id')}  {result.get('name')}  [{result.get('kind')}]{measure}\n"
            f"      when: {result.get('when')}"
            + (f"\n      how: {result['how']}" if result.get("how") else "")
            + _totals_line(result))


def _abandoned(backend, ids) -> set:
    """The spec ids among `ids` that were given up: they leave every count."""
    read = getattr(backend, "read_specs", None)
    found = read([str(i) for i in ids]) if read and ids else {}
    return {i for i in ids if (info := found.get(str(i))) and is_abandoned(
        info.get("phase"), (info.get("frontmatter") or {}).get("outcome"))}


_LEFT = ("abandoned", "noEvidence", "outOfRange", "otherUnit")


def _detailed(result: dict, held: dict, gone: set) -> dict:
    """The key result with its `totals` and the `contributions` behind them, each with the
    `version` a correction expects and, when it is left out of the counts, why (`left`)."""
    total = totals(result, held, gone)
    left = {i: key for key in _LEFT for i in total.get(key, ())}
    rows = [{**held[i], "spec": i, "version": version_of(held[i]),
             **({"left": left[i]} if i in left else {})}
            for i in sorted(held, key=lambda i: (len(str(i)), str(i)))]
    return {**result, "totals": total, "contributions": rows}


def _with_totals(items: list[dict], held: dict | None,
                 backend=None) -> tuple[list[dict], list[int]]:
    """`(objectives, unreadable specs)`: each key result with what the specs' contributions add
    up to. `held` is `{spec id: okr.json text}`; None (nothing to read them from) adds nothing."""
    if held is None:
        return items, []
    read = {spec: contributions(text) for spec, text in held.items()}
    rows: dict = {}
    for spec, doc in read.items():
        for row in (doc or {}).get("contributions", []):
            rows.setdefault((str(row.get("okr")), str(row.get("kr"))), {})[spec] = row
    gone = _abandoned(backend, sorted({spec for found in rows.values() for spec in found}))
    out = [{**item, "keyResults": [_detailed(r, rows.get((item["id"], str(r.get("id"))), {}), gone)
                                   for r in results_of(item)]}
           if results_of(item) else item for item in items]
    return out, sorted(spec for spec, doc in read.items() if doc is None)


def _totals_line(result: dict) -> str:
    total = result.get("totals") or {}
    if not (total.get("specs") or total.get("planned") or total.get("abandoned")):
        return ""
    said = [f"{len(total['specs'])} spec(s)"]
    said += [f"{basis} {total[basis]}" for basis in BASES if total.get(basis) is not None]
    said += [f"{key} {len(total[key])}" for key in ("pending", "planned") if total.get(key)]
    return (f"\n      contributed: {' · '.join(said)}"
            + "".join(f"\n      not counted: {_left_line(row)}"
                      for row in result.get("contributions", ()) if row.get("left")))


_WHY_LEFT = {"abandoned": "the spec was abandoned", "noEvidence": "no evidence",
             "outOfRange": "out of range or no number", "otherUnit": "another unit"}


def _left_line(row: dict) -> str:
    number = f" {row['value']} {row.get('unit') or ''}".rstrip() if "value" in row else ""
    return printable(f"#{row['spec']}{number} — {_WHY_LEFT[row['left']]}")


def _emit(args, out: Emitter, obj: dict, kind: str, human: str) -> int:
    if getattr(args, "contract", None) in CONTRACTS and args.json:
        print(json.dumps(envelope(obj, kind, args.contract), indent=2, ensure_ascii=False))
        return 0
    out.emit(args.json, obj, human)
    return 0


def _unknown(ident: str, items: list[dict], unread: bool) -> dict:
    known = [o["id"] for o in items]
    ident = printable(ident)
    why = ("could not be read from the store (see `storeRead` or `cq specs doctor`), so it may "
           "exist and nothing was written") if unread else "is no objective of the store"
    return _refusal("sp-unknown-okr", f"`{ident}` {why} (known: {', '.join(known) or 'none'})",
                    given=ident, known=known)


def cmd_okrs(args, root: str, out: Emitter) -> int:
    """Every objective, or one with its key results."""
    items, unreadable, short, err = _objectives(root, load_config(root))
    if err:
        return out.emit_err(args.json, err)
    extra = {"unreadable": unreadable} if unreadable else {}
    backend = open_backend(root)[0] if items else None
    read = getattr(backend, "read_spec_artifacts", None)
    items = [{**o, "version": version_of(o)} for o in items]
    items, broken = _with_totals(items, read(ARTIFACT) if read else None, backend)
    if broken:
        extra["unreadableContributions"] = broken
    ident = getattr(args, "okr", None)
    if ident:
        item = next((o for o in items if o["id"] == ident), None)
        if item is None:
            return out.emit_err(args.json, _unknown(ident, items, short or ident in unreadable))
        return _emit(args, out, {"ok": True, "okr": item, **extra}, "okrDetail",
                     "\n".join([_line(item)] + [_result_line(r) for r in results_of(item)]))
    return _emit(args, out, {"ok": True, "count": len(items), "okrs": items, **extra}, "okrList",
                 "\n".join(_line(o) for o in items)
                 or ("no objective could be read" if short or unreadable
                     else "no objectives — `cq specs okr-set`"))


def _changed(what: str) -> dict:
    return _refusal("sp-okr-changed", f"{what} changed since it was read: someone wrote it "
                    "first, and nothing was written")


def _is_entry(entry, ident: str) -> bool:
    return isinstance(entry, dict) and str(entry.get("id", "")).strip() == ident


def cmd_okr_set(args, root: str, out: Emitter) -> int:
    """Create or edit one objective; no flag reads it. A blank `--start`, `--end`, `--owner` or
    `--text` clears that field. `--kr` adds or edits ONE key result, joined by its `id`: the
    fields given replace those, null clears one."""
    ident = args.okr.strip()
    cfg = load_config(root)
    given = {k: getattr(args, k, None) for k in _SET_FLAGS}
    given = {k: v.strip() for k, v in given.items() if v is not None}
    why = (getattr(args, "why", None) or "").strip() or None
    if why and not given:
        return out.emit_err(args.json, _refusal("sp-scope-conflict",
                            "--why explains a change: give the field that changes"))
    if not given:
        args.contract = None
        return cmd_okrs(args, root, out)
    bad = [k for k, v in {**given, "why": why or ""}.items() if not writable(v)]
    if bad:
        return out.emit_err(args.json, _refusal("sp-okr-invalid", f"`--{bad[0]}` holds a lone "
                                                "surrogate, which is no text"))
    if not valid_id(ident):
        return out.emit_err(args.json, _refusal("sp-bad-scalar", "an objective id is one word "
                            "of letters, digits, `.`, `_` and `-`: it names a file"))
    bad = [k for k in ("name", "owner") if k in given and scalar_break(given[k])]
    if bad or (why and (scalar_break(why) or has_email(why))):
        return out.emit_err(args.json, _refusal("sp-bad-scalar", "`--name`, `--owner` and "
                            "`--why` take one line, `--why` with no e-mail"))
    if given.get("state") not in (None, *STATES):
        return out.emit_err(args.json, _refusal("sp-okr-invalid",
                            f"`state` is one of {', '.join(STATES)}"))
    patch = None
    if "kr" in given:
        try:
            patch = json.loads(given["kr"])
        except (ValueError, RecursionError):
            patch = None
        # The id is trimmed here and nowhere else: the join and the check read this one.
        if isinstance(patch, dict) and isinstance(patch.get("id"), str):
            patch["id"] = patch["id"].strip()
        if not isinstance(patch, dict) or not patch.get("id"):
            return out.emit_err(args.json, _refusal("sp-okr-invalid", "`--kr` takes ONE key "
                                "result as a JSON object with its `id`, not blank"))
    if given.get("owner") and cfg["people"]:
        actor = resolve_actor(root, cfg)["actor"] if given["owner"] == "@me" else None
        person = resolve_person(given["owner"], cfg["people"], actor)
        if person not in {p["id"] for p in cfg["people"]}:
            return out.emit_err(args.json, _refusal("sp-unknown-person",
                                f"`{given['owner']}` is no person of `specs.people`",
                                given=given["owner"]))
        given["owner"] = person
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    at = activity.stamp(activity.now_utc())
    said: dict = {}
    expected = getattr(args, "expect", None)

    def write(current: dict | None, specs: dict, linked: dict | None = None):
        # Runs again over a newer view after a lost push: everything is read from it.
        # The repository file stands in only for a key the store does not declare: a value that
        # is no list is left as it is, never written over.
        listed = specs.get("okrs")
        listed = cfg["fileDeclared"].get("okrs") if listed is None else listed
        said.pop("declared", None)         # this runs again after a lost push
        problem = declared_problem("okrs", listed)
        if problem:
            said["declared"] = problem
        listed = listed if isinstance(listed, list) else []
        if expected is not None:
            found = with_elements(listed, [current] if current else [])
            seen = next((o for o in found if o["id"] == ident), None)
            if version_of(seen) != expected:
                raise BackendRefusal(_changed(f"objective `{ident}`"))
        # Every entry of the id leaves in this commit: the element wins, and what an entry holds
        # that it does not is recorded in its history and said in `discarded`.
        dropped = [e for e in listed if _is_entry(e, ident)]
        without = {**specs, "okrs": [e for e in listed if not _is_entry(e, ident)]}
        listed_as = [{**{k: v for k, v in e.items() if v not in (None, "", [])}, "id": ident}
                     for e in dropped]
        moved = current is None and bool(dropped)
        before = current or (dict(listed_as[0]) if moved else {"id": ident})
        changes = {k: given[k] or None for k in ("name", "owner", "state", "text")
                   if k in given}
        if "start" in given or "end" in given:
            period = before.get("period")
            # A stored period that is no object is replaced, and `replaced` names it.
            period = dict(period) if isinstance(period, dict) else {}
            for key in ("start", "end"):
                if key in given:
                    period[key] = given[key] or None
            changes["period"] = {k: v for k, v in period.items() if v} or None
        if current is None and not before.get("state"):
            changes.setdefault("state", "active")
        missing, wrong = objective_problems({**before, **changes})
        stored = before.get("keyResults")
        if patch is not None and not isinstance(stored, (list, type(None))):
            wrong.append("the stored `keyResults` is no list: fix it where it is declared")
        elif patch is not None:
            changes["keyResults"] = apply_result(stored, patch)
            result = next(r for r in changes["keyResults"]
                          if isinstance(r, dict) and r.get("id") == patch["id"])
            more_missing, more_wrong = result_problems(result)
            missing, wrong = missing + more_missing, wrong + more_wrong
            _refuse_locked(ident, stored, result, linked)
        if missing or wrong:
            raise BackendRefusal(_refusal(
                "sp-okr-invalid", f"objective `{ident}` was not written: "
                f"{described(missing, wrong)}", missing=missing))
        item, replaced = revise(before, changes, at=at, actor=backend.author(),
                                agent=is_agent_run(), why=why)
        said.pop("discarded", None)        # this runs again after a lost push
        if moved and item == listed_as[0]:
            said.update(created=False, replaced=replaced, item=item)
            return None, None              # nothing changes: the entries stay where they are
        at_write = {"at": at, "actor": backend.author(), "agent": is_agent_run()}
        item, discarded = absorb(item, listed_as[1:] if current is None else listed_as,
                                 **at_write)
        if discarded:
            said["discarded"] = discarded
            replaced = {**{k: v[0] for k, v in discarded.items()}, **replaced}
        if not writable(render(item)):     # a value kept from the list, not one given now
            raise BackendRefusal(_refusal("sp-okr-invalid", f"objective `{ident}` was not "
                                          "written: a stored value holds a lone surrogate"))
        said.update(created=current is None and not dropped, replaced=replaced, item=item)
        return item, without if dropped else None

    # A key result being edited is checked against the contributions of the view written on.
    reads = {"reads": ARTIFACT} if patch is not None \
        and hasattr(backend, "read_spec_artifacts") else {}
    backend.update_element("okr", ident, write, **reads)
    item = with_elements([], [said.pop("item")])[0]
    return _emit(args, out, {"ok": True, "okr": item, **said}, "okrDetail",
                 "\n".join([_line(item)]
                           + [f"  replaced {k}: {v}" for k, v in said["replaced"].items()]
                           + [f"  discarded from the list, {k}: {', '.join(map(str, v))}"
                              for k, v in said.get("discarded", {}).items()]
                           + ([f"  {said['declared']}"] if "declared" in said else [])))


def _refuse_locked(ident: str, stored, result: dict, linked: dict | None) -> None:
    """Raise when the edit changes the kind or the unit of a key result specs contribute to, or
    when a spec's contributions cannot be read to tell."""
    if linked is None:
        return
    docs = {spec: contributions(text) for spec, text in linked.items()}
    rows = {spec: [row for row in doc["contributions"]
                   if is_contribution(row, ident, result.get("id"))]
            for spec, doc in docs.items() if doc}
    held = sorted(spec for spec, found in rows.items() if found)
    units = [row["unit"] for found in rows.values() for row in found
             if row.get("unit") is not None]
    message = locked_change(stored, result, held, units)
    broken = sorted(spec for spec, doc in docs.items() if doc is None)
    if not message and broken and locked_change(stored, result, broken):
        message = (f"the `{ARTIFACT}` of spec(s) {', '.join(f'#{s}' for s in broken)} cannot be "
                   "read, so whether they contribute to this key result is unknown: repair it on the store branch")
        held = broken
    if message:
        raise BackendRefusal(_refusal("sp-okr-locked", f"objective `{ident}` was not written: "
                                      f"{message}", specs=held))


_GIVEN = ("status", "value", "unit", "basis", "evidence", "why")


def _given(args) -> tuple[dict, str | None]:
    """`(fields, problem)` of one `okr-link` call: the flags given, `value` read as a number."""
    given = {k: getattr(args, k, None) for k in _GIVEN}
    given = {k: str(v).strip() for k, v in given.items() if v is not None and str(v).strip()}
    # A blank `--value` is a value that was meant: dropped, the old number would stay.
    if getattr(args, "value", None) is not None:
        given.setdefault("value", "")
    bad = [k for k, v in given.items() if not writable(v)]
    if bad:
        return given, f"`--{bad[0]}` holds a lone surrogate, which is no text"
    bad = [k for k, v in given.items() if scalar_break(v) or has_email(v)]
    if bad:
        return given, f"`--{bad[0]}` takes one line with no e-mail"
    if "value" in given:
        try:
            given["value"] = json.loads(given["value"])
        except (ValueError, RecursionError):
            given["value"] = None
        if isinstance(given["value"], bool) or not isinstance(given["value"], (int, float)):
            return given, ("`--value` is a number, with `.` for decimals; to drop a recorded one, "
                           "`--status pending`")
    return given, None


def cmd_okr_link(args, root: str, out: Emitter) -> int:
    """Record, correct or retire (`--remove`) what ONE spec gave ONE key result. A spec in any
    phase takes it: a measurement may come long after the conclude. The artifact and the `okr`
    record are written in one commit sent at once."""
    okr, kr = args.okr.strip(), args.kr.strip()
    remove = bool(getattr(args, "remove", False))
    given, problem = _given(args)
    motive = (getattr(args, "motive", None) or "").strip() or None
    expected = getattr(args, "expect", None)
    if motive and (scalar_break(motive) or has_email(motive) or not writable(motive)
                   or len(motive) > TEXT_FIELDS["why"]):
        problem = problem or (f"`--motive` is one line of at most {TEXT_FIELDS['why']} "
                              "characters, with no e-mail")
    if problem:
        return out.emit_err(args.json, _refusal("sp-okr-invalid", problem))
    if remove and set(given) - {"why"}:
        return out.emit_err(args.json, _refusal("sp-scope-conflict",
                            "`--remove` retires the contribution: give only `--why` with it"))
    if remove and len(given.get("why", "")) > TEXT_FIELDS["why"]:
        return out.emit_err(args.json, _refusal("sp-okr-invalid",
                            f"`why` is one line of at most {TEXT_FIELDS['why']} characters"))
    cfg = load_config(root)
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    update = getattr(backend, "update_spec_artifact", None)
    if update is None:
        return out.emit_err(args.json, _refusal("sp-element-unsupported",
                            "only the git store holds contributions: nothing was saved"))
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    ident = int(info["id"])
    at = activity.stamp(activity.now_utc())
    said: dict = {}

    def refuse(code: str, message: str, **extra):
        raise BackendRefusal(_refusal(code, f"nothing was written: {message}", **extra))

    def change(document: str, artifact: str | None, held: list, specs: dict):
        # Runs again over a newer view after a lost push: everything is read from it.
        doc = contributions(artifact)
        if doc is None:
            refuse("sp-okr-invalid", f"the `{ARTIFACT}` of spec {ident} is not "
                   "`{contributions, history}`: it was written outside `okr-link`, so repair it "
                   "on the store branch")
        rows = doc["contributions"]
        row = next((r for r in rows if is_contribution(r, okr, kr)), None)
        if expected is not None and version_of(row) != expected:
            raise BackendRefusal(_changed(f"the contribution of spec {ident} to "
                                          f"`{printable(okr)}` / `{printable(kr)}`"))
        if remove:
            if row is None:
                refuse("sp-not-linked", f"spec {ident} holds no contribution to "
                       f"`{printable(okr)}` / `{printable(kr)}`")
            new = None
        else:
            listed = specs.get("okrs")
            listed = cfg["fileDeclared"].get("okrs") if listed is None else listed
            items = with_elements(listed, held)
            item = next((o for o in items if o["id"] == okr), None)
            if item is None:
                raise BackendRefusal(_unknown(okr, items, False))
            result = next((r for r in results_of(item) if r.get("id") == kr), None)
            if result is None:
                known = [r.get("id") for r in results_of(item)]
                refuse("sp-unknown-kr", f"`{printable(kr)}` is no key result of `{okr}` "
                       f"(known: {', '.join(map(str, known)) or 'none'})", known=known)
            new = corrected(row, okr, kr, given, result)
            wrong = contribution_problem(new, result)
            if wrong:
                refuse(*wrong)
            if row is None and len(rows) >= MAX_PER_SPEC:
                refuse("sp-okr-too-many", f"spec {ident} already contributes to "
                       f"{len(rows)} key results, and {MAX_PER_SPEC} is the most: more is a "
                       "forced fit")
        stamped = ("by", "agent", "at")
        said.update(contribution=new, removed=remove, contributions=rows)
        said.pop("record", None)
        if new is not None and row is not None \
                and {k: v for k, v in row.items() if k not in stamped} \
                == {k: v for k, v in new.items() if k not in stamped}:
            said["contribution"] = row
            return None
        stamp = {"by": backend.author(), "agent": is_agent_run(), "at": at}
        if new is not None:
            new = {**new, **stamp}
        kept = [new if r is row else r for r in rows] if row is not None else [*rows, new]
        kept = [r for r in kept if r is not None]
        history = [*doc["history"], {**stamp, "field": f"{okr}/{kr}", "from": row, "to": new,
                                     "why": motive or (given.get("why") if remove else None)}]
        record = {**{k: str(v) for k, v in summary(kept).items()}, "date": iterations.today()}
        said.update(contribution=new, contributions=kept, record=record)
        text = json.dumps({"contributions": kept, "history": history}, indent=2,
                          ensure_ascii=False) + "\n"
        return set_frontmatter_record(document, "okr", record), text

    update(ident, ARTIFACT, change)
    obj = {"ok": True, "id": ident, "okr": okr, "kr": kr, **said}
    row = said["contribution"]
    what = "retired" if remove else (f"{row['status']}"
                                     + (f" {row['value']} {row['unit']} ({row['basis']})"
                                        if row["status"] == "valued" else ""))
    out.emit(args.json, obj, f"{ident} → {okr}/{kr}: {what}")
    return 0
