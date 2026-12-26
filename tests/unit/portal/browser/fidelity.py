"""Every built-in panel filled with invented data under long names, and the layout checks its screens are held to.

The harness serves the real portal over the fakes the panels' own tests use, with the display names stretched to
:data:`TITLE` characters at the source, so nothing is rewritten in the browser. :data:`ROUTES` holds each address a
person reaches: every navigation entry, and the views that open from it. The checks run inside the page and return what
they found as text; an empty list is a pass.
"""

# ruff: noqa: E501 - the embedded JavaScript keeps its own line lengths

from __future__ import annotations

import datetime as dt
import json
import socket
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import uvicorn

from bricksmith.app.access import Access
from bricksmith.mlops.store import ModelStore
from bricksmith.monitor.operations import Response
from bricksmith.monitor.stability.ops import Behind
from bricksmith.portal import jobsource, monitoring
from bricksmith.portal.assistant import Assistant, ConversationStore, Limits
from bricksmith.portal.bi.semantic import Model
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panels.bi import BI
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.panels.models import Models
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.panels.runs import TRACES, Runs
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work import (
    Deliveries,
    Delivery,
    Epic,
    Schedule,
    ScheduleNode,
    SpecDetail,
    SpecSummary,
    WorkError,
)
from tests.unit.app.browser.harness import FakeModel, FakeSettings, FakeStability, Probe
from tests.unit.portal.browser.a11y import CONTRAST
from tests.unit.portal.browser.assistant_harness import PROVIDERS, Fake
from tests.unit.portal.browser.harness import TOKEN, Harness, Point
from tests.unit.portal.browser.test_costs import NOW as COSTS_NOW
from tests.unit.portal.browser.test_quality import ENTRY, REVISIONS
from tests.unit.portal.browser.test_quality import TABLE as QUALITY
from tests.unit.portal.browser.test_sessions import SeedSessions
from tests.unit.portal.test_portal_bi import SEMANTIC, FakeProvider
from tests.unit.portal.test_portal_bi_dashboards import Fake as FakeWorkspace
from tests.unit.portal.test_portal_costs import DAILY, FAILED, FakeSql
from tests.unit.portal.test_portal_costs_panel import _job as cost_job
from tests.unit.portal.test_portal_genie import FakeApi
from tests.unit.portal.test_portal_genie import FakeWork as Captures
from tests.unit.portal.test_portal_jobsource import NOW as JOBS_NOW
from tests.unit.portal.test_portal_jobsource import Jobs as FakeJobs
from tests.unit.portal.test_portal_jobsource import run
from tests.unit.portal.test_portal_models import CHURN, SCOPE, FakeClient, fake_client
from tests.unit.portal.test_portal_portfolio import NODES
from tests.unit.portal.test_portal_runplan import log_run, plan_of, two_workers, write_tasks
from tests.unit.portal.test_portal_runs import START, TRACE, write_log
from tests.unit.portal.test_portal_tasks import FakeWork

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

#: How long a title is, and the project's name (its directory): the lengths the epic promises to hold.
TITLE, PROJECT = 120, "seed-bank-germination-registry"
_WORDS = "with the drying room log and the viability counts of every accession kept in the northern vault since spring"


def stretch(name: str, *, glue: str = " ") -> str:
    """Return ``name`` followed by filler words up to :data:`TITLE` characters; ``glue`` joins an identifier's."""
    long = f"{name} {_WORDS} {_WORDS}".replace(" ", glue)[:TITLE]
    return long if long[-1].isalnum() else long[:-1] + "x"


LONG_DATASET = stretch("seed_lots", glue="_")
LONG_MODEL = f"{SCOPE}.{stretch('vigour', glue='_')}"

#: The routes of each panel: the navigation's own entries and the views a person opens from them.
ROUTES: dict[str, tuple[str, ...]] = {
    "home": ("",),
    "portfolio": ("", "gantt"),
    "tasks": ("", "new", "spec:11", "spec:12", "epics", "epic:10", "decide"),
    "sessions": ("",),
    "stability": (
        "", "~alerts", *(f"orders~{tab}" for tab in ("series", "alerts", "runs", "marks", "settings")), f"{LONG_DATASET}~series",
    ),
    "quality": ("",),
    "jobs": ("",),
    "runs": ("", "w1"),
    "costs": ("",),
    "bi": ("", "models"),
    "genie": ("", "conversations"),
    "models": ("",),
    "model-monitoring": ("", "~alerts", *(f"churn~{tab}" for tab in ("series", "alerts", "runs", "settings", "replay"))),
    "help": ("",),
    "settings": ("",),
    "states": ("",),
    "about": ("",),
}  # fmt: skip


def address(panel: str, view: str) -> str:
    """Return the hash route of one view."""
    return f"#/{panel}/{view}" if view else f"#/{panel}"


def _long(row: SpecSummary) -> SpecSummary:
    return replace(row, title=stretch(row.title))


class LongWork(FakeWork):
    """The tasks' work source under long titles, with the portfolio's schedule over the same specs."""

    def __init__(self) -> None:
        """Stretch every title and give the epic a tag, an owner and an unreadable neighbour."""
        super().__init__()
        self.rows = [_long(r) for r in self.rows]
        self.rows.append(SpecSummary(
            "20", stretch("Herbarium labels"), stage="designed", is_epic=True, rank=7, owner="bartholomew-evergreen",
            team="herbarium-and-living-collections",
        ))  # fmt: skip

    def epic(self, spec_id: str) -> Epic:
        """Return the epic with long members and waves; the second one cannot be read."""
        if spec_id == "20":
            code = "sp-broken"
            raise WorkError(code, "cannot read this epic")
        found = super().epic(spec_id)
        members = tuple(replace(m, title=stretch(m.title)) for m in found.members)
        summary = replace(found.summary, owner="wilhelmina-thornberry", team="germination-laboratory")
        return replace(found, summary=summary, groups=tuple(stretch(g) for g in found.groups), members=members)

    def deliveries(self, since: str) -> Deliveries:
        """Return a cut read of the deliveries, long enough for a median."""
        return Deliveries(tuple(Delivery(str(n), since, since) for n in range(100, 1340)), untold=3, cut=True)

    def spec(self, spec_id: str) -> SpecDetail:
        """Return the spec with a long task."""
        found = super().spec(spec_id)
        return replace(found, tasks=tuple(replace(t, text=stretch(t.text)) for t in found.tasks))

    def schedule(self) -> Schedule:
        """Return every state of a bar, one of them late."""
        nodes = tuple(replace(n, title=stretch(n.title)) for n in NODES)
        nodes = (*nodes, ScheduleNode("10", target="2026-04-01", title=stretch("Portal epic")))
        return Schedule(nodes=nodes, critical_path=("11", "13"))


class LongStability(FakeStability):
    """The stability monitor with one dataset under a long name and one long alert."""

    def __init__(self) -> None:
        """Add the dataset and the alert."""
        super().__init__(Probe(0.0))
        self._status.append(
            {**self._status[1], "dataset": LONG_DATASET, "status": "yellow", "yellow": 1, "open_alerts": 1}
        )
        self.judge(1, domain=stretch("Living collections"))
        self.judge(0, open_alerts=3)  # the status rows count what the queue lists, as the real tables do
        self.add_alert("orders", "orders|country|psi|long", column="country", metric="psi", message=stretch("country"))
        self.add_alert(
            LONG_DATASET, "seed|vigour|psi|2026-01", column="vigour", metric="psi", message=stretch("vigour")
        )
        self.answered = Response(alerts=12, days=3, undated=41)
        self.late = Behind(3, ({"name": "orders", "periods": 1}, {"name": LONG_DATASET, "periods": 2}), 2, 14, 6)


class LongApi(FakeApi):
    """The Genie API with long names, questions and answers."""

    def spaces(self) -> list[Any]:
        """One space."""
        return [replace(s, title=stretch(s.title), description=stretch("Counts")) for s in super().spaces()]

    def conversations(self, space: str, limit: int) -> list[Any]:
        """One conversation."""
        return [replace(c, title=stretch(c.title)) for c in super().conversations(space, limit)]

    def messages(self, space: str, conversation: str) -> list[Any]:
        """Three messages, the questions long."""
        return [replace(m, question=stretch(m.question)) for m in super().messages(space, conversation)]


class LongSql(FakeSql):
    """The billing tables with long job names."""

    def run(self, statement: str, params: dict[str, object] | None = None) -> list[dict[str, Any]]:
        """Answer as the fake does, the names stretched."""
        rows = super().run(statement, params)
        return [{**r, "name": stretch(r["name"], glue="_")} if "name" in r else r for r in rows]


class LongSessions(SeedSessions):
    """The invented sessions under long titles."""

    def reads(self) -> dict[str, Any]:
        """One read, ``list``."""
        found = super().reads()["list"]

        def longer(ctx: object, query: Any) -> dict[str, Any]:  # noqa: ANN401
            data = found(ctx, query)
            # the first one is chosen: a session whose detail says its context
            rows = sorted(data["sessions"], key=lambda s: s["context"] is None)
            return {**data, "sessions": [{**s, "title": stretch(s["title"])} for s in rows]}

        return {"list": longer}


def _jobs(today: datetime) -> Jobs:
    fake = FakeJobs()
    fake.runs[1].insert(0, run(12, 1, "TERMINATED", "SUCCESS", (JOBS_NOW - today) / timedelta(hours=1)))
    fake.runs[1][0].end_time = fake.runs[1][0].start_time
    for job in fake.jobs:
        job.settings.name = stretch(job.settings.name)
        job.creator_user_name = f"{stretch('germination', glue='.')[:60]}@example.com"
        job.settings.tasks = [SimpleNamespace(notebook_task=SimpleNamespace(warehouse_id=None))] * 100
        job.settings.tasks[0] = SimpleNamespace(new_cluster=SimpleNamespace())
        job.has_more = True
        job.settings.parameters = [
            SimpleNamespace(name=stretch("accession", glue="_")[:60], default=stretch("viability", glue="/")),
            SimpleNamespace(name="vault_token", default="never-shown"),
        ]  # fmt: skip
    return Jobs(lambda _profile: SimpleNamespace(jobs=fake), sdk=True)


def _costs() -> Costs:
    jobs = [cost_job(11, stretch("load_orders", glue="_")), cost_job(22, stretch("build_marts", glue="_"))]
    sql = LongSql(DAILY, FAILED)
    return Costs(
        lambda _profile: SimpleNamespace(jobs=SimpleNamespace(list=lambda **_k: jobs)), sdk=True,
        now=lambda: COSTS_NOW, runner=lambda _c, _w: sql,
    )  # fmt: skip


def _bi() -> BI:
    workspace = FakeWorkspace()
    workspace.dashboards["d1"].display_name = stretch("Sales")
    now = datetime.now(UTC)
    workspace.updated = {
        "main.sales.orders": int((now - timedelta(hours=2)).timestamp() * 1000),
        "main.sales.items": int((now - timedelta(hours=50)).timestamp() * 1000),
    }
    provider = FakeProvider()
    provider.models = lambda: [Model("m1", stretch("Sales")), Model("m2", stretch("Costs"))]  # type: ignore[method-assign]
    return BI(lambda _ctx: workspace, lambda _ctx, _settings: provider)


def _models(work: Any) -> Models:  # noqa: ANN401 - a work source
    client: FakeClient = fake_client()
    client.add(LONG_MODEL, 2, {"champion": 1})
    states = {CHURN.rsplit(".", 1)[-1]: "attention"}
    return Models(StoreRegistry(ModelStore(cast("Any", client))), lambda _ctx: states, lambda _ctx: work)


def _write_project(project: Path) -> dict[str, Any]:
    """Write the files the panels read and return the quality table over them."""
    project.mkdir()
    (project / "docs").mkdir()
    (project / "docs" / "sla.md").write_text("sla")
    terms = [f"* **{stretch('accession', glue='_')}** — {stretch('a lot kept in the vault')}."]
    terms += [f"* **Lot {n}** — {stretch('seeds gathered together')}." for n in range(1, 11)]
    (project / "docs" / "glossary.md").write_text("## Terms\n\n" + "\n".join([*terms, "* left out"]), encoding="utf-8")
    (project / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
    (project / "bricksmith.toml").write_text(
        '[portal]\nprofile = "free"\n\n[ops.budgets]\nmax_monthly_cost = 30\n', encoding="utf-8"
    )
    ref, table = stretch("sales_fresh", glue="_"), stretch("sales", glue="_")
    ledger = [{"ref": ref, "status": "fail", "at": "2026-12-04"}]
    (project / "ledger.json").write_text(json.dumps(ledger))
    revisions = [{**r, "table": table if r["table"] == "sales" else r["table"]} for r in REVISIONS]
    (project / "revisions.json").write_text(json.dumps(revisions))
    (project / "milestones.json").write_text(json.dumps([ENTRY]))
    write_log(project)
    log = next(p for p in project.rglob("*.jsonl"))
    log.write_text(log.read_text(encoding="utf-8").replace('"clean"', json.dumps(stretch("clean", glue="_"))), "utf-8")
    write_tasks(project)
    workers = two_workers(stretch("potting-shed", glue="-"), stretch("cold-frame", glue="-"))
    log_run(project, "w1", plan_of(project).fingerprint, workers, start=START - timedelta(hours=3))
    (project / TRACES).mkdir(parents=True, exist_ok=True)
    (project / TRACES / "q7.json").write_text(json.dumps(TRACE), encoding="utf-8")
    evidence = [{**e, "ref": ref} if e["ref"] == "sales_fresh" else e for e in QUALITY["evidence"]]
    return {**QUALITY, "evidence": evidence}


class Everything(Harness):
    """The portal over every built-in panel, each one with data; ``patch`` puts the fake monitors behind two of them."""

    def __init__(self, root: Path, patch: pytest.MonkeyPatch, *, refresh_seconds: int = 600) -> None:
        """Write the project, build the panels and the app, bound to a free port."""
        self.stability, self.model = LongStability(), FakeModel(Probe(0.0))
        self.settings = FakeSettings()
        ops = {"stability": self.stability, "model": self.model}
        patch.setattr(monitoring, "build_ops", lambda *_a: ops)
        patch.setattr(monitoring, "build_settings", lambda *_a: self.settings)
        real = jobsource.JobsSource.__init__
        patch.setattr(
            jobsource.JobsSource, "__init__", lambda source, *a, **k: real(source, *a, **{"now": lambda: JOBS_NOW, **k})
        )
        self.shots = root
        #: Home shows only the runs of the browser's day: a signed-in page fixes its clock here, the moment of the job's run.
        self.today = datetime.now(UTC)
        project = root / PROJECT
        quality = _write_project(project)
        self.work = LongWork()
        work = cast("Any", self.work)
        filled = {
            "tasks": Tasks(work), "portfolio": Portfolio(work), "jobs": _jobs(self.today),
            "runs": Runs(now=lambda: START + timedelta(hours=3)), "costs": _costs(), "bi": _bi(),
            "genie": Genie(api=LongApi(), work=Captures()), "models": _models(work), "sessions": LongSessions(),
            "quality": Quality(lambda _ctx: work, lambda: dt.date(2026, 12, 5)),
        }  # fmt: skip
        untouched = tuple(name for name in BUILTINS if name.rsplit(".", 1)[-1] not in filled)
        self.registry = Registry.load(builtins=untouched, plugins=[Point(panel) for panel in filled.values()])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        tables = {
            "quality": quality, "models": {"scopes": [SCOPE]},
            "monitoring": {"scope": "main.mon", "settings_table": "main.mon.settings"},
            "genie": {"triage_path": str(root / "triage.jsonl")},
            "bi": {"dashboards": ["d1"], "stale_hours": 24, "semantic": SEMANTIC},
        }  # fmt: skip
        self.app = create_portal(
            self.registry, project=project, allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
            config=PortalConfig(profile="free", warehouse="wh1", refresh_seconds=refresh_seconds, tables=tables),
            access=Access(local_author="ana@example.com"),
            assistant=lambda portal: Assistant(
                portal, limits=Limits(), store_for=lambda _who: ConversationStore(root / "state"),
                make=lambda _name: Fake(), providers=lambda: PROVIDERS,
            ),
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


#: What the page may not do on any route: grow sideways, keep its scroll or change the height of its top bar.
LAYOUT = """
() => {
  const out = [];
  const root = document.documentElement, content = document.querySelector(".content");
  if (root.scrollWidth > innerWidth) out.push(`the page is ${root.scrollWidth} px wide in a window of ${innerWidth}`);
  if (content.scrollWidth > content.clientWidth) out.push(`the content is ${content.scrollWidth - content.clientWidth} px too wide`);
  if (scrollY !== 0) out.push(`the page is scrolled by ${scrollY}`);
  if (content.scrollTop !== 0) out.push(`the content kept its scroll of ${content.scrollTop}`);
  const bar = document.querySelector(".top").getBoundingClientRect();
  if (bar.height !== 48 || bar.top !== 0) out.push(`the top bar is ${bar.height} px high at ${bar.top}`);
  return out;
}
"""

#: The text the shared accessibility check does not read: SVG labels over the shape drawn under them, what a field holds
#: and its placeholder. A label is measured at its two ends and its middle, over the last filled shape there. A disabled
#: field is left out, as every disabled control is (``a11y.py`` lists what the two checks leave out, and why).
INK = (
    "() => {"
    + CONTRAST
    + """
  const out = [];
  const say = (el, what, ink, under) => {
    const found = ratio(el, ink, under);
    if (found < 4.5) out.push(`${what} reads at ${found.toFixed(2)}`);
  };
  const seen = (el) => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden";
  const off = (el) => el.closest("[disabled], [aria-disabled=true]");
  for (const svg of document.querySelectorAll("svg")) {
    if (!seen(svg)) continue;
    const drawn = [...svg.querySelectorAll("rect, circle, path, polygon, text")].filter((e) => !e.closest("defs"));
    drawn.forEach((text, at) => {
      if (text.tagName !== "text" || !text.textContent.trim()) return;
      const box = text.getBoundingClientRect();
      for (const x of [box.left + 1, (box.left + box.right) / 2, box.right - 1]) {
        let under = background(svg);
        for (const shape of drawn.slice(0, at)) {
          const style = getComputedStyle(shape), b = shape.getBoundingClientRect();
          if (shape.tagName === "text" || style.fill === "none" || style.display === "none") continue;
          const y = (box.top + box.bottom) / 2;
          if (b.left <= x && x <= b.right && b.top <= y && y <= b.bottom) under = over(rgba(style.fill), under);
        }
        say(text, `the label "${text.textContent.trim().slice(0, 30)}"`, rgba(getComputedStyle(text).fill), under);
      }
    });
  }
  for (const field of document.querySelectorAll("input:not([type=checkbox]):not([type=radio]), select, textarea")) {
    if (!seen(field) || off(field)) continue;
    const name = field.getAttribute("aria-label") || field.dataset.test || field.name || field.tagName;
    say(field, `what "${name}" holds`, rgba(getComputedStyle(field).color), background(field));
    if (field.placeholder) say(field, `the placeholder of "${name}"`, rgba(getComputedStyle(field, "::placeholder").color), background(field));
  }
  return [...new Set(out)];
}
"""
)

#: The text a chart draws on its canvas, from the colours the chart was given and the background behind it, never from
#: pixels: axis labels and names, legends, the zoom slider's and the light scale's words, the labels of a series (a heat map
#: cell over the colour of its light) and of a mark. The argument names the charts the route has to show.
CHARTS = (
    "(expected) => {"
    + CONTRAST
    + """
  const out = [];
  const hosts = [...document.querySelectorAll("[_echarts_instance_]")].filter((h) => h.getClientRects().length);
  for (const name of expected || []) {
    if (!hosts.some((h) => h.dataset.test === name)) out.push(`the chart "${name}" is not on the screen`);
  }
  for (const host of hosts) {
    const option = window.echarts.getInstanceByDom(host).getOption(), under = background(host);
    let measured = 0;
    const say = (what, ink, behind = under) => {
      measured += 1;
      const found = ink ? ratio(host, rgba(ink), behind) : 0;
      if (found < 4.5) out.push(`${what} of the chart "${host.dataset.test}" reads at ${found.toFixed(2)}`);
    };
    const shown = (part) => part && part.show !== false;
    for (const kind of ["xAxis", "yAxis"]) {
      for (const axis of (option[kind] || []).filter(shown)) {
        if (shown(axis.axisLabel)) say(`the labels of the ${kind}`, axis.axisLabel.color);
        if (axis.name) say(`the name of the ${kind}`, (axis.nameTextStyle || {}).color);
      }
    }
    for (const legend of (option.legend || []).filter((l) => shown(l) && (l.data || []).length)) {
      say("the legend", (legend.textStyle || {}).color);
    }
    for (const scale of (option.visualMap || []).filter(shown)) say("the light scale", (scale.textStyle || {}).color);
    for (const zoom of (option.dataZoom || []).filter((z) => z.type === "slider" && shown(z))) {
      say("the zoom slider", (zoom.textStyle || {}).color);
    }
    const scale = (option.visualMap || [])[0];
    option.series.forEach((series) => {
      const label = series.label || {};
      (series.data || []).forEach((item, at) => {
        const own = (item && item.label) || {};
        if (!(own.show ?? label.show)) return;
        const given = own.formatter || label.formatter;
        const text = typeof given === "function" ? given({ value: item.value, data: item, dataIndex: at }) : item.value;
        if (text === "" || text === undefined || text === null) return;
        let behind = under;
        const piece = series.type === "heatmap" && scale.pieces.find((p) => p.value === item.value[2]);
        if (piece) behind = over(rgba(piece.color), under);
        say(`the label "${text}"`, own.color || label.color, behind);
      });
      const mark = series.markPoint;
      if (mark && (mark.data || []).length) say("the label of a mark", (mark.label || {}).color, over(rgba(mark.itemStyle.color), under));
    });
    if (!measured) out.push(`the chart "${host.dataset.test}" has no text to measure`);
  }
  return [...new Set(out)];
}
"""
)

#: The charts a route draws.
CHARTED: dict[tuple[str, str], tuple[str, ...]] = {
    ("costs", ""): ("daily-chart", "burn-cost"),
    ("runs", ""): ("timeline",),
    ("stability", "orders~series"): ("chart",),
    ("stability", f"{LONG_DATASET}~series"): ("chart",),
    ("model-monitoring", "churn~series"): ("chart",),
}

#: The controls with a gap of their own that a route has to show, so that :data:`GAPS` cannot pass over nothing.
SPACED: dict[tuple[str, str], tuple[str, ...]] = {("settings", ""): (".groups",), ("tasks", ""): (".card-moves",)}


@dataclass(frozen=True)
class State:
    """A state no route opens: what a person presses on a route, and what must then be on the screen."""

    panel: str
    view: str
    press: tuple[str, ...]
    shows: str
    fill: tuple[tuple[str, str], ...] = ()
    then: str = ""
    charts: tuple[str, ...] = ()


_ALERT = "[data-test=alerts-table] tbody tr:not(.group) td:nth-child(3)"
STATES: dict[str, State] = {
    "palette": State("help", "", ("[data-test=open-palette]",), "[data-test=palette] input"),
    "task note": State("tasks", "decide", ("[data-test=decide-note]",), "[data-test=note-text]"),
    "model review": State("models", "", ("[data-test=review-open]",), "[data-test=review-reason]"),
    "alert in focus": State("stability", "orders~alerts", (_ALERT,), "[data-test=panel-chart] canvas", charts=("panel-chart",)),
    "alert across datasets": State("stability", "~alerts", (_ALERT,), "[data-test=panel-chart] canvas", charts=("panel-chart",)),
    "queue by dataset": State("stability", "~alerts", ("[data-test=select-all]",), "[data-test=action-bar] [name=reason]"),
    "heat map": State("stability", "orders~series", ("[data-test=view-heatmap]",), "[data-test=heatmap] canvas", charts=("heatmap",)),
    "periods": State("stability", "orders~series", ("[data-test=view-periods]",), "[data-test=periods] canvas", charts=("periods",)),
    "preview": State(
        "model-monitoring", "churn~settings", (), "[data-test=preview-chart] canvas",
        fill=(("kind", "limits"), ("key", "auc"), ("green", "0.7"), ("red", "0.8"), ("reason", "x")),
        then="[data-test=settings-form] button[value=preview]", charts=("preview-chart",),
    ),
    "assistant": State(
        "help", "", ("[data-test=assistant-open]", "[data-test=assistant-settings] summary"),
        "[data-test=assistant-model]",
    ),
}  # fmt: skip


#: The blocks of a screen (cards, figures, tables, boards) reach both edges of the page. Blocks laid out together (a
#: grid, a list with its detail) count as one, so a last row that is not full is no finding. The edges are the content
#: panel's own, less its 32 px of side padding, and never the screen's: a screen that is narrower itself is a finding.
WIDTH = """
() => {
  const out = [];
  const screen = document.querySelector(".screen");
  const content = document.querySelector(".content"), start = content.getBoundingClientRect().left + content.clientLeft;
  const left = start + 32, right = start + content.clientWidth - 32;
  const blocks = "section, .card, .kpi, .decision, .state-view, .columns, .detail-head, .page-head, .tabs, .notice, .groups, .code-block, table";
  const groups = new Map();
  for (const el of screen.querySelectorAll(blocks)) {
    if (!el.getClientRects().length || el.closest("[role=dialog]")) continue;
    if (el.parentElement.closest(blocks) && screen.contains(el.parentElement.closest(blocks))) continue;
    let key = el;
    for (let up = el.parentElement; up && up !== screen; up = up.parentElement) {
      const display = getComputedStyle(up);
      if (display.display === "grid" || (display.display === "flex" && display.flexDirection === "row")) key = up;
    }
    const at = el.getBoundingClientRect(), had = groups.get(key);
    groups.set(key, had ? { left: Math.min(had.left, at.left), right: Math.max(had.right, at.right) } : { left: at.left, right: at.right });
  }
  if (!groups.size) out.push("the screen has no block");
  for (const [el, at] of groups) {
    if (at.left > left + 1 || at.right < right - 1) {
      out.push(`${el.tagName.toLowerCase()}.${el.className} spans ${Math.round(at.left)} to ${Math.round(at.right)} of ${Math.round(left)} to ${Math.round(right)}`);
    }
  }
  return out;
}
"""

#: Two buttons side by side, or one over the other after a wrap, keep the kit's 8 px. The compact controls that draw
#: their buttons joined or closer (segments, chips, tabs) are one control each, not neighbours. Two more are one control
#: with a gap of its own, held here to that gap: the menu of setting groups is a list whose rows stand 2 px apart, and the
#: two rank arrows of a board card share its last line, 4 px apart.
GAPS = """
(required) => {
  const out = [];
  const name = (el) => (el.getAttribute("aria-label") || el.textContent).trim().slice(0, 30);
  const buttons = [...document.querySelectorAll(".screen .btn, .screen button")].filter((b) => b.getClientRects().length
    && getComputedStyle(b).visibility !== "hidden" && !b.closest(".segmented, .chips, .tabs, .groups, .card-moves")
    && (b.classList.contains("btn") || getComputedStyle(b).borderTopStyle !== "none"));
  for (const [control, gap] of [[".groups", 2], [".card-moves", 4]]) {
    const boxes = [...document.querySelectorAll(`.screen ${control}`)];
    if ((required || []).includes(control) && !boxes.some((box) => box.querySelectorAll("button").length > 1)) {
      out.push(`there is no ${control} with two buttons to measure`);
    }
    for (const box of boxes) {
      const parts = [...box.querySelectorAll("button")].map((b) => [b, b.getBoundingClientRect()]).filter(([, r]) => r.width);
      parts.slice(1).forEach(([b, at], i) => {
        const before = parts[i][1], apart = Math.max(at.left - before.right, at.top - before.bottom);
        if (Math.abs(apart - gap) > 0.5) out.push(`"${name(parts[i][0])}" and "${name(b)}" of ${control} are ${apart.toFixed(1)} px apart, not ${gap}`);
      });
    }
  }
  buttons.forEach((one, i) => {
    const a = one.getBoundingClientRect();
    for (const other of buttons.slice(i + 1)) {
      if (one.contains(other) || other.contains(one)) continue;
      const b = other.getBoundingClientRect();
      const x = Math.max(a.left, b.left) - Math.min(a.right, b.right), y = Math.max(a.top, b.top) - Math.min(a.bottom, b.bottom);
      if ((y < 0 && x < 7.5) || (x < 0 && y < 7.5)) out.push(`"${name(one)}" and "${name(other)}" are ${Math.round(Math.max(x, y))} px apart`);
    }
  });
  return out;
}
"""

#: With the content at its end, no control lies under the floating assistant button. A control inside a box that scrolls
#: counts only where that box shows it.
COVERED = """
() => {
  const content = document.querySelector(".content");
  content.scrollTop = content.scrollHeight;
  const fab = document.querySelector("[data-test=assistant-open]").getBoundingClientRect();
  const out = [];
  for (const el of content.querySelectorAll("a[href], button, input, select, textarea, summary, [role=button], [tabindex='0']")) {
    if (getComputedStyle(el).visibility === "hidden") continue;
    for (const rect of el.getClientRects()) {
      let { left, right, top, bottom } = rect;
      for (let up = el.parentElement; up; up = up.parentElement) {
        if (getComputedStyle(up).overflow === "visible") continue;
        const clip = up.getBoundingClientRect();
        left = Math.max(left, clip.left); right = Math.min(right, clip.right); top = Math.max(top, clip.top); bottom = Math.min(bottom, clip.bottom);
      }
      if (right - left < 1 || bottom - top < 1) continue;
      if (left < fab.right && right > fab.left && top < fab.bottom && bottom > fab.top) {
        out.push(`the assistant button covers "${(el.getAttribute("aria-label") || el.textContent || el.dataset.test || el.tagName).trim().slice(0, 40)}"`);
        break;
      }
    }
  }
  content.scrollTop = 0;
  return out;
}
"""

#: A long name takes no room from what stands beside it: every column starts inside its card, and a state word, a tag
#: and the remark of a catalog row stay on one line.
CUT = """
() => {
  const out = [];
  const many = document.querySelectorAll(".screen table th");
  for (const th of many) {
    const card = th.closest(".card") || th.closest(".scroll-x"), box = th.getBoundingClientRect();
    if (!card || !box.width) continue;
    if (box.left >= card.getBoundingClientRect().right - 8) out.push(`the column "${th.textContent.trim()}" is outside its card`);
  }
  for (const el of document.querySelectorAll(".screen .state, .screen .badge, .screen .why, .screen .num.state")) {
    const lines = parseFloat(getComputedStyle(el).lineHeight) || 1.45 * parseFloat(getComputedStyle(el).fontSize);
    const style = getComputedStyle(el), inner = el.getBoundingClientRect().height - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
    if (inner > 1.7 * lines) out.push(`"${el.textContent.trim().slice(0, 30)}" is broken over lines`);
  }
  return out;
}
"""

#: Remember every control on the page now, under a short name; :data:`LOST` says which of them the page took away.
REMEMBER = """
() => {
  window.kept = window.kept || new Map();
  for (const el of document.querySelectorAll("a[href], button, input, select, textarea, summary, [tabindex]")) {
    if (el.getClientRects().length && !el.disabled && !window.kept.has(el)) {
      window.kept.set(el, (el.dataset.test || el.getAttribute("aria-label") || el.textContent || el.tagName).trim().slice(0, 50));
    }
  }
  return window.kept.size;
}
"""

#: A control that is gone, hidden or disabled would have dropped the focus of the person on it.
LOST = """
() => [...window.kept].filter(([el]) => !el.isConnected || !el.getClientRects().length || el.disabled).map(([, name]) => name)
"""
