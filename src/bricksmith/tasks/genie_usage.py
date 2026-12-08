"""The Genie usage table base: one declared table per usage kind.

The kinds are ``messages``, ``feedback``, ``benchmarks``, ``cost`` (warehouse lines), ``agent_cost`` (SQL cost per
agent) and ``model_cost`` (Genie model DBUs by surface and identity type).

Standard library only. ``class Messages(GenieUsageTable): usage = "messages"`` declares a merge table whose schema,
keys and primary key come from the kind; the ``usage_*`` attributes travel as ``options["genie_usage"]``. The rows
are collected by :mod:`bricksmith.dab.genie_usage`, imported only when the task builds.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar, cast

from bricksmith.errors import ValidationError
from bricksmith.tasks.tables import MergeTable

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.runner.context import TaskContext
    from bricksmith.tasks.declaration import TaskDeclaration

#: The column types of each usage kind, in table order.
SCHEMAS: dict[str, dict[str, str]] = {
    "messages": {
        "space_id": "string",
        "space_title": "string",
        "conversation_id": "string",
        "message_id": "string",
        "created_at": "timestamp",
        "created_date": "date",
        "status": "string",
        "failed": "boolean",
        "rating": "string",
        "has_sql": "boolean",
        "question": "string",
        "answer": "string",
        "sql": "string",
        "loaded_at": "timestamp",
    },
    "feedback": {
        "space_id": "string",
        "conversation_id": "string",
        "message_id": "string",
        "source": "string",
        "rating": "string",
        "triage_class": "string",
        "decision": "string",
        "spec": "string",
        "reviewer": "string",
        "recorded_at": "timestamp",
        "note": "string",
        "question": "string",
        "corrected_sql": "string",
        "instruction": "string",
        "loaded_at": "timestamp",
    },
    "benchmarks": {
        "space": "string",
        "space_id": "string",
        "run_id": "string",
        "run_at": "timestamp",
        "status": "string",
        "question": "string",
        "verdict": "string",
        "assessment": "string",
        "reasons": "string",
        "sql": "string",
        "manual": "boolean",
        "mode": "string",
        "revision": "string",
        "target": "string",
        "regression": "boolean",
        "loaded_at": "timestamp",
    },
    "cost": {
        "usage_date": "date",
        "warehouse_id": "string",
        "sku_name": "string",
        "usage_unit": "string",
        "quantity": "double",
        "list_cost": "double",
        "loaded_at": "timestamp",
    },
    "agent_cost": {
        "usage_date": "date",
        "space_id": "string",
        "warehouse_id": "string",
        "identity_type": "string",
        "identity": "string",
        "method": "string",
        "queries": "bigint",
        "duration_ms": "double",
        "list_cost": "double",
        "warehouse_list_cost": "double",
        "capped": "boolean",
        "complete": "boolean",
        "loaded_at": "timestamp",
    },
    "model_cost": {
        "usage_date": "date",
        "surface": "string",
        "identity_type": "string",
        "identity": "string",
        "sku_name": "string",
        "usage_unit": "string",
        "free": "boolean",
        "quantity": "double",
        "list_cost": "double",
        "complete": "boolean",
        "loaded_at": "timestamp",
    },
}
#: The merge keys of each kind.
KEYS: dict[str, tuple[str, ...]] = {
    "messages": ("space_id", "message_id"),
    "feedback": ("space_id", "message_id", "source", "recorded_at"),
    "benchmarks": ("space", "run_id", "question"),
    "cost": ("usage_date", "warehouse_id", "sku_name"),
    "agent_cost": ("usage_date", "space_id", "warehouse_id", "identity_type", "identity"),
    "model_cost": ("usage_date", "surface", "identity_type", "identity", "sku_name"),
}
#: The columns that hold message text: written only into a declared restricted scope.
TEXT_COLUMNS: dict[str, tuple[str, ...]] = {
    "messages": ("question", "answer", "sql"),
    "feedback": ("note", "question", "corrected_sql", "instruction"),
    "benchmarks": (),
    "cost": (),
    "agent_cost": (),
    "model_cost": (),
}
#: The option key the ``usage_*`` attributes travel under.
OPTION_KEY = "genie_usage"
DEFAULT_CONVERSATIONS = 50
DEFAULT_COST_DAYS = 30
#: Days at the end of the window whose billing rows may still arrive; their rows are written ``complete = false``.
DEFAULT_LATENCY_DAYS = 2
#: How ``agent_cost`` prices an agent's SQL: a time share of the warehouse line, or the platform's attributed cost.
SQL_COST_METHODS = ("estimate", "attributed")
#: The attributes the base fixes from the kind; a subclass may not declare them.
_DERIVED = ("schema", "keys", "primary_key")
_USAGE_FIELDS = (
    "usage",
    "usage_spaces",
    "usage_conversations",
    "usage_include_text",
    "usage_text_scopes",
    "usage_triage",
    "usage_history",
    "usage_warehouses",
    "usage_cost_days",
    "usage_run_benchmarks",
    "usage_sql_cost",
    "usage_latency_days",
    "usage_by_identity",
)
_SCOPE = re.compile(r"^[A-Za-z0-9_]+\.[A-Za-z0-9_]+$")
_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _names(value: object, what: str, pattern: re.Pattern[str] | None = None) -> list[str]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list | tuple) or not all(isinstance(item, str) and item for item in items):
        msg = f"{what} must be a list of non-empty strings, got {value!r}"
        raise ValidationError(msg)
    if pattern is not None:
        bad = [item for item in items if not pattern.match(item)]
        if bad:
            msg = f"{what} has malformed entries {bad}"
            raise ValidationError(msg)
    return list(items)


def _count(value: object, what: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"{what} must be a positive integer, got {value!r}"
        raise ValidationError(msg)
    return value


def _flag(values: Mapping[str, object], item: str) -> bool:
    value = values.get(item) or False
    if not isinstance(value, bool):
        msg = f"{item} must be True or False, got {value!r}"
        raise ValidationError(msg)
    return value


def _cost_options(kind: object, values: Mapping[str, object]) -> dict[str, object]:
    """Validate the options only the cost kinds read: the SQL cost method, the latency window and identities."""
    method = values.get("usage_sql_cost") or "estimate"
    if method not in SQL_COST_METHODS:
        msg = f"usage_sql_cost must be one of {', '.join(SQL_COST_METHODS)}, got {method!r}"
        raise ValidationError(msg)
    latency = values.get("usage_latency_days")
    latency = DEFAULT_LATENCY_DAYS if latency is None else latency
    if isinstance(latency, bool) or not isinstance(latency, int) or latency < 0:
        msg = f"usage_latency_days must be a non-negative integer, got {latency!r}"
        raise ValidationError(msg)
    by_identity = _flag(values, "usage_by_identity")
    if kind not in ("agent_cost", "model_cost") and (values.get("usage_sql_cost") or by_identity):
        msg = "usage_sql_cost and usage_by_identity apply only to usage = 'agent_cost' or 'model_cost'"
        raise ValidationError(msg)
    return {"sql_cost": method, "latency_days": latency, "by_identity": by_identity}


def usage_options(values: Mapping[str, object]) -> dict[str, object]:
    """Validate the ``usage_*`` attribute values and return them as the ``genie_usage`` option."""
    kind = values.get("usage")
    if kind not in SCHEMAS:
        msg = f"usage must be one of {', '.join(SCHEMAS)}, got {kind!r}"
        raise ValidationError(msg)
    include_text = values.get("usage_include_text") or False
    if not isinstance(include_text, bool):
        msg = f"usage_include_text must be True or False, got {include_text!r}"
        raise ValidationError(msg)
    scopes = _names(values.get("usage_text_scopes") or [], "usage_text_scopes", _SCOPE)
    if include_text and not scopes:
        msg = "usage_include_text needs usage_text_scopes: the catalog.schema scopes allowed to hold message text"
        raise ValidationError(msg)
    options: dict[str, object] = {
        "kind": kind,
        "spaces": _names(values.get("usage_spaces") or [], "usage_spaces", _ID),
        "conversations": _count(values.get("usage_conversations"), "usage_conversations", DEFAULT_CONVERSATIONS),
        "include_text": include_text,
        "text_scopes": scopes,
    }
    for item, key in (("usage_triage", "triage"), ("usage_history", "history")):
        path = values.get(item)
        if path is not None and (not isinstance(path, str) or not path):
            msg = f"{item} must be a path, got {path!r}"
            raise ValidationError(msg)
        options[key] = path or ""
    if kind == "benchmarks" and not options["history"]:
        msg = "usage = 'benchmarks' needs usage_history: the directory bundle genie-test stores runs in"
        raise ValidationError(msg)
    run_benchmarks = _flag(values, "usage_run_benchmarks")
    if run_benchmarks and (kind != "benchmarks" or not options["spaces"]):
        msg = "usage_run_benchmarks needs usage = 'benchmarks' and usage_spaces: the space ids to evaluate"
        raise ValidationError(msg)
    options["run_benchmarks"] = run_benchmarks
    warehouses = _names(values.get("usage_warehouses") or [], "usage_warehouses", _ID)
    if kind in ("cost", "agent_cost") and not warehouses:
        msg = f"usage = {kind!r} needs usage_warehouses: the SQL warehouse ids the spaces run on"
        raise ValidationError(msg)
    options["warehouses"] = warehouses
    options["cost_days"] = _count(values.get("usage_cost_days"), "usage_cost_days", DEFAULT_COST_DAYS)
    options.update(_cost_options(kind, values))
    return options


class GenieUsageTable(MergeTable, builtin=True):
    """A Genie usage table: ``usage`` picks the kind (one of :data:`SCHEMAS`).

    The kind fixes ``schema``, ``keys`` and ``primary_key``. ``usage_spaces`` limits the spaces read (empty: every space
    the identity sees) and ``usage_conversations`` the recent conversations per space. Message text (question, answer,
    SQL, triage note, corrected SQL and instruction line) stays null unless ``usage_include_text`` is true and the
    target's ``catalog.schema`` is one of ``usage_text_scopes``; text requested for any other target refuses.
    ``usage_triage`` is the portal's triage log, ``usage_history`` the benchmark history directory and
    ``usage_warehouses`` with ``usage_cost_days`` the warehouse usage counted as cost. ``usage_run_benchmarks`` makes a
    ``benchmarks`` task first run one benchmark evaluation per ``usage_spaces`` id into ``usage_history`` (the scheduled
    regression run). ``agent_cost`` prices each agent's SQL on ``usage_warehouses`` by ``usage_sql_cost``
    (``estimate``: a time share of the warehouse line, the default; ``attributed``: the platform's attributed cost),
    never above the warehouse line; ``model_cost`` reads the Genie model DBUs by surface, identity type and SKU.
    ``usage_latency_days`` marks the most recent days ``complete = false``; ``usage_by_identity`` writes the run-as
    identity itself, which stays empty otherwise. Relative paths resolve against the working directory.
    """

    declaration_fields = (*MergeTable.declaration_fields, *_USAGE_FIELDS)
    on_empty: ClassVar[str] = "allow_empty"
    usage: ClassVar[str | None] = None
    usage_spaces: ClassVar[Sequence[str]] = ()
    usage_conversations: ClassVar[int | None] = None
    usage_include_text: ClassVar[bool] = False
    usage_text_scopes: ClassVar[Sequence[str]] = ()
    usage_triage: ClassVar[str | None] = None
    usage_history: ClassVar[str | None] = None
    usage_warehouses: ClassVar[Sequence[str]] = ()
    usage_cost_days: ClassVar[int | None] = None
    usage_run_benchmarks: ClassVar[bool] = False
    usage_sql_cost: ClassVar[str | None] = None
    usage_latency_days: ClassVar[int | None] = None
    usage_by_identity: ClassVar[bool] = False

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the usage attributes, derive the table attributes of the kind and declare the merge table."""
        subject = str(values.get("name") or default_name)
        declared = sorted(item for item in _DERIVED if values.get(item) not in (None, (), [], {}))
        if declared:
            msg = f"{subject}: a Genie usage table derives {declared} from usage; do not declare them"
            raise ValidationError(msg)
        try:
            options = usage_options(values)
        except ValidationError as error:
            msg = f"{subject}: {error.message}"
            raise ValidationError(msg) from error
        kind = str(options["kind"])
        merged = {k: v for k, v in values.items() if k not in _USAGE_FIELDS}
        merged.update(schema=dict(SCHEMAS[kind]), keys=list(KEYS[kind]), primary_key=list(KEYS[kind]))
        declaration = super().declare(default_name, merged)
        return replace(declaration, options={**declaration.options, OPTION_KEY: options})

    def usage_option(self) -> Mapping[str, Any]:
        """Return the validated ``genie_usage`` option of this task."""
        return cast("Mapping[str, Any]", self.declaration.options[OPTION_KEY])

    def usage_sources(self, ctx: TaskContext) -> object:
        """Return the sources the rows come from; tests override this with fakes."""
        from bricksmith.dab.genie_usage import default_sources  # noqa: PLC0415 - heavy integration loaded where used

        return default_sources(ctx, self.usage_option())

    def build(self, ctx: TaskContext) -> object:
        """Collect the kind's rows from :meth:`usage_sources` and return them as a typed frame."""
        from bricksmith.dab.genie_usage import build_frame  # noqa: PLC0415 - heavy integration loaded where used

        return build_frame(ctx, self.usage_option(), self.usage_sources(ctx))


__all__ = ["KEYS", "OPTION_KEY", "SCHEMAS", "SQL_COST_METHODS", "TEXT_COLUMNS", "GenieUsageTable", "usage_options"]
