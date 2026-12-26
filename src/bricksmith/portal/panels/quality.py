"""The ``quality`` panel (engineering): the project's declared quality dimensions, their evidence and the gaps.

The declaration is the ``[portal.quality]`` table (see :mod:`bricksmith.quality.dimensions`): a closed list of
dimensions, the evidence that serves each, optional per-dataset deadlines and the ledger file where outcomes are
recorded. The screen never runs a check; the one write, ``gap-spec``, captures a spec through the work source for one
gap, with text built on the server from the declaration.

Two information-quality measures sit beside the grid (see :mod:`bricksmith.quality.measures`): the first-published
against revised value per table and period, read from the ``revisions`` ledger, and each declared delivery's deadline,
delay and cause, read from the ``milestones`` entries file.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.errors import ConfigError
from bricksmith.portal.panel import Action, Panel, Summary, WrongSetting
from bricksmith.portal.shown import clean
from bricksmith.portal.work import days
from bricksmith.portal.work.forms import Forms
from bricksmith.quality import dimensions, measures

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read
    from bricksmith.portal.work.source import WorkSource
    from bricksmith.runner.milestones import MilestoneEntry

TABLE = "quality"


def _declaration(ctx: PortalContext) -> dimensions.Declaration | str:
    """Return the checked declaration, or the reason the panel cannot work in this project."""
    table = ctx.config.tables.get(TABLE)
    if table is None:
        return "no dimensions declared: add a [portal.quality] table with a dimensions list"
    try:
        declared, found = measures.parse(table), dimensions.parse(table)
        for key, ref in (
            ("ledger", found.ledger),
            ("revisions", declared.revisions),
            ("milestones", declared.milestones),
        ):
            path = _inside(ctx.project, ref)
            if ref and (path is None or path.is_dir()):
                return WrongSetting(f"[portal.quality]: {key} must be a file inside the project")
    except ConfigError as error:
        return WrongSetting(error)
    return found


def _inside(project: Path, ref: str) -> Path | None:
    """Return ``ref`` under the project, or ``None`` when it is blank or resolves outside it."""
    if not ref:
        return None
    root = project.resolve()
    path = (root / ref).resolve()
    return path if path.is_relative_to(root) else None


class Quality(Panel):
    """The quality dimensions of the project, with the evidence behind each and where it falls short."""

    id = "quality"
    title = "Quality"
    section = "engineering"
    order = 20
    icon = "shield"
    screen = Path(__file__).parent.parent / "static" / "screens" / "quality.js"
    source = (
        "[portal.quality] declaration in bricksmith.toml; outcomes from its ledger file and documents on disk; "
        "revision and milestone files for the measures"
    )
    cli = "bricksmith quality --help  (checks and regression gates; the dimension grid is declared in bricksmith.toml)"

    def __init__(
        self,
        work: Callable[[PortalContext], WorkSource] | None = None,
        today: Callable[[], dt.date] | None = None,
    ) -> None:
        """Use ``work`` and ``today`` (tests) or the project's work source and the current date."""
        self._work = work
        self._today = today
        self._forms = Forms()

    def work(self, ctx: PortalContext) -> WorkSource:
        """Return the work source of the project."""
        if self._work is not None:
            return self._work(ctx)
        from bricksmith.portal.work.factory import open_work_source  # noqa: PLC0415 - loaded where used

        return open_work_source(ctx.project)

    def available(self, ctx: PortalContext) -> str | None:
        """Return why there is no valid declaration, or ``None``."""
        found = _declaration(ctx)
        return found if isinstance(found, str) else None

    def _evaluate(self, ctx: PortalContext) -> tuple[dimensions.Declaration, list[dimensions.DimensionState], int]:
        """Return the declaration, every dimension's state and how many rows of the ledger could not be read."""
        found = _declaration(ctx)
        if isinstance(found, str):
            raise Refused(422, found)
        today = self._today() if self._today else days.today()
        probe = dimensions.ledger_probe(found, ctx.project)
        unread = bool(self._unreadable(ctx, found.ledger))

        def observe(item: dimensions.Evidence) -> dimensions.Observation | None:
            if unread and item.kind != dimensions.DOCUMENT:
                return dimensions.Observation(dimensions.UNREAD, source=found.ledger)
            return probe(item)

        return found, dimensions.evaluate(found, observe, today), 0 if unread else probe.unreadable

    def _measures(
        self, ctx: PortalContext
    ) -> tuple[measures.MeasuresDeclaration, measures.RevisionReport, list[measures.DeliveryState], str]:
        """Return the measure declaration, the revision report, every delivery's state and why none is measured.

        Without a milestones file read whole no outcome is known, so the last value is the reason and no state may be
        counted: an entry that could not be read may be the one that delivers, or the one that takes it back.
        """
        decl = measures.parse(ctx.config.tables.get(TABLE) or {})
        revisions_path = _inside(ctx.project, decl.revisions)
        report = measures.read_revisions(revisions_path) if revisions_path else measures.RevisionReport()
        if not decl.deliveries:
            return decl, report, [], ""
        milestones_path = _inside(ctx.project, decl.milestones)
        unmeasured = "" if decl.milestones else "no milestones file declared"
        if decl.milestones and (milestones_path is None or not milestones_path.is_file()):
            unmeasured = "the milestones file was not found"
        entries: list[MilestoneEntry] = []
        if milestones_path and not unmeasured:
            try:
                entries, bad = measures.milestone_entries(milestones_path)
            except ConfigError as error:
                unmeasured = str(error).replace(f"milestones file {milestones_path}", "the milestones file")
            else:
                rows = "entry" if bad == 1 else "entries"
                unmeasured = f"{bad} {rows} of the milestones file could not be read" if bad else ""
        today = self._today() if self._today else days.today()
        return decl, report, measures.deliveries(decl.deliveries, entries, today), unmeasured

    @staticmethod
    def _unreadable(ctx: PortalContext, ref: str) -> str:
        """Return why the declared file ``ref`` cannot be read, or an empty string (a file not there yet is empty)."""
        path = _inside(ctx.project, ref)
        return measures.unreadable(path) if path else ""

    def summary(self, ctx: PortalContext) -> Summary:
        """Critical when evidence fails; attention for stale, missing, overdue, uncovered or an uncaused delay.

        With none of those, ``unknown`` when a declared file, or a row of the outcomes ledger, could not be read. The
        summary is ``partial`` when a row of the ledger could not be read or some evidence reads ``unread``: a ledger
        that cannot be read at all marks it only when some evidence needs it, which a ``document`` does not. Deliveries
        nobody could measure are named; a project that declares no milestones file for them asked for no measure, so its
        state stays.
        """
        decl, rows, bad_rows = self._evaluate(ctx)
        measured, _report, delivered, unmeasured = self._measures(ctx)
        files = [("outcomes ledger", decl.ledger), ("revision ledger", measured.revisions)]
        unread = [f"the {what} {why}" for what, ref in files if (why := self._unreadable(ctx, ref))]
        if bad_rows:
            unread.append(f"{bad_rows} {'row' if bad_rows == 1 else 'rows'} of the outcomes ledger could not be read")
        failing = sum(e.state == dimensions.FAILING for r in rows for e in r.evidence)
        gaps = sum(len(r.gaps) for r in rows)
        uncovered = sum(r.state == dimensions.UNCOVERED for r in rows)
        proven = sum(r.state == dimensions.PROVEN for r in rows)
        uncaused = 0 if unmeasured else sum(d.uncaused for d in delivered)
        state = "critical" if failing else "attention" if gaps or uncovered or uncaused else "ok"
        if state == "ok" and (unread or (unmeasured and measured.milestones)):
            state = "unknown"
        unknown = sum(e.state == dimensions.UNREAD for r in rows for e in r.evidence)
        partial = bool(unknown or bad_rows)  # what was not read may hold a gap
        counts = [f"{gaps} evidence gaps"] if gaps or not partial else []
        counts += [f"{unknown} evidence not read"] if unknown else []
        known = f"{proven} of {len(rows)} dimensions proven"
        if unknown:  # the evidence that was not read may be a pass or a gap: a count is a floor and none is left out
            known = f"at least {known}" if proven else f"{len(rows)} dimensions"
        if partial and gaps:
            counts = [f"at least {counts[0]}", *counts[1:]]
        text = f"{known}: {', '.join([*counts, f'{uncovered} uncovered'])}"
        if unmeasured:
            text += f"; {len(delivered)} deliveries not measured: {unmeasured}"
        elif delivered:
            late = sum(d.state in {measures.LATE, measures.OVERDUE} for d in delivered)
            text += f"; {late} of {len(delivered)} deliveries late or overdue, {uncaused} without a cause"
        text += "".join(f"; {problem}" for problem in unread)
        return Summary(state, 0, text, self.source, partial=partial)  # partial: the outcomes ledger, not all read

    def reads(self) -> Mapping[str, Read]:
        """One read: ``grid``."""
        return {"grid": self.grid}

    def grid(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the dimensions with their evidence, the gaps, where the ledger is expected and both measures."""
        decl, rows, bad_rows = self._evaluate(ctx)
        measured, report, delivered, unmeasured = self._measures(ctx)
        blank = {"state": "unmeasured", "delay_days": 0, "uncaused": False} if unmeasured else {}
        gaps = [e.payload() for r in rows for e in r.gaps]
        found = {
            "dimensions": [r.payload() for r in rows],
            "gaps": gaps,
            "uncovered": [r.name for r in rows if r.state == dimensions.UNCOVERED],
            "ledger": decl.ledger,
            "ledger_unread": self._unreadable(ctx, decl.ledger),
            "ledger_rows_unread": bad_rows,
            "deadlines": {k: v.isoformat() for k, v in sorted(decl.deadlines.items())},
            "revisions": {
                **report.payload(),
                "ledger": measured.revisions,
                "unread": self._unreadable(ctx, measured.revisions),
            },
            "deliveries": {
                "items": [{**d.payload(), **blank} for d in delivered],
                "milestones": measured.milestones,
                "unmeasured": unmeasured,
            },
        }
        from bricksmith.portal.work.refusals import writes_off  # noqa: PLC0415 - loaded where used

        off = writes_off(ctx)
        # the grid shows what is declared: a secret pasted in it stays out
        return {**clean(found), **({"writes_off": off} if off else {})}

    def describe(self, ctx: PortalContext) -> dict[str, Any]:
        """Return the declaration; in a Databricks App this panel offers no write."""
        from bricksmith.portal.work.refusals import writes_off  # noqa: PLC0415 - loaded where used

        found = super().describe(ctx)
        if writes_off(ctx):
            found["writes"] = []
        return found

    def writes(self) -> Mapping[str, Action]:
        """``gap-spec`` needs an operator; a form sent twice is written once."""
        return {"gap-spec": Action(self._forms.keyed("gap-spec", self.gap_spec))}

    def gap_spec(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Capture a spec that closes one gap: an evidence ``id``, or a ``dimension`` with no evidence."""
        from bricksmith.portal.work.refusals import refuse_in_app, refuse_write  # noqa: PLC0415 - loaded where used

        refuse_in_app(ctx)
        if ctx.extras.get("read_only") or ctx.role == "viewer":
            raise Refused(403, "writes are unavailable here")
        evidence, dimension = body.get("evidence"), body.get("dimension")
        _decl, rows, _bad_rows = self._evaluate(ctx)
        if isinstance(evidence, str) and evidence:
            found = next(((r, e) for r in rows for e in r.evidence if clean(e.evidence.id) == clean(evidence)), None)
            if found is None or not found[1].gap:
                raise Refused(404, "no such gap")
            title, problem = dimensions.gap_text(found[0].name, found[1])
        elif isinstance(dimension, str) and dimension:
            row = next((r for r in rows if clean(r.name) == clean(dimension)), None)
            if row is None or row.state != dimensions.UNCOVERED:
                raise Refused(404, "no such gap")
            title, problem = dimensions.gap_text(row.name, None)
        else:
            raise Refused(422, "evidence or dimension is required")
        try:
            done = self.work(ctx).capture(clean(title), clean(problem))
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return {"ok": done.ok, "spec": done.spec_id}


PANEL = Quality()
