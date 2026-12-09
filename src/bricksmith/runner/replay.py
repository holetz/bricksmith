"""Failed-subgraph replay: derive a new plan from a plan and the report of its run."""

from __future__ import annotations

import glob
from datetime import date
from typing import TYPE_CHECKING

from bricksmith.errors import PlanError
from bricksmith.plan.build import build_batch_plan, build_plan
from bricksmith.runner.report import BLOCKED, FAILED, NOT_RUN, SUCCEEDED

if TYPE_CHECKING:
    from bricksmith.graph.model import TaskGraph
    from bricksmith.plan.model import Plan
    from bricksmith.runner.report import RunReport


def replay_plan(plan: Plan, report: RunReport, graph: TaskGraph) -> Plan:
    """Plan only the work a run left undone.

    Roots are the failed, blocked and not-run tasks of ``report``; tasks that succeeded are marked
    done (listed as skipped, so their dependents are satisfied); the filters, static handling,
    direction, read fallback, segments and periods of the original selection are kept: a dated plan replays the
    same reference date (or ``today``), and a batch plan replays its period ends, where a period that
    succeeded (``task_id@period``) is done and only the undone periods run. The result is a fresh plan: it needs its own
    review and its own authorizations.
    """
    if report.plan_fingerprint != plan.fingerprint:
        msg = "the report belongs to a different plan; replay needs the plan that produced it"
        raise PlanError(msg)
    redo = report.ids(FAILED, BLOCKED, NOT_RUN)
    if not redo:
        msg = "nothing to replay: the run left no failed, blocked or not-run task"
        raise PlanError(msg)
    s = plan.selection
    options = {
        "roots": tuple(dict.fromkeys(glob.escape(item.partition("@")[0]) for item in redo)),
        "include": s.include,
        "exclude": s.exclude,
        "upstream": s.upstream,
        "downstream": False,
        "include_static": s.include_static,
        "partial": s.partial,
        "done": (*s.done, *report.ids(SUCCEEDED)),
        "present": s.present,
        "fallback": dict(s.fallback),
        "segments": dict(s.segments),
    }
    if s.batch:
        return build_batch_plan(graph, [date.fromisoformat(end) for end in s.batch], **options)
    return build_plan(
        graph,
        period=date.fromisoformat(s.period) if s.period else None,
        period_exact=s.period_exact,
        today=date.fromisoformat(s.today) if s.today else None,
        **options,
    )
