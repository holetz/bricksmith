"""Monitoring parameters kept as data: one append-only settings table both monitors read, changed with four eyes.

One row is one change of one parameter of one monitored entity: ``monitor`` (``stability`` or ``model``), ``entity``
(the dataset or the model), ``kind`` and ``key`` name the parameter, ``body`` holds its value as JSON (``null``
removes a rule or disables a metric's judgment) and ``effective_from`` is the first date the run uses it.

Kinds: ``rule`` (both monitors, keyed by the rule id), ``limits`` (model monitoring, keyed by the metric),
``persistence`` (both), ``owner`` and ``notify`` (stability, whose declaration carries them). Every body is validated
when it is written with the parser the run itself uses, so a row the run would refuse is never stored.

A change is classified against the value in effect: it **tightens** only when that is provable (narrower bands, an
alert that opens sooner or closes later, more notifications, a higher criticality); anything else **relaxes**,
including a first value with nothing in effect to compare with. A tightening change is stored ``applied``; a relaxing
one is stored ``proposed`` and takes effect only through an ``approved`` row written by somebody else, or is closed by
a ``rejected`` row. The run folds the ``applied`` and ``approved`` rows: the latest per ``(kind, key)`` in effect on
the run's date. Nothing is updated in place, so the table is also the audit trail.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.limits import BOTH, GREEN, HIGHER, LOWER, RED, YELLOW, Limits
from bricksmith.monitor.operations import failure_of
from bricksmith.monitor.persistence import OPEN, PersistencePolicy, alert_spans

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from bricksmith.monitor.model.config import ModelMonitorConfig
    from bricksmith.monitor.rules import LimitRule
    from bricksmith.monitor.stability.config import NotifyPolicy, StabilityConfig

SETTINGS_COLUMNS = (
    "change_id", "monitor", "entity", "kind", "key", "body", "effective_from", "state", "direction", "refers_to",
    "author", "reason", "created_at",
)  # fmt: skip
SETTINGS_SCHEMA = {c: "DATE" if c == "effective_from" else "STRING" for c in SETTINGS_COLUMNS}
STABILITY, MODEL = "stability", "model"
RULE, LIMITS, PERSISTENCE, OWNER, NOTIFY = "rule", "limits", "persistence", "owner", "notify"
#: The kinds each monitor's declaration carries, so the kinds its settings may change.
KINDS: dict[str, tuple[str, ...]] = {
    STABILITY: (RULE, PERSISTENCE, OWNER, NOTIFY),
    MODEL: (RULE, LIMITS, PERSISTENCE),
}
#: Kinds keyed by a name (the rule id, the metric); the others have one value per entity and an empty key.
KEYED = (RULE, LIMITS)
APPLIED, PROPOSED, APPROVED, REJECTED = "applied", "proposed", "approved", "rejected"
STATES = (APPLIED, PROPOSED, APPROVED, REJECTED)
#: The states whose rows the run uses.
IN_FORCE = (APPLIED, APPROVED)
TIGHTEN, RELAX = "tighten", "relax"
_OWNER_KEYS = ("owner", "domain", "criticality")
_PREVIEW_ROWS = 50


_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){2}$")


def table_of(value: object, owner: str) -> str:
    """Return the table of a ``settings: {table: catalog.schema.name}`` declaration, ``""`` when it is absent."""
    if value is None:
        return ""
    table = value.get("table") if isinstance(value, dict) else None
    if not isinstance(value, dict) or set(value) != {"table"} or not isinstance(table, str) or not _TABLE.match(table):
        msg = f"{owner}: settings must be exactly {{table: catalog.schema.table_name}}, got {value!r}"
        raise MonitorError(msg)
    return table


def utc_today() -> str:
    """Return today's date in UTC, the date a run takes its settings on."""
    return datetime.now(UTC).date().isoformat()


def _refuse(message: str) -> MonitorError:
    return MonitorError(f"monitoring settings: {message}")


def day_of(value: str, what: str) -> str:
    """Return the ISO date of ``value``; refuse anything else, naming it as ``what``."""
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        msg = f"{what} must be an ISO date (YYYY-MM-DD), got {value!r}"
        raise _refuse(msg) from None


# --- validation with the run's own parsers ---------------------------------------------------------------------------


def _owner(body: object) -> dict[str, str]:
    from bricksmith.monitor.stability.config import CRITICALITIES  # noqa: PLC0415 - the stability declaration

    if not isinstance(body, dict) or not body or set(body) - set(_OWNER_KEYS):
        msg = f"owner takes {', '.join(_OWNER_KEYS)}, got {body!r}"
        raise _refuse(msg)
    if any(not isinstance(v, str) for v in body.values()):
        msg = f"owner values must be text, got {body!r}"
        raise _refuse(msg)
    if "criticality" in body and body["criticality"] not in CRITICALITIES:
        msg = f"criticality must be one of {', '.join(CRITICALITIES)}, got {body['criticality']!r}"
        raise _refuse(msg)
    return {k: str(body[k]).strip() for k in _OWNER_KEYS if k in body}


def _rule(monitor: str, body: object) -> LimitRule:
    if monitor == STABILITY:
        from bricksmith.monitor.stability.config import rules_of  # noqa: PLC0415 - the stability declaration

        (rule,) = rules_of([body])
    else:
        from bricksmith.monitor.model.config import rules_of as model_rules_of  # noqa: PLC0415 - the model one

        (rule,) = model_rules_of([body])
    return rule


def _model_limits(key: str, body: object) -> Limits | None:
    from bricksmith.monitor.model.config import limits_of  # noqa: PLC0415 - the model declaration

    return limits_of({key: body})[key]


def _notify(body: object) -> NotifyPolicy:
    from bricksmith.monitor.stability.config import parse_notify  # noqa: PLC0415 - the stability declaration

    policy = parse_notify(body)
    if policy is None:
        msg = "notify needs true, false or a mapping"
        raise _refuse(msg)
    return policy


def validate(monitor: str, kind: str, key: str, body: object) -> object:
    """Validate one parameter value with the run's parser; return the value to store (``None`` removes a rule)."""
    if monitor not in KINDS:
        msg = f"monitor must be {' or '.join(KINDS)}, got {monitor!r}"
        raise _refuse(msg)
    if kind not in KINDS[monitor]:
        msg = f"{monitor} settings take {', '.join(KINDS[monitor])}; got {kind!r}"
        raise _refuse(msg)
    if kind in KEYED and not key.strip():
        msg = f"a {kind} setting needs a key (the {'rule id' if kind == RULE else 'metric'})"
        raise _refuse(msg)
    if kind not in KEYED and key:
        msg = f"a {kind} setting takes no key, got {key!r}"
        raise _refuse(msg)
    return _validated(monitor, kind, key, body)


def _validated(monitor: str, kind: str, key: str, body: object) -> object:
    if kind == RULE:
        if body is None:
            return None
        if not isinstance(body, dict) or body.get("id") != key:
            msg = f"a rule setting's body must be a rule mapping whose id is the key {key!r}"
            raise _refuse(msg)
        _rule(monitor, body)
    elif kind == LIMITS:
        _model_limits(key, body)
    elif kind == PERSISTENCE:
        PersistencePolicy.from_dict(body)
    elif kind == OWNER:
        return _owner(body)
    elif kind == NOTIFY:
        _notify(body)
    return body


# --- rows, fold and lookups ------------------------------------------------------------------------------------------


def _body_text(body: object) -> str:
    return json.dumps(body, sort_keys=True)


def body_of(row: Mapping[str, Any]) -> object:
    """Return the decoded ``body`` of a settings row."""
    try:
        return json.loads(str(row.get("body")))
    except ValueError:
        msg = f"change {row.get('change_id')!r} has a body that is not JSON"
        raise _refuse(msg) from None


def setting_row(  # noqa: PLR0913 - one keyword per column a person writes
    *,
    monitor: str,
    entity: str,
    kind: str,
    key: str = "",
    body: object,
    effective_from: str,
    state: str,
    direction: str,
    author: str,
    reason: str,
    created_at: str,
    refers_to: str = "",
) -> dict[str, Any]:
    """Return the validated row of one settings change; ``change_id`` hashes its content and its instant."""
    if not entity.strip():
        msg = "entity (the dataset or the model) is required"
        raise _refuse(msg)
    if not author.strip() or not reason.strip():
        msg = "author and reason are required"
        raise _refuse(msg)
    if state not in STATES or direction not in (TIGHTEN, RELAX):
        msg = f"state must be one of {', '.join(STATES)} and direction {TIGHTEN} or {RELAX}"
        raise _refuse(msg)
    stored = validate(monitor, kind, key, body)
    row: dict[str, Any] = {
        "monitor": monitor, "entity": entity.strip(), "kind": kind, "key": key, "body": _body_text(stored),
        "effective_from": day_of(effective_from, "effective_from"), "state": state, "direction": direction,
        "refers_to": refers_to, "author": author.strip(), "reason": reason.strip(), "created_at": created_at,
    }  # fmt: skip
    content = "|".join(str(row[c]) for c in SETTINGS_COLUMNS if c != "change_id")
    return {"change_id": hashlib.sha256(content.encode()).hexdigest()[:16], **row}


def _ordered(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(rows, key=lambda r: (str(r.get("created_at") or ""), str(r.get("change_id") or "")))


def _of(rows: Iterable[Mapping[str, Any]], monitor: str, entity: str) -> list[Mapping[str, Any]]:
    return [r for r in _ordered(rows) if r.get("monitor") == monitor and r.get("entity") == entity]


def effective(
    rows: Iterable[Mapping[str, Any]], monitor: str, entity: str, on: str
) -> dict[tuple[str, str], Mapping[str, Any]]:
    """Return the rows in effect on the date ``on``: per ``(kind, key)``, the latest applied or approved one."""
    day = day_of(on, "the date")
    found: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in _of(rows, monitor, entity):
        if row.get("state") in IN_FORCE and str(row.get("effective_from") or "")[:10] <= day:
            found[str(row.get("kind")), str(row.get("key") or "")] = row
    return found


def latest(
    rows: Iterable[Mapping[str, Any]], monitor: str, entity: str, kind: str, key: str
) -> Mapping[str, Any] | None:
    """Return the latest row of any state on one parameter (the version a change must have seen)."""
    found = [r for r in _of(rows, monitor, entity) if r.get("kind") == kind and str(r.get("key") or "") == key]
    return found[-1] if found else None


def pending(rows: Iterable[Mapping[str, Any]], monitor: str | None = None, entity: str | None = None) -> list[dict]:
    """Return the proposals no approved or rejected row refers to yet, oldest first."""
    every = _ordered(rows)
    decided = {r.get("refers_to") for r in every if r.get("state") in (APPROVED, REJECTED)}
    return [
        dict(r) for r in every
        if r.get("state") == PROPOSED and r.get("change_id") not in decided
        and (monitor is None or r.get("monitor") == monitor) and (entity is None or r.get("entity") == entity)
    ]  # fmt: skip


# --- relax or tighten ------------------------------------------------------------------------------------------------


def _limits_relax(old: Limits | None, new: Limits | None) -> bool:
    """Tell whether ``new`` judges more leniently than ``old`` (``None`` disables the judgment)."""
    if new is None:
        return old is not None
    if old is None:
        return False
    if (old.kind, old.direction, old.center, old.reference) != (new.kind, new.direction, new.center, new.reference):
        return True
    if old.direction in (HIGHER, BOTH):
        return new.green > old.green or new.red > old.red
    return old.direction == LOWER and (new.green < old.green or new.red < old.red)


def _never(count: float) -> float:
    return math.inf if count == 0 else count


def _persistence_relax(old: PersistencePolicy, new: PersistencePolicy) -> bool:
    return (
        _never(new.yellow) > _never(old.yellow)
        or _never(new.red) > _never(old.red)
        or (old.immediate_red and not new.immediate_red)
        or new.close_after < old.close_after
        or new.recurrence < old.recurrence
    )


def _notify_relax(old: NotifyPolicy, new: NotifyPolicy) -> bool:
    from bricksmith.monitor.stability.config import SEVERITIES  # noqa: PLC0415 - the stability declaration

    return (
        not set(old.on) <= set(new.on)
        or SEVERITIES.index(new.min_severity) > SEVERITIES.index(old.min_severity)
        or (new.digest and not old.digest)
        or (new.digest and new.top < old.top)
        or _never(new.remind_after) > _never(old.remind_after)
        or (_never(new.material_change) if new.material_change else math.inf)
        > (_never(old.material_change) if old.material_change else math.inf)
    )


def _owner_relax(old: Mapping[str, str], new: Mapping[str, str]) -> bool:
    from bricksmith.monitor.stability.config import CRITICALITY_WEIGHTS  # noqa: PLC0415 - the stability declaration

    weight = CRITICALITY_WEIGHTS
    if weight.get(new.get("criticality", "medium"), 0) < weight.get(old.get("criticality", "medium"), 0):
        return True
    return any(old.get(k) and not new.get(k) for k in ("owner", "domain"))


def _rule_relax(monitor: str, old: object, new: object) -> bool:
    if new is None:
        return True
    before, after = _rule(monitor, old), _rule(monitor, new)
    scope = ("dataset", "column", "segment", "metric", "valid_from", "valid_to")
    if any(getattr(before, k) != getattr(after, k) for k in scope) or before.has_limits != after.has_limits:
        return True
    if after.has_limits:
        return _limits_relax(before.limits, after.limits)
    return not (
        set(after.informational_segments) <= set(before.informational_segments)
        and set(after.controlled_segments) >= set(before.controlled_segments)
        and bool(after.informational_segments) == bool(before.informational_segments)
    )


def classify(monitor: str, kind: str, key: str, old: Mapping[str, Any] | None, body: object) -> str:
    """Return ``tighten`` when changing the row in effect ``old`` to ``body`` is provably stricter, else ``relax``."""
    if old is None:
        return RELAX  # nothing in effect to compare with: nothing proves the change stricter
    before = body_of(old)
    if before is None:  # a removed rule may hide a looser one; a disabled metric gains (or keeps) no judgment
        return TIGHTEN if kind == LIMITS else RELAX
    if kind == RULE:
        relaxes = _rule_relax(monitor, before, body)
    elif kind == LIMITS:
        relaxes = _limits_relax(_model_limits(key, before), _model_limits(key, body))
    elif kind == PERSISTENCE:
        relaxes = _persistence_relax(PersistencePolicy.from_dict(before), PersistencePolicy.from_dict(body))
    elif kind == OWNER:
        relaxes = _owner_relax(_owner(before), _owner(body))
    else:
        relaxes = _notify_relax(_notify(before), _notify(body))
    return RELAX if relaxes else TIGHTEN


def _flat(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, dict) and value:
        out: dict[str, object] = {}
        for k, v in sorted(value.items()):
            out |= _flat(v, f"{prefix}.{k}" if prefix else str(k))
        return out
    return {prefix or "value": value}


def diff(old: object, new: object) -> list[dict[str, Any]]:
    """Return the changed fields between two values, one ``{field, before, after}`` per dotted path."""
    before, after = _flat(old), _flat(new)
    return [
        {"field": k, "before": before.get(k), "after": after.get(k)}
        for k in sorted(set(before) | set(after))
        if before.get(k) != after.get(k)
    ]


# --- proposals and approvals -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """A requested change of one parameter of one entity, before it is classified and written."""

    monitor: str
    entity: str
    kind: str
    key: str
    body: object
    reason: str
    effective_from: str = ""


def propose(rows: Iterable[Mapping[str, Any]], change: Change, *, author: str, created_at: str) -> dict[str, Any]:
    """Return the row of ``change``: ``applied`` when it tightens the value in effect, else ``proposed``.

    The value in effect is the one on the change's ``effective_from`` (default: the date of ``created_at``), which may
    not be in the past.
    """
    today = day_of(created_at, "created_at")
    start = day_of(change.effective_from, "effective_from") if change.effective_from else today
    if start < today:
        msg = f"effective_from {start} is in the past; a change takes effect today or later"
        raise _refuse(msg)
    stored = validate(change.monitor, change.kind, change.key, change.body)
    old = effective(rows, change.monitor, change.entity, start).get((change.kind, change.key))
    direction = classify(change.monitor, change.kind, change.key, old, stored)
    return setting_row(
        monitor=change.monitor, entity=change.entity, kind=change.kind, key=change.key, body=stored,
        effective_from=start, state=APPLIED if direction == TIGHTEN else PROPOSED, direction=direction,
        author=author, reason=change.reason, created_at=created_at,
    )  # fmt: skip


class SupersededError(MonitorError):
    """A proposal another change of the same parameter came after; ``newer`` is that row."""

    def __init__(self, message: str, newer: Mapping[str, Any]) -> None:
        """Keep the message and the newer row."""
        super().__init__(message)
        self.newer = dict(newer)


class SelfApprovalError(MonitorError):
    """The author of a proposal tried to approve it."""


def decide(  # noqa: PLR0913 - one keyword per column the approver writes
    rows: Sequence[Mapping[str, Any]],
    change_id: str,
    *,
    approve: bool,
    author: str,
    reason: str,
    created_at: str,
) -> dict[str, Any]:
    """Return the ``approved`` or ``rejected`` row of a pending proposal, written by somebody other than its author."""
    proposal = next((r for r in pending(rows) if r.get("change_id") == change_id), None)
    if proposal is None:
        msg = f"no pending proposal {change_id!r}"
        raise _refuse(msg)
    if approve and author.strip().lower() == str(proposal.get("author") or "").strip().lower():
        msg = "monitoring settings: a proposal is approved by somebody other than its author"
        raise SelfApprovalError(msg)
    newest = latest(rows, proposal["monitor"], proposal["entity"], proposal["kind"], str(proposal.get("key") or ""))
    if approve and newest is not None and newest.get("change_id") != change_id:
        msg = f"monitoring settings: proposal {change_id} was superseded by change {newest.get('change_id')}"
        raise SupersededError(msg, newest)
    start = max(str(proposal["effective_from"])[:10], day_of(created_at, "created_at"))
    return setting_row(
        monitor=proposal["monitor"], entity=proposal["entity"], kind=proposal["kind"],
        key=str(proposal.get("key") or ""), body=body_of(proposal), effective_from=start,
        state=APPROVED if approve else REJECTED, direction=proposal["direction"], author=author, reason=reason,
        created_at=created_at, refers_to=change_id,
    )  # fmt: skip


# --- the run reads them ----------------------------------------------------------------------------------------------


def _merged_rules(declared: tuple[LimitRule, ...], found: Mapping[tuple[str, str], Mapping[str, Any]]) -> list[Any]:
    """Return the declared rules with the settings' rules replacing (or removing) the ones of the same id."""
    replaced = {key for kind, key in found if kind == RULE}
    bodies: list[Any] = [r.to_dict() for r in declared if r.id not in replaced]
    for (kind, _key), row in sorted(found.items()):
        if kind == RULE and body_of(row) is not None:
            bodies.append(body_of(row))
    return bodies


def apply_stability(
    config: StabilityConfig, rows: Iterable[Mapping[str, Any]], dataset: str, on: str
) -> StabilityConfig:
    """Return ``config`` with the settings of ``dataset`` in effect on ``on``: rules, persistence, owner, notify."""
    from bricksmith.monitor.stability.config import rules_of  # noqa: PLC0415 - the stability declaration

    found = effective(rows, STABILITY, dataset, on)
    if not found:
        return config
    if any(kind == RULE for kind, _ in found):
        config = replace(config, rules=rules_of(_merged_rules(config.rules, found)))
    if (PERSISTENCE, "") in found:
        config = replace(config, persistence=PersistencePolicy.from_dict(body_of(found[PERSISTENCE, ""])))
    if (OWNER, "") in found:
        config = replace(config, **_owner(body_of(found[OWNER, ""])))
    if (NOTIFY, "") in found:
        config = replace(config, notify=_notify(body_of(found[NOTIFY, ""])))
    return config


def apply_model(config: ModelMonitorConfig, rows: Iterable[Mapping[str, Any]], on: str) -> ModelMonitorConfig:
    """Return ``config`` with the settings of its model in effect on ``on``: rules, limits and persistence."""
    from bricksmith.monitor.model.config import CREDIT_FAMILIES, limits_of  # noqa: PLC0415 - the model declaration
    from bricksmith.monitor.model.config import rules_of as model_rules_of  # noqa: PLC0415

    found = effective(rows, MODEL, config.model, on)
    if not found:
        return config
    if any(kind == RULE for kind, _ in found):
        config = replace(config, rules=model_rules_of(_merged_rules(config.rules, found), config.out_of_time))
    limits = {key: body_of(row) for (kind, key), row in found.items() if kind == LIMITS}
    if limits:
        credit = bool(set(config.metrics) & set(CREDIT_FAMILIES))
        parsed = limits_of(limits, config.out_of_time, credit=credit)  # the defaults too: keep only the changed ones
        config = replace(config, limits={**config.limits, **{metric: parsed[metric] for metric in limits}})
    if (PERSISTENCE, "") in found:
        config = replace(config, persistence=PersistencePolicy.from_dict(body_of(found[PERSISTENCE, ""])))
    return config


def table_missing(error: BaseException | str) -> bool:
    """Tell whether a failure says the table does not exist yet (the rule of the app's reader and the run's)."""
    text = (error if isinstance(error, str) else str(error)).upper()
    return "TABLE_OR_VIEW_NOT_FOUND" in text or "CANNOT BE FOUND" in text


def load_settings(io: Any, table: str) -> list[dict[str, Any]]:  # noqa: ANN401 - the run's table I/O
    """Read the settings ``table`` through the run's table I/O: none while it is missing; other failures refuse."""
    try:
        data = io.read(table)
    except Exception as error:  # noqa: BLE001 - any other read failure is one refusal naming the table
        if table_missing(error):
            return []
        msg = f"table {table} cannot be read: {failure_of(error)}"
        raise _refuse(msg) from None
    rows = data.collect() if hasattr(data, "collect") else data
    return [dict(r.asDict()) if hasattr(r, "asDict") else dict(r) for r in rows]


# --- preview ---------------------------------------------------------------------------------------------------------

_COLUMNS = {
    STABILITY: {"period": "period", "status": "status", "values": ("value",)},
    MODEL: {"period": "monitoring_period", "status": "light", "values": ("compared_value", "value")},
}


def _number(row: Mapping[str, Any], names: tuple[str, ...]) -> float | None:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            try:
                return float(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return None
    return None


def _limits_for(monitor: str, kind: str, key: str, body: object) -> tuple[Limits | None, LimitRule | None]:
    if body is None:
        return None, None
    if kind == LIMITS:
        return _model_limits(key, body), None
    rule = _rule(monitor, body)
    return rule.limits, rule


def _matches(entity: str, row: Mapping[str, Any], rule: LimitRule | None, metric: str) -> bool:
    if rule is None:
        return bool(metric) and row.get("metric") == metric
    period_date = str(row.get("period_date") or "")[:10] or None
    return rule.matches(
        dataset=entity, column=str(row.get("column") or ""), segment=str(row.get("segment") or ""),
        metric=str(row.get("metric") or ""), period_date=period_date,
    )  # fmt: skip


def _open(series: Sequence[tuple[str, str]], policy: PersistencePolicy) -> bool:
    spans = alert_spans(series, policy)
    return bool(spans) and spans[-1].state == OPEN


def preview(  # noqa: PLR0913, C901 - one keyword per input of the replay
    monitor: str,
    entity: str,
    kind: str,
    key: str,
    *,
    old: object,
    new: object,
    series: Iterable[Mapping[str, Any]],
    persistence: PersistencePolicy | None = None,
) -> dict[str, Any]:
    """Replay the stored results of ``entity`` under the value in effect ``old`` and the change ``new``.

    Limits (a ``rule`` or a model ``limits`` change) recolor the stored judged values whose selectors match; a
    ``persistence`` change replays the stored colors with both policies. Each series (segment, column, metric) is
    replayed through :func:`alert_spans`; an alert open at its last period on one side only is ``opened`` or
    ``closed``. ``changed`` counts every result that changes color; ``changes`` lists the first of them. ``owner`` and
    ``notify`` change no color and no alert. Nothing is written.
    """
    columns, policy = _COLUMNS[monitor], persistence or PersistencePolicy()
    report: dict[str, Any] = {
        "supported": kind in (RULE, LIMITS, PERSISTENCE),
        "changes": [],
        "changed": 0,
        "opened": [],
        "closed": [],
    }
    if not report["supported"]:
        report["note"] = f"a {kind} change colors no result and opens or closes no alert"
        return report
    before_policy = after_policy = policy
    recolor = kind in (RULE, LIMITS)
    if kind == PERSISTENCE:
        before_policy = PersistencePolicy.from_dict(old) if old is not None else policy
        after_policy = PersistencePolicy.from_dict(new)
    old_limits, old_rule = _limits_for(monitor, kind, key, old) if recolor else (None, None)
    new_limits, new_rule = _limits_for(monitor, kind, key, new) if recolor else (None, None)
    if any(r is not None and r.informational for r in (old_rule, new_rule)):
        report |= {"supported": False, "note": "an informational rule is previewed by the next run"}
        return report
    grouped: dict[tuple[str, str, str], dict[str, list[tuple[str, str]]]] = {}
    for row in series:
        status = str(row.get(columns["status"]) or "")
        period = str(row.get(columns["period"]) or "")
        after = status
        if recolor:
            metric = key if kind == LIMITS else ""
            if not (_matches(entity, row, old_rule, metric) or _matches(entity, row, new_rule, metric)):
                continue
            value = _number(row, columns["values"])
            if value is None or status not in (GREEN, YELLOW, RED):
                continue
            status = old_limits.band(value) if old_limits else status  # nothing in effect: the stored color
            after = new_limits.band(value) if new_limits else ""  # disabled: no color, no alert
            report["changed"] += status != after
            if status != after and report["changed"] <= _PREVIEW_ROWS:
                report["changes"].append({
                    "period": period, "segment": row.get("segment") or "", "column": row.get("column") or "",
                    "metric": row.get("metric") or "", "value": value, "before": status, "after": after or "none",
                })  # fmt: skip
        name = (str(row.get("segment") or ""), str(row.get("column") or ""), str(row.get("metric") or ""))
        sides = grouped.setdefault(name, {"before": [], "after": []})
        sides["before"].append((period, status))
        sides["after"].append((period, after))
    for (segment, column, metric), sides in sorted(grouped.items()):
        was, will = _open(sides["before"], before_policy), _open(sides["after"], after_policy)
        if was != will:
            report["opened" if will else "closed"].append({"segment": segment, "column": column, "metric": metric})
    return report


__all__ = [
    "APPLIED",
    "APPROVED",
    "IN_FORCE",
    "KINDS",
    "LIMITS",
    "MODEL",
    "NOTIFY",
    "OWNER",
    "PERSISTENCE",
    "PROPOSED",
    "REJECTED",
    "RELAX",
    "RULE",
    "SETTINGS_COLUMNS",
    "SETTINGS_SCHEMA",
    "STABILITY",
    "TIGHTEN",
    "Change",
    "SelfApprovalError",
    "SupersededError",
    "apply_model",
    "apply_stability",
    "body_of",
    "classify",
    "day_of",
    "decide",
    "diff",
    "effective",
    "latest",
    "load_settings",
    "pending",
    "preview",
    "propose",
    "setting_row",
    "table_missing",
    "table_of",
    "utc_today",
    "validate",
]
