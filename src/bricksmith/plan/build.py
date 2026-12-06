"""Plan construction: root selection, closure, filters and validation against a current graph."""

from __future__ import annotations

import fnmatch
import hashlib
import json
from datetime import date
from typing import TYPE_CHECKING, Any

from bricksmith.errors import AuthorizationError, PlanError, StalePlanError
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
from bricksmith.tasks.declaration import DATA
from bricksmith.tasks.workflow import JOB_FIELDS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.graph import TaskGraph, TaskNode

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


def _slice_options(node: TaskNode, period: Period | None) -> dict[str, object]:
    """Return the write options: a period task replaces the rows whose period column holds its period end."""
    options = dict(node.metadata)
    declared = options.pop("period", None)
    if period is not None and isinstance(declared, dict):
        options["partitions"] = [{str(declared["column"]): period.key}]  # pyright: ignore[reportUnknownArgumentType]
    return options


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
) -> PlanEntry:
    physical = {o.name: o.physical for o in graph.outputs}
    reads = {
        _binding(e.reference, e.kind, e.target, physical, bound)
        for e in graph.edges
        if e.consumer == node.id and e.target is not None
    }
    operations = declared_operations(node)
    options = _slice_options(node, period)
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
    fallback: Mapping[str, str] | None = None,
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
    An incomplete closure is an error issue unless ``partial`` downgrades it to a warning. The plan is
    always returned, never raised for project findings; ``plan.errors`` tells whether it can be applied.

    ``fallback`` maps a logical output to the read level (``graph.read_levels``) its data reads bind to,
    as :func:`bricksmith.plan.fallback.resolve_read_fallback` chose it; ``""`` records that no level had
    it. A read bound to a level satisfies the closure for its producer. Writes never fall back: a
    fallback for an output whose producer runs in the plan is an error.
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
        **_reference(graph, period, today, exact=period_exact),
        fallback=tuple(sorted((fallback or {}).items())),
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
    entries: list[PlanEntry] = []
    for task_id in graph.order():
        if task_id not in selected:
            continue
        node = graph.task(task_id)
        by = "root" if task_id in root_ids else ("upstream" if task_id in upstream_of_roots else "downstream")
        resolved = _resolved_period(node, selection)
        action, reason = _action(node, is_root=task_id in root_ids, selection=selection, period=resolved)
        entries.append(_entry(graph, node, action, reason, by, issues=issues, period=resolved, bound=bound))
    issues.extend(_produced_fallback(graph, entries, selection.fallback))
    issues.extend(_closure_issues(entries, WARNING if partial else ERROR, _covered(graph, bound)))
    return Plan(selection, fingerprint, tuple(entries), tuple(issues))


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
    running = {e.task_id for e in entries if e.action == RUN}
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
    if node.id in selection.done:
        return SKIP, "done in a previous run"
    if node.static and not is_root and not selection.include_static:
        return SKIP, "static output; not recomputed"
    if node.kind in JOB_FIELDS:
        return SKIP, f"{node.kind} workflow task; runs only in a deployed job"
    if period and selection.period_exact and period.key != selection.period:
        return SKIP, f"no {period.type} period ends on {selection.period}"
    return RUN, "selected"


def _closure_issues(entries: list[PlanEntry], severity: str, covered: Mapping[str, set[str]]) -> list[Issue]:
    planned = {e.task_id: e for e in entries}
    issues: list[Issue] = []
    for item in entries:
        if item.action != RUN:
            continue
        for producer in item.depends_on:
            if producer in covered.get(item.task_id, ()):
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


def plan_again(plan: Plan, graph: TaskGraph) -> Plan:
    """Rebuild a plan from ``graph`` with the selection recorded in ``plan``."""
    s = plan.selection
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
        fallback=dict(s.fallback),
    )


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
