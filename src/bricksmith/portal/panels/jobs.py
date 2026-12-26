"""The ``jobs`` panel: the bundle's Databricks jobs, their recent runs, the last day's failures and the next schedules.

Reads go through :class:`bricksmith.portal.jobsource.JobsSource` with the portal's one explicit profile (``[portal]
profile`` or ``--profile``); without a profile, or without ``databricks-sdk`` (the ``portal`` extra), the panel is
``unknown`` with the reason. The summary is ``attention`` while a run ended in failure in the last 24 hours (each one
an inbox item), ``running`` while a job's latest run is running, ``unknown`` when not every run of those hours was read
(one inbox item says so), else ``ok``.

Reads: ``jobs``, ``job`` (``?job_id=``: who one job of the bundle runs as), ``runs`` and ``diagnose`` (``?run_id=``:
the failed tasks of a run of the bundle and the cleaned end of each traceback, the summary ``bricksmith ops diagnose
--run-id`` prints).

Two writes, at role ``operator`` and refused by a read-only portal: ``run-now`` (``{"job_id": n}``) starts one of the
bundle's jobs and ``repair`` (``{"run_id": n}``) re-runs the failed tasks of one of their failed runs. Neither waits for
the run; each answers the run (or repair) id with the equivalent ``databricks jobs`` command, which the screen shows in
its confirmation before it posts.
"""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.errors import ValidationError
from bricksmith.ops.runs import diagnose_run
from bricksmith.portal.config import shown_profile
from bricksmith.portal.jobsource import JobsSource, bundle_name, job_link
from bricksmith.portal.panel import NOT_READ, Action, InboxItem, Panel, Summary
from bricksmith.portal.reasons import short_reason

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read

type Factory = Callable[[str], Any]

#: What the panel says when the read does not cover the window.
PARTIAL = "not every run of the last 24 h was read"
#: What a count of no failure does not cover.
REPAIRED = "an older run repaired later is not covered"


def workspace_for(profile: str) -> Any:  # noqa: ANN401 - a WorkspaceClient
    """Build a workspace client for one explicit profile (the ``portal`` extra)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - the SDK only where used
    from bricksmith.context import ExecutionContext  # noqa: PLC0415

    return Clients(ExecutionContext("portal", profile=profile)).workspace()


class Jobs(Panel):
    """The bundle's jobs and runs from the Jobs API."""

    id = "jobs"
    title = "Jobs"
    section = "engineering"
    order = 30
    icon = "jobs"
    screen = Path(__file__).parent.parent / "static" / "screens" / "jobs.js"
    source = "Databricks Jobs API"
    cli = "databricks jobs list-runs --output json"

    def __init__(self, factory: Factory = workspace_for, *, sdk: bool | None = None) -> None:
        """Keep how a workspace client is built for a profile; ``sdk`` overrides the installed-SDK check (tests)."""
        self.factory = factory
        self._sdk = sdk
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    def available(self, ctx: PortalContext) -> str | None:
        """Need a profile and the SDK."""
        if not ctx.config.profile:
            return "no Databricks profile: set [portal] profile in bricksmith.toml or pass --profile"
        sdk = self._sdk if self._sdk is not None else importlib.util.find_spec("databricks.sdk") is not None
        if not sdk:
            return "databricks-sdk is not installed: pip install 'bricksmith[portal]'"
        return None

    def jobs_source(self, ctx: PortalContext) -> JobsSource:
        """Return the source for the context's profile and the project's bundle (one client per profile)."""
        profile = str(ctx.config.profile)
        with self._lock:
            if profile not in self._clients:
                self._clients[profile] = self.factory(profile)
            client = self._clients[profile]
        return JobsSource(client, profile=profile, bundle=bundle_name(ctx.project))

    def describe(self, ctx: PortalContext) -> dict[str, Any]:
        """Add the profile to the equivalent command."""
        found = super().describe(ctx)
        found["cli"] = f"{found['cli']} --profile {shown_profile(ctx.config) or '<profile>'}"
        return found

    def _read(self, ctx: PortalContext) -> dict[str, Any]:
        """Read the jobs, and keep the answer for Home; a source that cannot be built is a read that failed."""
        return ctx.answers.run(self.id, ctx.identity, lambda: self.jobs_source(ctx).jobs())

    def summary(self, ctx: PortalContext) -> Summary:
        """``attention`` with the failures of the last 24 hours, ``running`` while a job runs, else ``ok``.

        When the runs of those hours were not all read, a count is a floor and no failure read is ``unknown``.
        """
        found = self._read(ctx)
        failures, running, count = len(found["failures"]), found["running"], len(found["jobs"])
        jobs = f"the first {count} jobs" if found["capped"] else f"{count} jobs"
        scope = f"bundle {found['bundle']}" if found["bundle"] else "all visible jobs"
        partial = found["partial"]
        if failures:
            count = f"{'at least ' if partial else ''}{failures} failed run{'s' if failures != 1 else ''}"
            return Summary(
                "attention", failures, f"{count} in the last 24 h · {jobs} ({scope})", self.source, partial=partial
            )
        if running:
            count = f"{'at least ' if found['capped'] else ''}{running} running"
            text = f"{count} · {jobs} ({scope}){f' · {PARTIAL}' if partial else ''}"
            return Summary("running", 0, text, self.source, partial=partial)
        if partial:
            return Summary("unknown", 0, f"{jobs}, {PARTIAL} ({scope})", self.source, partial=True)
        return Summary("ok", 0, f"{jobs}, no failure in the last 24 h ({scope}); {REPAIRED}", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """One item per run that failed in the last 24 hours, and one when not every run of those hours was read."""
        found = self._read(ctx)
        items = [
            InboxItem(
                "jobs",
                f"run-{f['run_id']}",
                f"{f['job_name']} failed",
                "attention",
                job_link(f["job_id"]),
                f["ended"] or f["started"],
                "failed-run",
                "operator",
                {"label": "Repair", "write": "repair", "body": {"run_id": f["run_id"]}},
            )
            for f in found["failures"]
        ]
        if found["partial"]:
            items.append(InboxItem("jobs", "unread-runs", f"Jobs: {PARTIAL}", "unknown", "#/jobs", "", NOT_READ))
        return items

    def reads(self) -> Mapping[str, Read]:
        """``jobs`` (every job), ``job`` (one job's run-as), ``runs`` (its recent runs) and ``diagnose`` (one run)."""
        return {"jobs": self.read_jobs, "job": self.read_job, "runs": self.read_runs, "diagnose": self.read_diagnose}

    def writes(self) -> Mapping[str, Action]:
        """Return ``run-now`` and ``repair``, both at role ``operator``."""
        return {"run-now": Action(self.run_now), "repair": Action(self.repair)}

    def run_now(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Start ``job_id`` now when it is one of the bundle's jobs."""
        job_id = _number(body.get("job_id"), "job_id")
        source = self.jobs_source(ctx)
        if job_id not in {j["job_id"] for j in source.jobs()["jobs"]}:
            raise Refused(404, f"job {job_id} is not one of this bundle's jobs")
        return source.run_now(job_id)

    def repair(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Re-run the failed tasks of ``run_id`` when it is a failed run of one of the bundle's jobs."""
        run_id = _number(body.get("run_id"), "run_id")
        source = self.jobs_source(ctx)
        found = source.jobs()
        runs = {r["run_id"]: r for r in [*found["failures"], *(r for j in found["jobs"] for r in j["runs"])]}
        if run_id not in runs:
            raise Refused(404, f"run {run_id} is not a recent run of this bundle's jobs")
        if runs[run_id]["state"] != "failed":
            raise Refused(409, f"run {run_id} did not fail ({runs[run_id]['state']}): nothing to repair")
        return source.repair(run_id)

    def read_jobs(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the jobs, their runs, schedules and the 24-hour failures."""
        return {key: value for key, value in self._read(ctx).items() if key != "recent"}  # Home's part

    def read_job(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return who ``?job_id=`` runs as, from one ``jobs.get``; a job outside the bundle is not answered."""
        job_id = _number(query.get("job_id"), "job_id")
        source = self.jobs_source(ctx)
        try:
            run_as = source.run_as(job_id)
        except Exception as error:  # noqa: BLE001 - a refusal by permission is the usual one: the screen says which
            raise Refused(503, short_reason(error)) from None
        if run_as is None:
            raise Refused(404, f"job {job_id} is not one of this bundle's jobs")
        return {"job_id": job_id, "run_as": run_as}

    def read_diagnose(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the failed tasks and the end of each traceback of ``?run_id=`` (a run of one of the bundle's jobs)."""
        run_id = _number(query.get("run_id"), "run_id")
        source = self.jobs_source(ctx)
        job_ids = {j["job_id"] for j in source.jobs()["jobs"]}
        try:
            return diagnose_run(source.workspace, run_id, job_ids=job_ids, quote_errors=False).to_dict()
        except ValidationError:  # its text can quote the platform's answer
            raise Refused(404, f"run {run_id} could not be read, or is not a run of this bundle's jobs") from None

    def read_runs(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the recent runs of ``?job_id=``."""
        job_id = _number(query.get("job_id"), "job_id")
        return {"job_id": job_id, "runs": self.jobs_source(ctx).runs(job_id)}


def _number(value: object, what: str) -> int:
    """Return ``value`` as a positive id, or refuse the request with 400."""
    text = str(value if value is not None else "").strip()
    if not text.isdigit() or int(text) <= 0:
        raise Refused(400, f"{what} must be a positive number")
    return int(text)


PANEL = Jobs()
