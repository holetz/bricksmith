"""Plan construction: root selection, closure, filters and validation against a current graph."""

from __future__ import annotations

import fnmatch
import hashlib
import json
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any

from bricksmith.errors import AuthorizationError, ConfigError, PlanError, StalePlanError
from bricksmith.params import Period, period_of, shift_period
from bricksmith.plan.model import (
    ERROR,
    RUN,
    SKIP,
    WARNING,
    Issue,
    Plan,
    PlanEntry,
    ReadBinding,
    Selection,
    Target,
)
from bricksmith.staging import StagingRule
from bricksmith.tasks.declaration import DATA
from bricksmith.tasks.workflow import JOB_FIELDS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.graph.model import TaskGraph, TaskNode
    from bricksmith.runner.periods import PeriodInspector

DEFAULT_OPERATION = "write"


def graph_fingerprint(graph: TaskGraph) -> str:
    """Hash what execution depends on (identities, flags, outputs, edges); line numbers are ignored."""
    content = {
        "edges": sorted(
            [e.consumer, e.kind, e.reference, e.target, e.producer] for e in graph.edges if e.target is not None
        ),
        "errors": sorted(d.code for d in graph.errors),
        "outputs": [[o.name, o.physical, list(o.producers)] for o in graph.outputs],
        "tasks": [{key: value for key, value in t.to_dict().items() if key != "line"} for t in graph.tasks],
    }
    if graph.read_levels:
        content["read_levels"] = [level.to_dict() for level in graph.read_levels]
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def declared_operations(node: TaskNode) -> tuple[str, ...]:
    """Return the operations a task declares: ``operations``, else its ``write`` strategy, else ``write``."""
    if node.operations:
        return tuple(sorted(node.operations))
    strategy = node.metadata.get("write")
    return (strategy,) if isinstance(strategy, str) and strategy else (DEFAULT_OPERATION,)


def _matches(task_id: str, patterns: Iterable[str]) -> bool:
    bare = task_id.split("[", 1)[0]
    return any(fnmatch.fnmatchcase(task_id, p) or fnmatch.fnmatchcase(bare, p) for p in patterns)


def _closure(seeds: set[str], links: dict[str, set[str]]) -> set[str]:
    seen = set(seeds)
    stack = list(seeds)
    while stack:
        for nxt in links.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _stability_targets(
    node: TaskNode, physical: dict[str, str], issues: list[Issue], root: Path | None
) -> tuple[Target, ...]:
    """Return the declared stability targets of a task; an invalid declaration becomes an error issue."""
    if "stability" not in node.metadata:
        return ()
    from bricksmith.errors import ValidationError  # noqa: PLC0415 - keep the import order light
    from bricksmith.monitor.stability.hook import stability_targets  # noqa: PLC0415 - only for declaring tasks

    try:
        return stability_targets(node.metadata, {n: physical[n] for n in node.outputs}, Target, root)
    except ValidationError as error:
        issues.append(Issue("invalid_stability", ERROR, f"{node.id}: {error}", node.id))
        return ()


def _model_monitoring_targets(
    node: TaskNode, physical: dict[str, str], issues: list[Issue], root: Path | None
) -> tuple[Target, ...]:
    """Return the declared model monitoring targets of a task; an invalid declaration becomes an error issue."""
    if "model_monitoring" not in node.metadata:
        return ()
    from bricksmith.errors import ValidationError  # noqa: PLC0415 - keep the import order light
    from bricksmith.monitor.model.hook import model_monitoring_targets  # noqa: PLC0415 - only for declaring tasks

    try:
        return model_monitoring_targets(node.metadata, {n: physical[n] for n in node.outputs}, Target, root)
    except ValidationError as error:
        issues.append(Issue("invalid_model_monitoring", ERROR, f"{node.id}: {error}", node.id))
        return ()


def task_period(node: TaskNode, reference: date, *, lagged: bool) -> Period | None:
    """Return a period task's period for ``reference`` (shifted back its ``lag`` when ``lagged``), else ``None``."""
    declared = node.metadata.get("period")
    if not isinstance(declared, dict):
        return None
    period = period_of(reference, str(declared["type"]))  # pyright: ignore[reportUnknownArgumentType]
    lag = declared["lag"]  # pyright: ignore[reportUnknownVariableType]
    return shift_period(period, lag) if lagged and isinstance(lag, int) else period


type Segments = tuple[tuple[str, tuple[str, ...]], ...]


def _slice_options(node: TaskNode, period: Period | None, segments: Segments = ()) -> dict[str, object]:
    """Return the write options: a period task replaces the rows whose period column holds its period end.

    With ``segments`` it replaces only the rows that also hold one of the selected values of every
    dimension: one slice per combination, in dimension order.
    """
    options = dict(node.metadata)
    declared = options.pop("period", None)
    if period is not None and isinstance(declared, dict):
        slices: list[dict[str, object]] = [{str(declared["column"]): period.key}]  # pyright: ignore[reportUnknownArgumentType]
        for dimension, values in segments:
            slices = [{**item, dimension: value} for item in slices for value in values]
        options["partitions"] = slices
    return options


def _segment_issues(node: TaskNode, segments: Segments) -> list[Issue]:
    """Return an error when a segmented period task's schema lacks a segment dimension."""
    schema = node.metadata.get("schema")
    columns = {str(c.get("name")) for c in schema if isinstance(c, dict)} if isinstance(schema, list) else set()  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
    missing = [dimension for dimension, _ in segments if dimension not in columns]
    if not missing:
        return []
    text = (
        f"{node.id}: a segment rerun limits its period slice by {', '.join(missing)}, which its schema does not "
        "declare; drop --segment or narrow the selection to tasks that carry the column"
    )
    return [Issue("segment_column_missing", ERROR, text, node.id)]


def _binding(
    reference: str, kind: str, target: str, physical: dict[str, str], bound: Mapping[str, tuple[str, str]]
) -> ReadBinding:
    """Return the read binding of one edge: a data read the fallback decided carries its level's name."""
    if kind == DATA and target in bound:
        name, level = bound[target]
        return ReadBinding(reference, kind, name, level)
    return ReadBinding(reference, kind, physical.get(target, target))


def _entry(  # noqa: PLR0913 - the entry and where its issues go
    graph: TaskGraph,
    node: TaskNode,
    action: str,
    reason: str,
    by: str,
    *,
    issues: list[Issue],
    period: Period | None,
    bound: Mapping[str, tuple[str, str]],
    segments: Segments = (),
) -> PlanEntry:
    physical = {o.name: o.physical for o in graph.outputs}
    reads = {
        _binding(e.reference, e.kind, e.target, physical, bound)
        for e in graph.edges
        if e.consumer == node.id and e.target is not None
    }
    operations = declared_operations(node)
    options = _slice_options(node, period, segments)
    if "foreign_keys" in options:
        options["foreign_keys"] = graph.foreign_keys(node.id)
    return PlanEntry(
        task_id=node.id,
        action=action,
        reason=reason,
        selected_by=by,
        kind=node.kind,
        path=node.path,
        cls=node.cls,
        variant=dict(node.variant),
        depends_on=graph.predecessors(node.id),
        reads=tuple(sorted(reads, key=lambda r: (r.kind, r.reference, r.physical))),
        targets=(
            *(Target(name, physical[name], operations, node.protected, options) for name in node.outputs),
            *_stability_targets(node, physical, issues, graph.root),
            *_model_monitoring_targets(node, physical, issues, graph.root),
        ),
        sinks=tuple(sorted(node.external_sinks)),
        ops=node.ops,
        period=period,
        segments=segments,
        slice_mode=node.slice_mode,
    )


def build_plan(  # noqa: PLR0913 - one keyword per documented selection field
    graph: TaskGraph,
    *,
    roots: Sequence[str] = (),
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    upstream: bool = True,
    downstream: bool = False,
    include_static: bool = False,
    partial: bool = False,
    done: Sequence[str] = (),
    period: date | None = None,
    period_exact: bool = False,
    today: date | None = None,
    inspector: PeriodInspector | None = None,
    present: Sequence[str] = (),
    force: bool = False,
    fallback: Mapping[str, str] | None = None,
    segments: Mapping[str, Sequence[str]] | None = None,
    staging: StagingRule | None = None,
) -> Plan:
    """Select ``roots`` (all tasks when empty), close them over data and ``after`` edges and decide each action.

    A period task (a ``SliceTable`` with ``period``) gets the period of ``period`` (normalised, its
    ``lag`` not applied), or without it the period ``lag`` periods before ``today``'s (default: the
    current date). With ``period_exact`` (one step of a range), a period task whose period does not
    end on ``period`` is skipped.

    Tasks are identified by id or ``fnmatch`` pattern; a pattern without ``[...]`` also matches every
    variant. ``include``/``exclude`` filter the closure (roots too). Disabled tasks, static tasks that
    are not roots (unless ``include_static``), ``done`` tasks and workflow tasks (which run only in a
    deployed job) are listed as ``skip`` with a reason.
    With an ``inspector`` a period task whose period already has rows is skipped (unless ``force``); the
    skipped ``task_id@period`` pairs are kept in the selection, and ``present`` replays them without the
    inspector. An incomplete closure is an error issue unless ``partial`` downgrades it to a warning. The plan is
    always returned, never raised for project findings; ``plan.errors`` tells whether it can be applied.

    ``fallback`` maps a logical output to the read level (``graph.read_levels``) its data reads bind to,
    as :func:`bricksmith.plan.fallback.resolve_read_fallback` chose it; ``""`` records that no level had
    it. A read bound to a level satisfies the closure for its producer. Writes never fall back: a
    fallback for an output whose producer runs in the plan is an error.

    ``segments`` (``{dimension: values}``, as :func:`bricksmith.params.parse_segments` returns it) limits
    every period task that runs to the rows of its period holding the selected values; such a task must
    declare each dimension in its schema, and a segment selection that runs no period task is an error.

    ``staging`` (a staged run, see :mod:`bricksmith.staging`) writes every target of a task that runs to
    its staging name (``Target.staged_from`` keeps the consumed name), and binds each data read of a
    target written in this plan to that staging name; other reads keep the consumed name. A staging
    name that is a consumed output of the graph is an error.
    """
    selection = Selection(
        tuple(roots),
        tuple(include),
        tuple(exclude),
        upstream,
        downstream,
        include_static,
        partial,
        tuple(sorted(done)),
        present=tuple(sorted(present)),
        **_reference(graph, period, today, exact=period_exact),
        fallback=tuple(sorted((fallback or {}).items())),
        segments=tuple((str(k), tuple(str(v) for v in values)) for k, values in sorted((segments or {}).items())),
        staging=tuple(sorted(staging.to_dict().items())) if staging is not None else (),
    )
    fingerprint = graph_fingerprint(graph)
    if not graph.ok:
        codes = ", ".join(sorted({d.code for d in graph.errors}))
        issue = Issue("invalid_graph", ERROR, f"the dependency graph has errors ({codes}); no plan can start", "")
        return Plan(selection, fingerprint, (), (issue,))

    ids = [node.id for node in graph.tasks]
    root_ids = set(ids) if not roots else {i for i in ids if _matches(i, roots)}
    issues = [
        Issue("unknown_root", ERROR, f"no task matches {pattern!r}", pattern)
        for pattern in roots
        if not any(_matches(i, [pattern]) for i in ids)
    ]
    up: dict[str, set[str]] = {i: set(graph.predecessors(i)) for i in ids}
    down: dict[str, set[str]] = {i: set() for i in ids}
    for consumer, producers in up.items():
        for producer in producers:
            down[producer].add(consumer)
    upstream_of_roots = _closure(root_ids, up)
    selected = set(root_ids)
    if upstream:
        selected |= upstream_of_roots
    if downstream:
        selected |= _closure(root_ids, down)
    if include:
        selected = {i for i in selected if _matches(i, include)}
    selected = {i for i in selected if not _matches(i, exclude)}
    if not selected and not issues:
        issues.append(Issue("empty_selection", ERROR, "the selection matches no task", ""))

    bound, fallback_issues = _bound_reads(graph, selection.fallback)
    issues.extend(fallback_issues)
    order = [task_id for task_id in graph.order() if task_id in selected]
    entries, found = _entries_for(graph, order, root_ids, upstream_of_roots, selection, bound=bound)
    written = _present_periods(graph, entries, inspector) if inspector is not None and not force else []
    if written:
        selection = replace(selection, present=tuple(sorted({*selection.present, *written})))
        entries, found = _entries_for(graph, order, root_ids, upstream_of_roots, selection, bound=bound)
    issues.extend(found)
    entries, staged_issues = _staged(graph, entries, staging)
    issues.extend(staged_issues)
    issues.extend(_produced_fallback(graph, entries, selection.fallback))
    issues.extend(_closure_issues(entries, WARNING if partial else ERROR, _covered(graph, bound)))
    if selection.segments and not any(e.action == RUN and e.period is not None for e in entries):
        text = "a segment rerun limits period slices, but this selection runs no period task"
        issues.append(Issue("segment_without_period_task", ERROR, text, ""))
    return Plan(selection, fingerprint, tuple(entries), tuple(issues))


def _entries_for(  # noqa: PLR0913 - the selection, its roots and the fallback-bound reads
    graph: TaskGraph,
    order: Sequence[str],
    root_ids: set[str],
    upstream_of_roots: set[str],
    selection: Selection,
    *,
    bound: Mapping[str, tuple[str, str]],
) -> tuple[list[PlanEntry], list[Issue]]:
    """Return the plan entries of the selected tasks in ``order`` and the issues their declarations raise."""
    entries: list[PlanEntry] = []
    found: list[Issue] = []
    for task_id in order:
        node = graph.task(task_id)
        by = "root" if task_id in root_ids else ("upstream" if task_id in upstream_of_roots else "downstream")
        resolved = _resolved_period(node, selection)
        action, reason = _action(node, is_root=task_id in root_ids, selection=selection, period=resolved)
        segments = selection.segments if action == RUN and resolved is not None else ()
        found.extend(_segment_issues(node, segments))
        entry = _entry(graph, node, action, reason, by, issues=found, period=resolved, bound=bound, segments=segments)
        entries.append(entry)
        found.extend(_start_issues(node, action, resolved))
    return entries, found


def _staged(
    graph: TaskGraph, entries: list[PlanEntry], rule: StagingRule | None
) -> tuple[list[PlanEntry], list[Issue]]:
    """Return ``entries`` with every running target on its staging name and the reads of those targets rebound."""
    if rule is None:
        return entries, []
    names: dict[str, str] = {}
    issues: list[Issue] = []
    for target in (t for e in entries if e.action == RUN for t in e.targets):
        try:
            names[target.physical] = rule.name(target.physical)
        except ConfigError as error:
            issues.append(Issue("staging_unnamed", ERROR, str(error), target.physical))
    consumed = {o.physical for o in graph.outputs}
    issues.extend(
        Issue(
            "staging_collision",
            ERROR,
            f"the staging name {staged} of {physical} is a consumed output of the project; "
            "choose another [staging] schema_suffix or catalog",
            physical,
        )
        for physical, staged in sorted(names.items())
        if staged in consumed
    )
    staged_entries: list[PlanEntry] = []
    for entry in entries:
        if entry.action != RUN:
            staged_entries.append(entry)
            continue
        targets = tuple(
            replace(t, physical=names[t.physical], staged_from=t.physical) if t.physical in names else t
            for t in entry.targets
        )
        reads = tuple(
            replace(r, physical=names[r.physical], staged_from=r.physical)
            if r.kind == DATA and not r.level and r.physical in names
            else r
            for r in entry.reads
        )
        ordered = tuple(sorted(reads, key=lambda r: (r.kind, r.reference, r.physical)))
        staged_entries.append(replace(entry, targets=targets, reads=ordered))
    return staged_entries, issues


def _bound_reads(
    graph: TaskGraph, fallback: tuple[tuple[str, str], ...]
) -> tuple[dict[str, tuple[str, str]], list[Issue]]:
    """Return ``logical -> (physical, level)`` for every resolved fallback, and the issues of the others."""
    levels = {level.name: level for level in graph.read_levels}
    bound: dict[str, tuple[str, str]] = {}
    issues: list[Issue] = []
    for logical, name in fallback:
        level = levels.get(name)
        if not name:
            text = (
                f"no read level ({', '.join(levels) or 'none declared'}) has {logical}; the read stays on this target"
            )
            issues.append(Issue("fallback_unresolved", WARNING, text, logical))
        elif level is None or logical not in level.physical:
            text = f"the fallback for {logical} names {name!r}, which is not a read level of this target for it"
            issues.append(Issue("unknown_fallback_level", ERROR, text, logical))
        else:
            bound[logical] = (level.physical[logical], name)
    return bound, issues


def _produced_fallback(
    graph: TaskGraph, entries: list[PlanEntry], fallback: tuple[tuple[str, str], ...]
) -> list[Issue]:
    """Refuse a fallback for an output a task of this plan writes: writes, and reads of them, never fall back."""
    running = {e.task_id.partition("@")[0] for e in entries if e.action == RUN}  # a batch entry is task@period
    producers = {o.name: o.producers for o in graph.outputs}
    return [
        Issue(
            "fallback_produced",
            ERROR,
            f"{logical} is written by {', '.join(writers)} in this plan; it cannot fall back",
            logical,
        )
        for logical, name in fallback
        if name and (writers := sorted(set(producers.get(logical, ())) & running))
    ]


def _covered(graph: TaskGraph, bound: Mapping[str, tuple[str, str]]) -> dict[str, set[str]]:
    """Return, per consumer, the producers whose every edge from it is a data read the fallback bound."""
    edges: dict[tuple[str, str], list[bool]] = {}
    for e in graph.edges:
        if e.producer is not None:
            edges.setdefault((e.consumer, e.producer), []).append(e.kind == DATA and e.target in bound)
    covered: dict[str, set[str]] = {}
    for (consumer, producer), flags in edges.items():
        if all(flags):
            covered.setdefault(consumer, set()).add(producer)
    return covered


def _reference(graph: TaskGraph, period: date | None, today: date | None, *, exact: bool) -> dict[str, Any]:
    """Return the selection's period fields; they stay empty when no task declares a period."""
    if not any(isinstance(node.metadata.get("period"), dict) for node in graph.tasks):
        return {}
    if period is not None:
        return {"period": period.isoformat(), "period_exact": exact}
    return {"today": (today or date.today()).isoformat()}  # noqa: DTZ011 - the run's local calendar day


def _resolved_period(node: TaskNode, selection: Selection) -> Period | None:
    """Return a period task's period: the given reference normalised, or ``lag`` periods before today's."""
    if selection.period:
        return task_period(node, date.fromisoformat(selection.period), lagged=False)
    if selection.today:
        return task_period(node, date.fromisoformat(selection.today), lagged=True)
    return None


def _action(node: TaskNode, *, is_root: bool, selection: Selection, period: Period | None) -> tuple[str, str]:
    if not node.enabled:
        return SKIP, "disabled"
    if node.id in selection.done or (period is not None and f"{node.id}@{period.key}" in selection.done):
        return SKIP, "done in a previous run"
    if node.static and not is_root and not selection.include_static:
        return SKIP, "static output; not recomputed"
    if node.kind in JOB_FIELDS:
        return SKIP, f"{node.kind} workflow task; runs only in a deployed job"
    reason = _period_skip(node, selection, period)
    return (SKIP, reason) if reason else (RUN, "selected")


def _period_skip(node: TaskNode, selection: Selection, period: Period | None) -> str:
    """Return why a period task does not run for ``period`` (not this step's, or already written), else ``""``."""
    if period is None:
        return ""
    if selection.period_exact and period.key != selection.period:
        return f"no {period.type} period ends on {selection.period}"
    return f"period {period.key} already has rows" if f"{node.id}@{period.key}" in selection.present else ""


def _present_periods(graph: TaskGraph, entries: Sequence[PlanEntry], inspector: PeriodInspector) -> list[str]:
    """Return the ``task_id@period`` of every period task about to run whose slice already has rows."""
    found: list[str] = []
    for entry in entries:
        declared = graph.task(entry.task_id).metadata.get("period")
        if entry.action != RUN or entry.period is None or not entry.targets or not isinstance(declared, dict):
            continue
        column = str(declared["column"])  # pyright: ignore[reportUnknownArgumentType]
        if inspector.has_rows(entry.targets[0].physical, column, entry.period.key):
            found.append(f"{entry.task_id}@{entry.period.key}")
    return found


def _start_issues(node: TaskNode, action: str, period: Period | None) -> list[Issue]:
    """Return an error when a period task would write a period that ends before its declared ``period_start``."""
    declared = node.metadata.get("period")
    start = declared.get("start") if isinstance(declared, dict) else None  # pyright: ignore[reportUnknownMemberType]
    if action != RUN or period is None or not isinstance(start, str) or period.end >= date.fromisoformat(start):
        return []
    text = (
        f"{node.id}: period {period.key} is before its period_start {start}; choose a period ending on or after {start}"
    )
    return [Issue("period_before_start", ERROR, text, node.id)]


def _closure_issues(entries: list[PlanEntry], severity: str, covered: Mapping[str, set[str]]) -> list[Issue]:
    planned = {e.task_id: e for e in entries}
    issues: list[Issue] = []
    for item in entries:
        if item.action != RUN:
            continue
        for producer in item.depends_on:
            if producer.partition("@")[0] in covered.get(item.task_id.partition("@")[0], ()):
                continue
            found = planned.get(producer)
            if found is None:
                text = f"{item.task_id} reads {producer}, which is not in the plan (not selected or filtered out)"
                issues.append(Issue("missing_upstream", severity, text, producer))
            elif found.reason == "disabled":
                text = f"{item.task_id} reads {producer}, which is disabled"
                issues.append(Issue("disabled_upstream", severity, text, producer))
    if entries and not any(e.action == RUN for e in entries):
        issues.append(Issue("nothing_to_run", WARNING, "every selected task is skipped", ""))
    return issues


def build_batch_plan(graph: TaskGraph, ends: Sequence[date], **options: Any) -> Plan:  # noqa: ANN401 - build_plan's
    """Plan several period ends as ONE plan; ``options`` are the keyword settings of :func:`build_plan`.

    Each end is planned as one step of a range (``period_exact``). Tasks without ``period`` appear once;
    a period task appears once per end its period ends on, as ``<task id>@<period end>``. It depends on
    its producers' entries up to its own end and on its own previous period, so periods run oldest first.
    One end gives exactly that step's plan.
    """
    if len(ends) == 1:
        return build_plan(graph, period=ends[0], period_exact=True, **options)
    steps = [build_plan(graph, period=end, period_exact=True, **options) for end in ends]
    first = steps[0]
    if not first.entries:
        return first
    kept = _batch_entries(graph, steps, ends)
    present = sorted({p for step in steps for p in step.selection.present})
    selection = replace(first.selection, period="", period_exact=False, present=tuple(present))
    selection = replace(selection, batch=tuple(end.isoformat() for end in ends))
    closure = {"missing_upstream", "disabled_upstream", "nothing_to_run"}
    seen: set[tuple[str, str, str]] = set()
    issues: list[Issue] = []
    for item in (i for step in steps for i in step.issues if i.code not in closure):
        if (item.code, item.message, item.subject) not in seen:
            seen.add((item.code, item.message, item.subject))
            issues.append(item)
    bound, _ = _bound_reads(graph, first.selection.fallback)
    issues.extend(_closure_issues(kept, WARNING if first.selection.partial else ERROR, _covered(graph, bound)))
    return Plan(selection, first.graph_fingerprint, tuple(kept), tuple(issues))


def _batch_entries(graph: TaskGraph, steps: Sequence[Plan], ends: Sequence[date]) -> list[PlanEntry]:
    """Merge the per-end plans' entries in task order, renaming and rewiring the period tasks'."""
    keys = [end.isoformat() for end in ends]
    chosen: dict[str, list[tuple[str, PlanEntry]]] = {}
    for task_id in (t for t in graph.order() if any(e.task_id == t for e in steps[0].entries)):
        entries = [(key, step.entry(task_id)) for key, step in zip(keys, steps, strict=True)]
        if entries[0][1].period is None:
            chosen[task_id] = [(keys[-1], entries[0][1])]
            continue
        own = [(key, e) for key, e in entries if e.period is not None and e.period.key == key]
        chosen[task_id] = [(key, replace(e, task_id=f"{task_id}@{key}")) for key, e in own] or [entries[0]]
    merged: list[PlanEntry] = []
    for pairs in chosen.values():
        for index, (key, entry) in enumerate(pairs):
            deps = [dep for p in entry.depends_on for dep in _batch_ids(chosen.get(p), key, p)]
            if index and entry.period is not None:  # one period of a task at a time, oldest first
                deps.append(pairs[index - 1][1].task_id)
            merged.append(replace(entry, depends_on=tuple(deps)))
    return merged


def _batch_ids(pairs: list[tuple[str, PlanEntry]] | None, end: str, producer: str) -> list[str]:
    """Return the ids a consumer ending at ``end`` waits for in place of ``producer``."""
    if pairs is None:
        return [producer]
    ids = [entry.task_id for key, entry in pairs if key <= end]
    return ids or [entry.task_id for _, entry in pairs]


def plan_again(plan: Plan, graph: TaskGraph) -> Plan:
    """Rebuild a plan from ``graph`` with the selection recorded in ``plan``."""
    s = plan.selection
    if s.batch:
        return build_batch_plan(graph, [date.fromisoformat(end) for end in s.batch], **_options(s))
    return build_plan(
        graph,
        roots=s.roots,
        include=s.include,
        exclude=s.exclude,
        upstream=s.upstream,
        downstream=s.downstream,
        include_static=s.include_static,
        partial=s.partial,
        done=s.done,
        period=date.fromisoformat(s.period) if s.period else None,
        period_exact=s.period_exact,
        today=date.fromisoformat(s.today) if s.today else None,
        present=s.present,
        fallback=dict(s.fallback),
        segments=dict(s.segments),
        staging=_staging(s),
    )


def _staging(s: Selection) -> StagingRule | None:
    """Return the staging rule a recorded selection carries, else ``None``."""
    return StagingRule.from_dict(dict(s.staging)) if s.staging else None


def _options(s: Selection) -> dict[str, Any]:
    """Return the :func:`build_plan` keywords a recorded selection stands for, apart from its period."""
    return {
        "roots": s.roots,
        "include": s.include,
        "exclude": s.exclude,
        "upstream": s.upstream,
        "downstream": s.downstream,
        "include_static": s.include_static,
        "partial": s.partial,
        "done": s.done,
        "present": s.present,
        "fallback": dict(s.fallback),
        "segments": dict(s.segments),
        "staging": _staging(s),
    }


def validate_plan(plan: Plan, graph: TaskGraph) -> None:
    """Reject a plan that has errors or no longer matches ``graph`` (graph, tasks, order or targets changed)."""
    if plan.errors:
        listed = "; ".join(f"{i.code}: {i.message}" for i in plan.errors)
        msg = f"the plan has errors and cannot start: {listed}"
        raise PlanError(msg)
    current = plan_again(plan, graph)
    if current.graph_fingerprint != plan.graph_fingerprint:
        msg = "stale plan: the task graph changed since the plan was made; plan again"
        raise StalePlanError(msg)
    if current.fingerprint != plan.fingerprint:
        before = {e.task_id: e for e in plan.entries}
        after = {e.task_id: e for e in current.entries}
        changed = sorted(t for t in {*before, *after} if before.get(t) != after.get(t))
        msg = f"stale plan: targets, order or scope changed for {', '.join(changed) or 'the selection'}; plan again"
        raise StalePlanError(msg)


def check_authorization(plan: Plan) -> None:
    """Require a grant for every operation on every protected target that runs; reject grants beyond the plan.

    Grants are exact (object, operation) pairs: authorizing one protected output never covers the
    protected outputs of its upstream tasks, which need their own grants.
    """
    if plan.grants and plan.granted_for != plan.fingerprint:
        msg = "the authorizations were granted for a different plan; review and authorize again"
        raise AuthorizationError(msg)
    targets = {t.physical: t for e in plan.to_run for t in e.targets}
    for grant in plan.grants:
        target = targets.get(grant.object)
        if target is None or not set(grant.operations) <= set(target.operations):
            msg = f"authorization for {grant.object!r} {list(grant.operations)} is outside the reviewed plan"
            raise AuthorizationError(msg)
    granted = {(g.object, op) for g in plan.grants for op in g.operations}
    missing = sorted(
        f"{t.physical}:{op}"
        for e in plan.to_run
        for t in e.targets
        if t.protected
        for op in t.operations
        if (t.physical, op) not in granted
    )
    if missing:
        msg = f"protected targets are not authorized: {', '.join(missing)}"
        raise AuthorizationError(msg)
