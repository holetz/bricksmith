"""The ``costs`` panel (engineering): DBU spend and list-price money of the project's jobs, wasted runs and the budget.

Reads go through :class:`bricksmith.portal.costs.CostSource` over the billing system tables, on the portal's one
explicit profile and the configured SQL warehouse (``[portal] warehouse`` or ``--warehouse``); without a profile, a
warehouse or ``databricks-sdk`` (the ``portal`` extra) the panel is ``unknown`` with the reason. The project's jobs
are the bundle's (``bundle.name`` of ``databricks.yml``, capped like the Jobs screen); the budget is the
``max_monthly_dbus`` and ``max_monthly_cost`` of ``[ops.budgets]``.

Every statement is cancelled after :data:`STATEMENT_TIMEOUT` seconds and the panel is ``unknown`` with a short reason
instead of keeping the warehouse busy.

A read costs warehouse time, so an overview is kept for :data:`CACHE_SECONDS` per profile, warehouse, project and
window: the tray's polling and the screen share it, and the screen's refresh button reads past it (``?fresh=1``). The
summary is ``attention`` while month-to-date is over a declared budget or its forecast exceeds one (one inbox item),
else ``ok``. It is ``partial`` while a declared budget cannot be measured.
"""

from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.ops.budgets import load_ops_config
from bricksmith.portal.config import shown_profile, wrong_profile
from bricksmith.portal.costs import DEFAULT_DAYS, MAX_DAYS, CostSource
from bricksmith.portal.jobsource import JOB_CAP, bundle_name
from bricksmith.portal.panel import InboxItem, Panel, Partial, Summary, WrongSetting
from bricksmith.portal.panels.jobs import workspace_for

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read

type Factory = Callable[[str], Any]

#: How long an overview is reused before the warehouse is asked again.
CACHE_SECONDS = 300
#: How long one billing statement may run before it is cancelled, in seconds.
STATEMENT_TIMEOUT = 120


def _bounded_runner(client: Any, warehouse: str) -> SqlRunner:  # noqa: ANN401 - a WorkspaceClient or a fake
    """Return a SQL runner that cancels a statement after :data:`STATEMENT_TIMEOUT` seconds."""
    return SqlRunner(client, warehouse, timeout_seconds=STATEMENT_TIMEOUT)


def _days(query: Mapping[str, str]) -> int:
    text = str(query.get("days", DEFAULT_DAYS)).strip()
    return max(1, min(int(text), MAX_DAYS)) if text.isdigit() else DEFAULT_DAYS


def project_jobs(workspace: Any, bundle: str | None) -> list[tuple[int, str]]:  # noqa: ANN401 - a WorkspaceClient or a fake
    """Return the ``(job_id, name)`` of the bundle's jobs (every visible job without a bundle name).

    At most ``JOB_CAP + 1`` are returned: the extra one tells the caller there are more than the cap.
    """
    found: list[tuple[int, str]] = []
    for job in workspace.jobs.list(expand_tasks=False) or []:
        settings = getattr(job, "settings", None)
        deployment = getattr(settings, "deployment", None)
        path = str(getattr(deployment, "metadata_file_path", "") or "")
        job_id = getattr(job, "job_id", None)
        if not isinstance(job_id, int) or (bundle and f"/.bundle/{bundle}/" not in path):
            continue
        found.append((job_id, str(getattr(settings, "name", "") or job_id)))
        if len(found) > JOB_CAP:
            break
    return found


class Costs(Panel):
    """Spend, top consumers, wasted runs and the budget of the project's jobs."""

    id = "costs"
    title = "Costs"
    section = "engineering"
    order = 50
    icon = "money"
    screen = Path(__file__).parent.parent / "static" / "screens" / "costs.js"
    source = "Databricks billing system tables"
    cli = "databricks api post /api/2.0/sql/statements --json @costs.json"

    def __init__(
        self,
        factory: Factory = workspace_for,
        *,
        sdk: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], Any] | None = None,
        runner: Callable[[Any, str], Any] = _bounded_runner,
    ) -> None:
        """Keep how a client and a SQL runner are built; ``sdk``, ``clock`` and ``now`` are the tests' overrides."""
        self.factory, self._sdk, self._clock, self._now, self._runner = factory, sdk, clock, now, runner
        self._clients: dict[str, Any] = {}
        self._sources: dict[tuple[str, str], CostSource] = {}
        self._cache: dict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def available(self, ctx: PortalContext) -> str | None:
        """Need a profile, a warehouse and the SDK; a wrong budget or profile is said before what is missing."""
        try:
            load_ops_config(ctx.project)
        except BricksmithError as error:
            return WrongSetting(error)
        if not ctx.config.profile:
            return "no Databricks profile: set [portal] profile in bricksmith.toml or pass --profile"
        if not ctx.config.warehouse:
            return (
                wrong_profile(ctx.config)
                or "no SQL warehouse: set [portal] warehouse in bricksmith.toml or pass --warehouse"
            )
        sdk = self._sdk if self._sdk is not None else importlib.util.find_spec("databricks.sdk") is not None
        if not sdk:
            return "databricks-sdk is not installed: pip install 'bricksmith[portal]'"
        return None

    def describe(self, ctx: PortalContext) -> dict[str, Any]:
        """Add the profile to the equivalent command."""
        found = super().describe(ctx)
        found["cli"] = f"{found['cli']} --profile {shown_profile(ctx.config) or '<profile>'}"
        return found

    def overview(self, ctx: PortalContext, days: int = DEFAULT_DAYS, *, fresh: bool = False) -> dict[str, Any]:
        """Return the overview of the last ``days`` days, from the cache while it is younger than the cache window."""
        profile, warehouse = str(ctx.config.profile), str(ctx.config.warehouse)
        key = (profile, warehouse, str(ctx.project), days)
        with self._lock:
            kept = self._cache.get(key)
            age = self._clock() - kept[0] if kept else CACHE_SECONDS
            if kept and not fresh and age < CACHE_SECONDS:
                return {**kept[1], "cached": True, "cache_age_seconds": int(age), "cache_seconds": CACHE_SECONDS}
            if profile not in self._clients:
                self._clients[profile] = self.factory(profile)
            client = self._clients[profile]
            if (profile, warehouse) not in self._sources:
                runner = self._runner(client, warehouse)
                self._sources[profile, warehouse] = CostSource(
                    runner, warehouse=warehouse, budgets=load_ops_config(ctx.project).budgets, now=self._now
                )
            source = self._sources[profile, warehouse]
            source.budgets = load_ops_config(ctx.project).budgets
            bundle = bundle_name(ctx.project)
            listed = project_jobs(client, bundle)
            jobs, capped = listed[:JOB_CAP], len(listed) > JOB_CAP
            found = source.overview([job_id for job_id, _ in jobs], days, capped=capped)
            found.update({
                "profile": profile, "bundle": bundle, "capped": capped, "cap": JOB_CAP,
                "job_ids": [str(job_id) for job_id, _ in jobs],
                "cached": False, "cache_age_seconds": 0, "cache_seconds": CACHE_SECONDS,
            })  # fmt: skip
            self._cache[key] = (self._clock(), found)
            return found

    def stored(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the DBU per job of the last answer kept for the default window, however old, and read nothing.

        For a screen that shows spend beside its own figures: it never starts a billing statement. The answer is a
        :class:`~bricksmith.portal.panel.Partial` so the read cache never holds it over a newer one.
        """
        key = (str(ctx.config.profile), str(ctx.config.warehouse), str(ctx.project), DEFAULT_DAYS)
        kept = self._cache.get(key)  # without the lock, which an overview holds while its statements run
        if kept is None:
            return Partial(stored=False)
        found = kept[1]
        return Partial(
            stored=True, days=found["days"], generated=found["generated"], job_ids=found["job_ids"],
            usage=found["usage"],
        )  # fmt: skip

    def summary(self, ctx: PortalContext) -> Summary:
        """``attention`` while the month is over a declared budget or forecast to exceed it.

        Else ``unknown`` while a declared budget cannot be read as within its limit, because jobs or money are left
        out or nothing has a price, and ``ok`` otherwise. A total that leaves something out says ``at least``. While a
        declared budget cannot be measured, what waits is a floor (``partial``).
        """
        found = self.overview(ctx)
        if not found["jobs"]:
            limits = load_ops_config(ctx.project).budgets
            declared = limits.max_monthly_dbus is not None or limits.max_monthly_cost is not None
            text = "no job of this project was found, so no spend or budget was read"
            return Summary("ok", 0, text, self.source, partial=declared)
        budget = found["budget"]
        spent, partial = _spent(found), _unmeasured(found)
        if budget["state"] in ("over", "forecast"):
            return Summary("attention", 1, f"{budget['alerts'][0]} ({spent})", self.source, partial=partial)
        if "cost" in budget["limits"] and not found["money_measured"]:
            state, declared = "unknown", _unmeasured_money(found)
        elif budget["state"] == "partial":
            why = f"only {found['cap']} jobs are read" if found["capped"] else "some usage is not in the money"
            state, declared = "unknown", f"budget not known: {why}"
        else:
            state, declared = "ok", "within budget" if budget["state"] == "ok" else "no budget declared"
        wasted = _failed_runs(found)
        text = f"{spent} in the last {found['days']} days, {declared}{wasted}"
        return Summary(state, 0, text, self.source, partial=partial)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """One item while the budget is over or forecast to be."""
        budget = self.overview(ctx)["budget"]
        if budget["state"] not in ("over", "forecast"):
            return []
        state = "critical" if budget["state"] == "over" else "attention"
        return [InboxItem("costs", f"budget-{budget['month']}", budget["alerts"][0], state, "#/costs", "", "budget")]

    def reads(self) -> Mapping[str, Read]:
        """``overview`` (``?days=`` up to 92, ``?fresh=1`` or "Read again" to read past the cache) and ``stored``."""
        return {"overview": self.read_overview, "stored": self.stored}

    def read_overview(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the overview of the window the query names."""
        asked = str(query.get("fresh", "")).strip() in ("1", "true") or bool(ctx.extras.get("fresh"))
        return self.overview(ctx, _days(query), fresh=asked)


def _floor(cut: bool) -> str:  # noqa: FBT001 - a one-word prefix
    return "at least " if cut else ""


def _money_cut(found: Mapping[str, Any]) -> bool:
    """Tell whether usage is left out of the money figures: no list price, or another currency."""
    return not found["priced"] or bool(found["other_currencies"])


def _amount(cost: float, price: str, currencies: list[str], currency: str, *, floor: bool = False) -> str:
    """Word a money figure of :func:`bricksmith.portal.costs.price_of`, as the screen words it."""
    if price == "none":
        return f"priced in {', '.join(currencies)}" if currencies else "no list price"
    return f"{_floor(floor or price == 'part')}{cost:,.2f} {currency}"


def _unmeasured(found: Mapping[str, Any]) -> bool:
    """Tell whether a declared limit cannot be measured: only part of its spend is known, or none of it is priced."""
    limits = found["budget"]["limits"]
    return any(limit["state"] == "partial" for limit in limits.values()) or (
        "cost" in limits and not found["money_measured"]
    )


def _unmeasured_money(found: Mapping[str, Any]) -> str:
    """Return what the summary says of the budget when no usage has a price; the DBU limit keeps its own answer."""
    priced = f"no list price in {found['currency']}" if found["currency"] else "no list price"
    money = f"money limit not measured: {priced if found['month_billed'] else 'no usage billed'}"
    dbus = found["budget"]["limits"].get("dbus")
    if dbus is None:
        return money
    known = "DBU within budget" if dbus["state"] == "ok" else f"DBU budget not known: only {found['cap']} jobs are read"
    return f"{known}, {money}"


def _failed_runs(found: Mapping[str, Any]) -> str:
    """Return what the summary says of the failed runs, with the screen's words for money that was not billed."""
    totals = found["totals"]
    failed = totals["failed_runs"]
    if not failed:
        return ""
    cut = found["capped"] or found["wasted_capped"]
    count = f" · {_floor(cut)}{failed} failed run{'' if failed == 1 else 's'}"
    billed = [run for run in found["wasted"] if run["dbus"]]
    if not billed:
        return f"{count}, none billed among those read" if found["wasted_capped"] else f"{count} not billed"
    money = _amount(
        totals["wasted_cost"], totals["wasted_price"], totals["wasted_currencies"], found["currency"],
        floor=cut or _money_cut(found),
    )  # fmt: skip
    unbilled = failed - len(billed)
    rest = f", {unbilled} failed run{'' if unbilled == 1 else 's'} not billed" if unbilled else ""
    return f"{count} wasted {money}{rest}"


def _spent(found: Mapping[str, Any]) -> str:
    totals, capped = found["totals"], found["capped"]
    cost = _amount(
        totals["cost"], totals["price"], totals["currencies"], found["currency"], floor=capped or _money_cut(found)
    )
    priced = f"{cost} at list price" if totals["price"] != "none" else cost
    money = f", {priced}" if totals["dbus"] else ""
    return f"{_floor(capped)}{totals['dbus']:,.1f} DBU{money}"


PANEL = Costs()
