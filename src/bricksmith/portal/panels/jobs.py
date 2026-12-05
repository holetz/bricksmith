"""The ``jobs`` panel: the bundle's Databricks jobs, their recent runs, the last day's failures and the next schedules.

Reads go through :class:`bricksmith.portal.jobsource.JobsSource` with the portal's one explicit profile (``[portal]
profile`` or ``--profile``); without a profile, or without ``databricks-sdk`` (the ``portal`` extra), the panel is
``unknown`` with the reason. The summary is ``attention`` while a run failed in the last 24 hours (each one an inbox
item), ``running`` while a job's latest run is running, else ``ok``.
"""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.portal.jobsource import JobsSource, bundle_name
from bricksmith.portal.panel import InboxItem, Panel, Summary

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read

type Factory = Callable[[str], Any]


def workspace_for(profile: str) -> Any:  # noqa: ANN401 - a WorkspaceClient
    """Build a workspace client for one explicit profile (the ``portal`` extra)."""
    from bricksmith.clients import import_extra  # noqa: PLC0415 - the SDK only where used

    return import_extra("databricks.sdk", "portal").WorkspaceClient(profile=profile)


class Jobs(Panel):
    """The bundle's jobs and runs from the Jobs API."""

    id = "jobs"
    title = "Jobs"
    section = "engineering"
    order = 10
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
        found["cli"] = f"{found['cli']} --profile {ctx.config.profile or '<profile>'}"
        return found

    def summary(self, ctx: PortalContext) -> Summary:
        """``attention`` with the failures of the last 24 hours, ``running`` while a job runs, else ``ok``."""
        found = self.jobs_source(ctx).jobs()
        failures, running, count = len(found["failures"]), found["running"], len(found["jobs"])
        scope = f"bundle {found['bundle']}" if found["bundle"] else "all visible jobs"
        if failures:
            text = f"{failures} failed run{'s' if failures != 1 else ''} in the last 24 h · {count} jobs ({scope})"
            return Summary("attention", failures, text, self.source)
        if running:
            return Summary("running", 0, f"{running} running · {count} jobs ({scope})", self.source)
        return Summary("ok", 0, f"{count} jobs, no failure in the last 24 h ({scope})", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """One item per run that failed in the last 24 hours."""
        return [
            InboxItem(
                "jobs",
                f"run-{f['run_id']}",
                f"{f['job_name']} failed",
                "attention",
                "#/jobs",
                f["started"],
                "failed-run",
            )
            for f in self.jobs_source(ctx).jobs()["failures"]
        ]

    def reads(self) -> Mapping[str, Read]:
        """``jobs`` (every job with runs, schedules and failures) and ``runs`` (one job's recent runs)."""
        return {"jobs": self.read_jobs, "runs": self.read_runs}

    def read_jobs(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the jobs, their runs, schedules and the 24-hour failures."""
        return self.jobs_source(ctx).jobs()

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
