"""Objectives and key results — the `okr` element (`quenching.specs.elements`).

An objective is `{id, name, period?: {start?, end?}, owner?, state, text?, keyResults?,
history?}`. A key result says what it expects from a spec that contributes to it: a `measure` (a
number, in a fixed unit) or a `participation` (the link alone). `when` says when a spec counts and
`how` how to measure it: both are instructions read by the agent that concludes a spec.

`specs.okrs` is the list a store that holds no elements carries (what a migration to a tracker
leaves in the configuration); on the git store the two are read as one, the element winning by id.

What a spec gave a key result is a CONTRIBUTION, held in the spec's `okr.json` artifact as
`{contributions: [{okr, kr, status, value?, unit?, basis?, evidence?, why, by, agent, at}],
history: [...]}` and summed up, by count alone, in its `okr` record.

Every function here is pure: the verbs read and write."""
from __future__ import annotations

import hashlib
import json
import math

from quenching.specs.elements import shadowed, unite, valid_id
from quenching.specs.iterations import _day
from quenching.specs.parse.fields import has_email

STATES = ("active", "closed")
KINDS = ("measure", "participation")
DIRECTIONS = ("up", "down")
COMBINE = ("sum", "average", "latest")
RESULT_FIELDS = ("id", "name", "kind", "unit", "direction", "baseline", "target", "combine",
                 "when", "how")
# What only a measure has; a participation counts specs.
MEASURE_ONLY = ("unit", "direction", "baseline", "combine", "how")
NEEDED = {"measure": ("name", "when", "unit", "direction", "combine"),
          "participation": ("name", "when")}
MAX_UNIT = 40
ARTIFACT = "okr.json"                    # of one spec, under `specs/artifacts/<id>/`
STATUSES = ("planned", "linked", "pending", "valued")
BASES = ("measured", "estimated")
NUMBER_FIELDS = ("value", "unit", "basis", "evidence")   # what only a `valued` one has
TEXT_FIELDS = {"unit": MAX_UNIT, "evidence": 500, "why": 200}
MAX_PER_SPEC = 3
# Far past any count of minutes or money, and small enough that no sum of values overflows.
MAX_VALUE = 10**15
# A result that has a contribution keeps these: its stored numbers are read in them.
LOCKED = ("kind", "unit")


def _number(value) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:                # an integer no float holds
        return False


def _countable(value) -> bool:
    return _number(value) and abs(value) <= MAX_VALUE


def _backed(row: dict) -> bool:
    evidence = row.get("evidence")
    return isinstance(evidence, str) and bool(evidence.strip())


def _finite(text: str):
    number = float(text)
    return number if math.isfinite(number) else text


def writable(value: str) -> bool:
    """Whether a file can hold the text: JSON admits a lone surrogate, UTF-8 does not."""
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def printable(value) -> str:
    """`value` as text a message can carry."""
    return str(value).encode("utf-8", "backslashreplace").decode("utf-8")


def results_of(item: dict) -> list[dict]:
    """The key results of an objective that are objects; `issues` names the rest."""
    results = item.get("keyResults")
    return [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []


def _text_problem(key: str, value) -> str | None:
    """What is wrong with the value of one text field, or None; a field left out is fine."""
    if value is None:
        return None
    if not isinstance(value, str):
        return f"`{key}` is text"
    if not writable(value):
        return f"`{key}` holds a lone surrogate, which is no text"
    return f"`{key}` takes no e-mail" if has_email(value) else None


def apply_result(results, patch: dict) -> list[dict]:
    """`results` with `patch` applied to the key result of its id, or appended: a field given
    replaces that field, null or a blank string clears it, the rest stays."""
    results = list(results or [])
    index = next((i for i, r in enumerate(results)
                  if isinstance(r, dict) and r.get("id") == patch.get("id")), None)
    merged = dict(results[index]) if index is not None else {}
    for key, value in patch.items():
        if isinstance(value, str):
            value = value.strip() or None
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    if index is None:
        results.append(merged)
    else:
        results[index] = merged
    return results


def result_problems(result) -> tuple[list[str], list[str]]:
    """`(missing, wrong)` of one key result: the fields it lacks and what is wrong in the rest."""
    if not isinstance(result, dict):
        return [], ["a key result is a JSON object"]
    missing: list[str] = []
    wrong = [f"`{printable(k)}` is no field of a key result ({', '.join(RESULT_FIELDS)})"
             for k in sorted(set(result) - set(RESULT_FIELDS))]
    if not isinstance(result.get("id"), str) or not valid_id(result["id"]):
        wrong.append("`id` is one word of letters, digits, `.`, `_` and `-`")
    kind = result.get("kind")
    if kind not in KINDS:
        missing.append("kind") if kind is None else \
            wrong.append(f"`kind` is one of {', '.join(KINDS)}")
    needed = NEEDED.get(kind) if isinstance(kind, str) else None
    missing += [k for k in needed or ("name", "when") if result.get(k) in (None, "")]
    wrong += filter(None, (_text_problem(k, result.get(k))
                           for k in ("name", "unit", "when", "how")))
    unit = result.get("unit")
    if isinstance(unit, str) and ("\n" in unit or len(unit) > MAX_UNIT):
        wrong.append(f"`unit` is one line of at most {MAX_UNIT} characters")
    if kind == "participation":
        wrong += [f"`{k}` does not apply to a participation" for k in MEASURE_ONLY
                  if result.get(k) is not None]
        target = result.get("target")
        if target is not None and not (_number(target) and isinstance(target, int)
                                       and target > 0):
            wrong.append("the `target` of a participation is a number of specs above zero")
        return missing, wrong
    for key, allowed in (("direction", DIRECTIONS), ("combine", COMBINE)):
        if result.get(key) not in (None, "", *allowed):
            wrong.append(f"`{key}` is one of {', '.join(allowed)}")
    wrong += [f"`{k}` is a number" for k in ("baseline", "target")
              if result.get(k) is not None and not _number(result[k])]
    return missing, wrong


def objective_problems(item: dict) -> tuple[list[str], list[str]]:
    """`(missing, wrong)` of the objective's own fields, its key results aside."""
    missing = [] if item.get("name") else ["name"]
    wrong: list[str] = []
    if item.get("state", "active") not in STATES:
        wrong.append(f"`state` is one of {', '.join(STATES)}")
    wrong += filter(None, (_text_problem(k, item.get(k)) for k in ("name", "owner", "text")))
    period = item.get("period")
    if period is None:
        return missing, wrong
    if not isinstance(period, dict):
        return missing, [*wrong, "`period` is `{start, end}`"]
    days = {k: _day(period.get(k)) for k in ("start", "end")}
    wrong += [f"`period.{k}` is no YYYY-MM-DD day" for k, day in days.items()
              if period.get(k) is not None and not day]
    if days["start"] and days["end"] and days["start"] > days["end"]:
        wrong.append("the period ends before it starts")
    return missing, wrong


def described(missing: list[str], wrong: list[str]) -> str:
    """The one sentence of a refusal or a finding: what is missing, then what is wrong."""
    said = [f"missing {', '.join(f'`{m}`' for m in missing)}"] if missing else []
    return "; ".join(said + wrong)


def _listed(entry) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("id"), str) and bool(entry["id"])


def with_elements(declared, held: list[dict]) -> list[dict]:
    """The objectives of the configured list and the store's elements as one list, each with its
    `state`; an entry that is no object with an id is left to `issues`."""
    entries, seen = [], set()
    for entry in declared if isinstance(declared, list) else []:
        if _listed(entry) and entry["id"].strip() not in seen:   # the first of an id is read
            seen.add(entry["id"].strip())
            entries.append(entry)
    return [{**o, "state": o.get("state") or "active"} for o in unite(entries, held)]


def issues(declared, held: list[dict], unreadable: list[str]) -> list[dict]:
    """What `doctor` says of the objectives: `{code, message, id}` rows."""
    out = [{"code": "sp-element-unreadable", "id": ident,
            "message": f"the element of objective `{ident}` on the store branch is no JSON "
                       "object and is not read"} for ident in unreadable]
    if declared is not None and not (isinstance(declared, list)
                                     and all(map(_listed, declared))):
        out.append({"code": "sp-okr-malformed", "id": None,
                    "message": "`specs.okrs` must be a list of objects with a text `id`"})
    ids = [e["id"].strip() for e in declared if _listed(e)] if isinstance(declared, list) else []
    out += [{"code": "sp-okr-duplicate-id", "id": ident,
             "message": f"`specs.okrs` declares `{ident}` more than once; the first one is read"}
            for ident in sorted({i for i in ids if ids.count(i) > 1})]
    out += [{"code": "sp-okr-both", "id": ident,
             "message": f"objective `{ident}` is an element of the store and also an entry of "
                        "`specs.okrs`; the element is read"}
            for ident in shadowed(declared, held)]
    for item in with_elements(declared, held):
        ident = item["id"]
        missing, wrong = objective_problems(item)
        if missing or wrong:
            out.append({"code": "sp-okr-invalid", "id": ident,
                        "message": f"objective `{ident}`: {described(missing, wrong)}"})
        results = item.get("keyResults")
        if results is not None and not isinstance(results, list):
            out.append({"code": "sp-okr-invalid", "id": ident,
                        "message": f"objective `{ident}`: `keyResults` is a list"})
            results = []
        for result in results or []:
            name = f"{ident}.{result.get('id') if isinstance(result, dict) else '?'}"
            missing, wrong = result_problems(result)
            if missing or wrong:
                out.append({"code": "sp-okr-invalid", "id": ident,
                            "message": f"key result `{name}`: {described(missing, wrong)}"})
            if isinstance(result, dict) and result.get("kind") == "measure" \
                    and not result.get("how"):
                out.append({"code": "sp-okr-measure-without-how", "id": ident,
                            "message": f"key result `{name}` is a measure with no `how`: the "
                                       "agent that concludes a spec has to guess how to "
                                       "measure it"})
    return out


# -- contributions --------------------------------------------------------------- #
def contributions(text: str | None) -> dict | None:
    """The `okr.json` of one spec as `{contributions, history}`, empty with no artifact, or None
    when it is not that shape: it is then never written over."""
    if text is None:
        return {"contributions": [], "history": []}
    try:
        # `Infinity`, `NaN` and `1e999` are read as their text: nothing read here is ever
        # written or answered as a number JSON does not have.
        held = json.loads(text, parse_constant=str, parse_float=_finite)
    except (ValueError, RecursionError):
        return None
    if not isinstance(held, dict):
        return None
    out = {k: held.get(k, []) for k in ("contributions", "history")}
    sound = all(isinstance(v, list) and all(isinstance(row, dict) for row in v)
                for v in out.values())
    return out if sound else None


def is_contribution(row: dict, okr: str, kr: str) -> bool:
    return row.get("okr") == okr and row.get("kr") == kr


def corrected(row: dict | None, okr: str, kr: str, given: dict, result: dict) -> dict:
    """The contribution `row` (None: a new one) with the fields `given`. A value makes it
    `valued`; with no value and no status, a new or `planned` one is concluded as `pending` on a
    measure and `linked` on a participation, and any other keeps its status; any status but
    `valued` drops the number and what backed it."""
    out = dict(row) if row else {"okr": okr, "kr": kr}
    kept = out.get("status")
    status = given.get("status") or ("valued" if "value" in given else None) \
        or (kept if kept != "planned" else None) \
        or ("pending" if result.get("kind") == "measure" else "linked")
    if status != "valued":
        for key in NUMBER_FIELDS:
            out.pop(key, None)
    out.update({k: v for k, v in given.items() if v not in (None, "")})
    out["status"] = status
    return out


def contribution_problem(row: dict, result: dict) -> tuple[str, str] | None:
    """`(code, message)` of what refuses one contribution to `result`, or None."""
    status, measure = row.get("status"), result.get("kind") == "measure"
    if status not in STATUSES:
        return "sp-okr-invalid", f"`status` is one of {', '.join(STATUSES)}"
    for key, size in TEXT_FIELDS.items():
        value = row.get(key)
        if value is None:
            continue
        problem = _text_problem(key, value)
        if problem:
            return "sp-okr-invalid", problem
        if len(value.splitlines()) > 1 or len(value) > size:
            return "sp-okr-invalid", f"`{key}` is one line of at most {size} characters"
    if not row.get("why"):
        return "sp-okr-invalid", "a contribution says `why` in one line"
    if status == "linked" and measure:
        return "sp-okr-invalid", ("a measure takes `planned`, `pending` or `valued`: with no "
                                  "number yet it is `pending`")
    if status in ("pending", "valued") and not measure:
        return "sp-okr-invalid", ("a participation takes `planned` or `linked`: it has no "
                                  "number")
    if status != "valued":
        extra = [k for k in NUMBER_FIELDS if row.get(k) is not None]
        return ("sp-okr-invalid", f"`{status}` carries no {', '.join(f'`{k}`' for k in extra)}: "
                "a number comes with `valued`") if extra else None
    if not _countable(row.get("value")):
        return "sp-okr-invalid", ("`value` is a number of at most 10^15 in size "
                                  f"(±{MAX_VALUE})")
    if not row.get("evidence"):
        return "sp-okr-no-evidence", ("a value takes its `evidence`: the command, the report or "
                                      "the calculation behind it")
    if row.get("unit") != result.get("unit"):
        return "sp-okr-unit", (f"the unit of this key result is `{result.get('unit')}`, not "
                               f"`{row.get('unit') or 'none'}`; nothing is converted")
    if row.get("basis") not in BASES:
        return "sp-okr-invalid", f"`basis` is one of {', '.join(BASES)}"
    return None


def summary(rows: list[dict]) -> dict:
    """The counts of the `okr` record: no value, as units do not add up."""
    by = [(r.get("status"), r.get("basis")
           if _backed(r) and _countable(r.get("value")) else None) for r in rows]
    return {"linked": len(rows),
            "measured": sum(s == "valued" and b == "measured" for s, b in by),
            "estimated": sum(s == "valued" and b == "estimated" for s, b in by),
            "pending": sum(s in ("planned", "pending") for s, _ in by)}


def _combined(rows: list[dict], how) -> float | int | None:
    if not rows:
        return None
    if how == "latest":
        return max(rows, key=lambda r: str(r.get("at") or ""))["value"]
    total = sum(r["value"] for r in rows)
    value = total / len(rows) if how == "average" else total
    return round(value, 6) if isinstance(value, float) else value


def version_of(value: dict | None) -> str:
    """What `--expect` compares: a short hash of an objective (its history aside) or of one
    contribution; "" for none."""
    if value is None:
        return ""
    held = {k: v for k, v in value.items() if k != "history"}
    text = json.dumps(held, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _progress(result: dict, value) -> float | None:
    """How much of the way from the baseline to the target `value` covers, 0 to 1, or None when
    there is nothing to draw it against. With `sum` a value is an amount of change, measured
    against the distance between the two (a missing baseline is zero); with `latest` and
    `average` it is a level, placed between them."""
    base, target = result.get("baseline"), result.get("target")
    if value is None or not _countable(target) or not (base is None or _countable(base)):
        return None
    if result.get("combine") == "sum":
        span, done = abs(target - (base or 0)), value
    elif base is None:
        return None
    else:
        span, done = target - base, value - base
    return round(min(max(done / span, 0), 1), 4) if span else None


def totals(result: dict, held: dict, gone: frozenset | set = frozenset()) -> dict:
    """What the contributions of `held` (`{spec id: row}`) add up to for one key result, measured
    and estimated always apart. A `planned` one is listed and counts nowhere. A value with no
    evidence (`noEvidence`), past the limit or no number (`outOfRange`), or in another unit
    (`otherUnit`) is listed and left out, as is every contribution of an abandoned spec (`gone`,
    listed in `abandoned`). `count` is how many `specs` there are and `progress` how far each
    total is from the baseline to the target."""
    every = sorted(held, key=lambda i: (len(str(i)), str(i)))
    ids = [i for i in every if i not in gone]
    valued = [i for i in ids if held[i].get("status") == "valued"]
    bare = [i for i in valued if not _backed(held[i])]
    wild = [i for i in valued if not _countable(held[i].get("value"))]
    sound = [i for i in valued if i not in bare and i not in wild]
    other = [i for i in sound if held[i].get("unit") != result.get("unit")]
    out = {"specs": [i for i in ids if held[i].get("status") != "planned"],
           "planned": [i for i in ids if held[i].get("status") == "planned"],
           "pending": [i for i in ids if held[i].get("status") == "pending"]}
    out["count"] = len(out["specs"])
    if len(ids) < len(every):
        out["abandoned"] = [i for i in every if i in gone]
    if result.get("kind") == "measure":
        for basis in BASES:
            rows = [held[i] for i in sound if i not in other and held[i].get("basis") == basis]
            out[basis] = _combined(rows, result.get("combine"))
        out["progress"] = {basis: _progress(result, out[basis]) for basis in BASES}
        out.update({key: left for key, left in (("noEvidence", bare), ("outOfRange", wild),
                                                ("otherUnit", other)) if left})
    return out


def locked_change(stored, patched: dict, specs: list, units=()) -> str | None:
    """Why the edit of one key result is refused while the `specs` given contribute to it: the
    kind or the unit would change under numbers already recorded. `units` are those the
    contributions carry: going back to the one they all use is no such change."""
    before = next((r for r in stored or [] if isinstance(r, dict)
                   and r.get("id") == patched.get("id")), None)
    moved = [k for k in LOCKED if before and before.get(k) != patched.get(k)]
    if units and all(unit == patched.get("unit") for unit in units):
        moved = [k for k in moved if k != "unit"]
    if not moved or not specs:
        return None
    named = ", ".join(f"#{i}" for i in specs)
    return (f"key result `{printable(patched.get('id'))}` keeps its "
            f"{' and '.join(f'`{k}`' for k in moved)}: spec(s) {named} contribute to it, and "
            "what they recorded is read in it. Create another key result, or retire those "
            "contributions first (`cq specs okr-link <spec> <objective> <result> --remove`)")
