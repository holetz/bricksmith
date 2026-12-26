"""The stability and model-monitoring panels over fake warehouses: availability, summary, inbox and the mounted API."""
# ruff: noqa: PT018, ARG001, ARG002 - dense assertions and fakes that keep the signatures they stand for

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.monitor import settings_ops
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.settings_ops import SettingsOperations
from bricksmith.monitor.stability.ops import Operations
from bricksmith.portal import monitoring
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.model_monitoring import PANEL as MODELS
from bricksmith.portal.panels.stability import PANEL as STABILITY
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.fixtures.settings_table import SettingsTable, change

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "t" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}
JSON = {**BEARER, "content-type": "application/json"}
NOW = "2026-02-01T00:00:00+00:00"
TABLES = {"monitoring": {"scope": "main.mon", "settings_table": "main.mon.settings"}}
CONFIG = PortalConfig(profile="free", warehouse="wh1", tables=TABLES)


class Sql:
    """A warehouse answering by table name; every statement is recorded."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        if not statement.startswith("SELECT"):
            return []
        if "stability_datasets" in statement:
            return [
                {"dataset": "orders", "status": "red", "open_alerts": 2},
                {"dataset": "customers", "status": "yellow", "open_alerts": 1},
                {"dataset": "ledger", "status": "green", "open_alerts": 0},
            ]
        if "stability_open_alerts" in statement:
            return [
                {"dataset": "orders", "alert_id": "a1", "severity": "critical", "state": "open", "message": "psi high"},
                {"dataset": "orders", "alert_id": "a2", "severity": "warning", "state": "open"},
                {"dataset": "customers", "alert_id": "a3", "severity": "critical", "state": "accepted"},
            ]
        if "model_status" in statement:
            return [
                {"model": "churn", "model_version": "3", "monitoring_period": "2026-01", "light": "green", "errors": 0},
                {
                    "model": "churn",
                    "model_version": "3",
                    "monitoring_period": "2026-02",
                    "light": "yellow",
                    "errors": 0,
                },
                {"model": "fraud", "model_version": "1", "monitoring_period": "2026-02", "light": "green", "errors": 2},
            ]
        if "model_monitoring_open_alerts" in statement:
            return [{"model": "churn", "alert_id": "m1", "severity": "critical", "state": "", "message": "auc low"}]
        return []


def _settings() -> SettingsOperations:
    """A settings table holding one proposal awaiting an approver, its statements run by SQLite."""
    row = {"monitor": "stability", "entity": "orders", "kind": "limits", "state": "proposed", "created_at": NOW,
           "author": "bo", "body": "{}", "effective_from": "2026-02-01"}  # fmt: skip
    model = {**row, "monitor": "model", "entity": "churn", "state": "applied"}
    held = [{**row, "change_id": "c1", "key": "psi"}, {**model, "change_id": "c2", "key": "auc"}]
    return SettingsOperations(SettingsTable(held), "main.mon.settings")


@pytest.fixture
def portal_monitoring_sql(monkeypatch: pytest.MonkeyPatch) -> Sql:
    """Put the fake warehouse behind both monitors (the real operations over fake SQL) and the settings table."""
    fake, table = Sql(), _settings()

    def ops(config: PortalConfig, settings: monitoring.Settings, token: str | None) -> Mapping[str, Any]:
        return {
            "stability": Operations(fake, settings.scope, now=lambda: NOW),
            "model": ModelOperations(fake, settings.scope, now=lambda: NOW),
        }

    monkeypatch.setattr(monitoring, "build_ops", ops)
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: table)
    return fake


def _ctx(tmp_path: Path, config: PortalConfig = CONFIG) -> PortalContext:
    return PortalContext(tmp_path, config, identity="ana", role=None)


def test_the_panels_are_built_in_and_say_what_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))
    assert "bricksmith.portal.panels.stability" in BUILTINS and "bricksmith.portal.panels.model_monitoring" in BUILTINS
    assert (STABILITY.section, MODELS.section) == ("engineering", "mlops")
    assert STABILITY.available(_ctx(tmp_path)) is None
    assert "no warehouse" in str(STABILITY.available(_ctx(tmp_path, PortalConfig(profile="free", tables=TABLES))))
    assert "no scope" in str(MODELS.available(_ctx(tmp_path, PortalConfig(profile="free", warehouse="w"))))
    assert "no profile" in str(MODELS.available(_ctx(tmp_path, PortalConfig(warehouse="w", tables=TABLES))))
    bad = PortalConfig(profile="free", warehouse="w", tables={"monitoring": {"scope": "a.b", "oops": 1}})
    assert "unknown keys: oops" in str(STABILITY.available(_ctx(tmp_path, bad)))
    registry = Registry.load(enabled=["stability", "model-monitoring"])
    summary = registry.summary(STABILITY, _ctx(tmp_path, PortalConfig()))
    assert summary.state == "unknown" and "no warehouse" in summary.reason


def test_stability_summary_is_critical_with_the_counts_and_the_inbox_lists_what_waits(
    tmp_path: Path, portal_monitoring_sql: Sql
) -> None:
    summary = STABILITY.summary(_ctx(tmp_path))
    assert summary.state == "critical"
    assert summary.waiting == 2
    assert summary.text == "3 datasets: 1 red, 1 yellow, 1 critical alert, 1 proposal waiting"
    assert summary.source == "stability monitoring tables"
    items = {i.id: i for i in STABILITY.inbox(_ctx(tmp_path))}
    assert set(items) == {"alert:orders:a1", "proposal:c1"}  # the warning and the accepted alert wait for no one
    assert items["alert:orders:a1"].state == "critical" and items["alert:orders:a1"].title == "orders: psi high"
    assert items["alert:orders:a1"].href == "#/stability/orders~alerts"
    assert items["proposal:c1"].state == "attention" and items["proposal:c1"].href == "#/stability/orders~settings"
    assert STABILITY.reads()["status"](_ctx(tmp_path), {})["entities"][0] == {
        "name": "orders", "status": "red", "open_alerts": 2, "state": "critical",
    }  # fmt: skip


def test_model_summary_takes_the_latest_period_of_each_version(tmp_path: Path, portal_monitoring_sql: Sql) -> None:
    summary = MODELS.summary(_ctx(tmp_path))
    assert summary.state == "critical"  # the lights are yellow, but one critical alert is open
    assert summary.text == "2 model versions: 0 red, 2 yellow, 1 critical alert"
    rows = {r["name"]: r["state"] for r in MODELS.reads()["status"](_ctx(tmp_path), {})["entities"]}
    assert rows == {"churn": "attention", "fraud": "attention"}  # churn v3's latest period is yellow, fraud has errors


def test_a_healthy_estate_is_ok_and_waits_for_no_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Quiet:
        def status(self) -> list[dict[str, Any]]:
            return [{"dataset": "ledger", "status": "green"}]

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Quiet()})
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    summary = STABILITY.summary(_ctx(tmp_path))
    assert (summary.state, summary.waiting, summary.text) == ("ok", 0, "1 datasets: 0 red, 0 yellow")


def _refused(*_args: object, **_kwargs: object) -> Any:  # noqa: ANN401
    msg = "[PERMISSION_DENIED] no SELECT on `main`.`mon`.`settings`"
    raise RuntimeError(msg)


UNREAD = "limit proposals could not be read: the grants do not allow it"


@pytest.mark.parametrize("broken", ["rows", "build"])
def test_alerts_that_were_read_stay_when_the_proposals_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, portal_monitoring_sql: Sql, broken: str
) -> None:
    if broken == "rows":
        monkeypatch.setattr(SettingsOperations, "open_proposals", _refused)
    else:
        monkeypatch.setattr(monitoring, "build_settings", _refused)
    registry = Registry.load(enabled=["stability", "model-monitoring"])
    inbox = registry.inbox(_ctx(tmp_path))
    assert [(i["id"], i["state"], i["kind"]) for i in inbox["items"]] == [
        ("alert:churn:m1", "critical", "alert"),
        ("alert:orders:a1", "critical", "alert"),
        ("unread:proposals", "unknown", "unread"),
        ("unread:proposals", "unknown", "unread"),
    ]
    assert [i["title"] for i in inbox["items"][2:]] == [f"Model monitoring: {UNREAD}", f"Stability: {UNREAD}"]
    summary = registry.summary(STABILITY, _ctx(tmp_path))
    assert (summary.state, summary.waiting, summary.partial) == ("critical", 1, True)
    assert summary.text == "3 datasets: 1 red, 1 yellow, 1 critical alert, limit proposals not read"


def test_a_quiet_estate_whose_proposals_were_not_read_is_not_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Quiet:
        def status(self) -> list[dict[str, Any]]:
            return [{"dataset": "ledger", "status": "green"}]

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Quiet()})
    monkeypatch.setattr(monitoring, "build_settings", _refused)
    summary = STABILITY.summary(_ctx(tmp_path))
    assert (summary.state, summary.waiting, summary.partial) == ("unknown", 0, True)
    assert summary.text == "1 datasets: 0 red, 0 yellow, limit proposals not read"


def test_the_lights_and_the_proposals_stay_when_the_alerts_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, portal_monitoring_sql: Sql, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "hunter2-token"  # noqa: S105 - invented, to look for in what the panels say

    def refuse(_self: Operations, _name: str | None = None) -> list[dict[str, Any]]:
        msg = f"stability sql: statement failed: https://user:{secret}@host"
        raise MonitorError(msg)

    monkeypatch.setattr(Operations, "alerts", refuse)
    registry = Registry.load(enabled=["stability", "model-monitoring"])
    inbox = registry.inbox(_ctx(tmp_path))
    shown = {i["id"]: i for i in inbox["items"]}
    assert shown["unread:alerts"]["title"] == "Stability: alerts could not be read: the statement failed"
    assert (shown["unread:alerts"]["state"], shown["alert:churn:m1"]["state"]) == ("unknown", "critical")
    assert any(i.startswith("proposal:") for i in shown)
    summary = registry.summary(STABILITY, _ctx(tmp_path))
    assert (summary.state, summary.partial) == ("critical", True)
    assert summary.text.startswith("3 datasets: 1 red, 1 yellow") and summary.text.endswith(", alerts not read")
    assert secret not in str(inbox) + summary.text + caplog.text


@pytest.mark.parametrize("part", ["alerts", "proposals"])
@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("cannot reach https://ana:{}@garden.example/x", "the statement failed"),
        ("[portal.monitoring] settings_table must be catalog.schema.table, not '{}'", "the statement failed"),
        ("[TABLE_OR_VIEW_NOT_FOUND] The table or view `{}`.`x` cannot be found", "a table it reads was not found"),
    ],
)
def test_no_unread_item_and_no_log_line_repeats_the_error(  # noqa: PLR0913 - one per case of the table
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    part: str,
    text: str,
    said: str,
) -> None:
    secret = "hunter2-token"  # noqa: S105 - invented, to look for in the item and in the log

    def refuse(*_args: object) -> Any:  # noqa: ANN401
        raise RuntimeError(text.format(secret))

    class Quiet:
        def status(self) -> list[dict[str, Any]]:
            return []

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            return refuse() if part == "alerts" else []

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Quiet()})
    monkeypatch.setattr(monitoring, "build_settings", refuse if part == "proposals" else lambda *_a: None)
    with caplog.at_level("DEBUG"):
        (item,) = monitoring.waiting(_ctx(tmp_path), "stability", "stability")
    assert (item.id, item.title.rsplit(": ", 1)[1]) == (f"unread:{part}", said)
    assert "(RuntimeError)" in caplog.text  # the log says the kind of error, which is what is left to look for
    written = caplog.text + "".join(str(r.exc_info) for r in caplog.records if r.exc_info)
    assert secret not in str(item) + written


def test_a_green_estate_whose_alerts_were_not_read_is_not_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Quiet:
        def status(self) -> list[dict[str, Any]]:
            return [{"dataset": "ledger", "status": "green"}]

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            msg = "no"
            raise MonitorError(msg)

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Quiet()})
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    summary = STABILITY.summary(_ctx(tmp_path))
    assert (summary.state, summary.partial) == ("unknown", True)
    assert summary.text == "1 datasets: 0 red, 0 yellow, alerts not read"


@pytest.mark.parametrize(
    ("errors", "expected"),
    [
        ("0", ("ok", "0 yellow", 0)),
        ("2", ("attention", "1 yellow", 2)),
        ("3.0", ("attention", "1 yellow", 3)),
        (2, ("attention", "1 yellow", 2)),
        (None, ("ok", "0 yellow", None)),
        ("n/a", ("unknown", "0 yellow, 1 with an errors count that is no number", "n/a")),
        ("", ("unknown", "0 yellow, 1 with an errors count that is no number", "")),
        ("NaN", ("unknown", "0 yellow, 1 with an errors count that is no number", "NaN")),
    ],
)
def test_an_errors_count_is_the_number_it_says_and_never_a_zero_nobody_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, errors: object, expected: tuple[str, str, object]
) -> None:
    state, text, shown = expected

    class Quiet:
        def status(self) -> list[dict[str, Any]]:
            row = {"model": "churn", "model_version": "1", "monitoring_period": "2026-01", "light": "green"}
            return [{**row, "errors": errors}]

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"model": Quiet()})
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    [row] = MODELS.reads()["status"](_ctx(tmp_path), {})["entities"]
    assert (row["state"], row["errors"]) == (state, shown)
    summary = MODELS.summary(_ctx(tmp_path))
    assert (summary.state, summary.text) == (state, f"1 model versions: 0 red, {text}")


def test_a_red_light_stays_critical_whatever_its_errors_count_says() -> None:
    row = {"model": "churn", "model_version": "1", "monitoring_period": "2026-01"}
    states = [
        monitoring.entities("model", [{**row, "light": w, "errors": "n/a"}])[0]["state"] for w in ("red", "yellow")
    ]
    assert states == ["critical", "attention"]


@pytest.mark.parametrize("panel", [STABILITY, MODELS], ids=["stability", "model"])
@pytest.mark.parametrize("word", ["no_rule", None, "", "chartreuse"])
def test_an_entity_no_rule_judged_is_unknown_in_both_monitors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    panel: Any,  # noqa: ANN401
    word: str | None,
) -> None:
    kind = "stability" if panel is STABILITY else "model"
    lights: list[str | None] = [word]

    class Quiet:
        def status(self) -> list[dict[str, Any]]:
            if kind == "stability":
                return [{"dataset": f"d{n}", "status": light} for n, light in enumerate(lights)]
            return [
                {"model": f"m{n}", "model_version": "1", "monitoring_period": "2026-01", "light": light, "errors": 0}
                for n, light in enumerate(lights)
            ]

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {kind: Quiet()})
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    noun = "datasets" if kind == "stability" else "model versions"
    assert [e["state"] for e in monitoring.entities(kind, Quiet().status())] == ["unknown"]
    alone = panel.summary(_ctx(tmp_path))
    assert (alone.state, alone.text) == ("unknown", f"1 {noun}: 0 red, 0 yellow, 1 not judged by a rule")
    lights.append("green")
    beside = panel.summary(_ctx(tmp_path))
    assert (beside.state, beside.text) == ("ok", f"2 {noun}: 0 red, 0 yellow, 1 not judged by a rule")
    lights.append("red")
    assert panel.summary(_ctx(tmp_path)).state == "critical"
    lights.clear()
    assert panel.summary(_ctx(tmp_path)).state == "unknown"


def _portal(tmp_path: Path, **options: Any) -> TestClient:  # noqa: ANN401
    registry = Registry.load(enabled=["stability", "model-monitoring"])
    app = create_portal(
        registry, project=tmp_path, config=CONFIG, allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana"), **options,
    )  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}")


def test_the_mounted_api_serves_the_apps_reads_and_appends_the_apps_rows(
    tmp_path: Path, portal_monitoring_sql: Sql, caplog: pytest.LogCaptureFixture
) -> None:
    client = _portal(tmp_path)
    assert client.get("/api/monitoring/overview").status_code == 401  # behind the session
    assert (
        client.get("/api/monitoring/overview", headers=BEARER).json()["monitors"]["stability"][0]["dataset"] == "orders"
    )
    assert client.get("/api/monitoring/model/status", headers=BEARER).status_code == 200
    assert client.get("/api/monitoring/policy", headers=BEARER).json()["policy"]["resolutions"]["model"] == []
    assert client.get("/api/monitoring/settings?monitor=stability&name=orders", headers=BEARER).status_code == 200
    decision = {"name": "orders", "alert_id": "a1", "action": "closed", "resolution": "false_positive", "reason": "ok"}
    with caplog.at_level(logging.INFO, logger="bricksmith.app.audit"):
        reply = client.post("/api/monitoring/stability/action", headers=JSON, json={**decision, "author": "mallory"})
    assert reply.status_code == 200
    assert reply.json()["action"]["author"] == "ana"  # signed with the identity, never the body
    assert portal_monitoring_sql.calls[-2][0].startswith("INSERT INTO main.mon.stability_actions")
    assert "route=POST /api/monitoring/stability/action outcome=200" in caplog.text
    assert client.get("/api/monitoring/stability/nope", headers=BEARER).json() == {"error": "not found"}


def test_read_only_refuses_the_decision_before_it_reaches_the_warehouse(
    tmp_path: Path, portal_monitoring_sql: Sql
) -> None:
    client = _portal(tmp_path, read_only=True)
    body = {"name": "orders", "alert_id": "a1", "action": "closed", "reason": "ok"}
    assert client.post("/api/monitoring/stability/action", headers=JSON, json=body).status_code == 403
    assert not [c for c in portal_monitoring_sql.calls if c[0].startswith("INSERT")]


def test_without_a_settings_table_the_parameter_routes_answer_404(tmp_path: Path, portal_monitoring_sql: Sql) -> None:
    config = PortalConfig(profile="free", warehouse="w", tables={"monitoring": {"scope": "main.mon"}})
    registry = Registry.load(enabled=["stability"])
    app = create_portal(
        registry, project=tmp_path, config=config, allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana"),
    )  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    assert client.get("/api/monitoring/settings?monitor=stability&name=orders", headers=BEARER).status_code == 404


def test_the_portal_reports_both_panels_through_its_summary_route(tmp_path: Path, portal_monitoring_sql: Sql) -> None:
    body = _portal(tmp_path).get("/api/summary", headers=BEARER).json()
    states = {p["id"]: p["state"] for p in body["panels"]}
    assert states == {"stability": "critical", "model-monitoring": "critical"}
    assert body["waiting"] == 3  # stability: an alert and a proposal; model monitoring: one alert


def test_the_apps_stylesheet_is_scoped_to_one_element_and_linked_not_inlined(
    tmp_path: Path, portal_monitoring_sql: Sql
) -> None:
    css = _portal(tmp_path).get("/api/monitoring/app.css", headers=BEARER)
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    text = css.text
    assert text.index("@keyframes pulse") < text.index(".mon {")  # at-rules that cannot nest come first
    assert ":root" not in text and "\nbody" not in text
    assert '&[data-theme="dark"] {' in text and '&:not([data-theme="light"]) {' in text
    assert "--series-1:" in text and ".app-header" in text
    assert monitoring.scoped_css(":root { --a: 1; }\nbody { margin: 0; }\n.x { y: z; }") == (
        "\n.mon {\n& { --a: 1; }\n& { margin: 0; }\n.x { y: z; }\n}\n"
    )


def test_the_summary_keeps_the_domain_the_state_and_the_open_alerts_of_each_dataset(
    tmp_path: Path, portal_monitoring_sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        {"dataset": "orders", "status": "green", "open_alerts": "2", "domain": "Seeds"},  # a critical alert is open
        {"dataset": "ledger", "status": "green", "open_alerts": 0, "domain": " Beds "},
        {"dataset": "tools", "status": None, "open_alerts": None, "domain": None},
    ]
    monkeypatch.setattr(Operations, "status", lambda _self: rows)
    ctx = _ctx(tmp_path)
    STABILITY.summary(ctx)
    kept = ctx.answers.peek("stability", ctx.identity)
    assert kept is not None and kept.value == {
        "datasets": [
            {"name": "orders", "domain": "Seeds", "state": "critical", "open_alerts": 2},
            {"name": "ledger", "domain": "Beds", "state": "ok", "open_alerts": 0},
            {"name": "tools", "domain": "", "state": "unknown", "open_alerts": None},
        ],
        "alerts_unread": False,
    }

    def refused(_self: Operations) -> list[dict[str, Any]]:
        message = "no"
        raise MonitorError(message)

    monkeypatch.setattr(Operations, "alerts", refused)
    STABILITY.summary(ctx)
    kept = ctx.answers.peek("stability", ctx.identity)
    assert kept is not None and kept.value["alerts_unread"]
    assert [d["state"] for d in kept.value["datasets"]] == ["unknown"] * 3  # no dataset is known to be well


ORDERS = ("stability", "orders")


def _panel_over(rows: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, status: str = "green") -> None:
    """Put one dataset with no alert behind the stability panel, over a settings table that holds ``rows``."""

    class One(Sql):
        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            super().run(statement, params)
            found = [{"dataset": "orders", "status": status, "open_alerts": 0}]
            return found if "stability_datasets" in statement else []

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Operations(One(), "main.mon")})
    table = SettingsOperations(SettingsTable(rows), "main.mon.settings")
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: table)


def test_a_green_dataset_is_ok_however_long_the_settings_table_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", 3)
    rows: list[dict[str, Any]] = []
    for day in range(1, 9):
        asked = change(ORDERS, "a", "proposed", f"2026-01-0{day}")
        rows += [asked, change(ORDERS, "a", "approved", f"2026-01-0{day}", of=asked["change_id"])]
    _panel_over(rows, monkeypatch)
    summary = STABILITY.summary(_ctx(tmp_path))
    assert (summary.state, summary.partial, summary.text) == ("ok", False, "1 datasets: 0 red, 0 yellow")
    assert STABILITY.inbox(_ctx(tmp_path)) == []
    rows.insert(0, change(ORDERS, "old", "proposed", "2025-01-01"))  # the oldest row of the table still waits
    _panel_over(rows, monkeypatch)
    summary = STABILITY.summary(_ctx(tmp_path))
    assert (summary.state, summary.partial) == ("attention", False) and "1 proposal waiting" in summary.text
    assert [i.id for i in STABILITY.inbox(_ctx(tmp_path))] == [f"proposal:{rows[0]['change_id']}"]


@pytest.mark.parametrize(("limit", "cut"), [(5, False), (3, True)])
def test_proposals_past_one_read_are_said_to_be_unread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    cut: bool,  # noqa: FBT001 - a case of the table
) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", limit)
    rows = [change(ORDERS, f"k{day}", "proposed", f"2026-01-0{day}") for day in range(1, 6)]
    _panel_over(rows, monkeypatch)
    ids = [i.id for i in STABILITY.inbox(_ctx(tmp_path))]
    summary = STABILITY.summary(_ctx(tmp_path))
    assert ("unread:older-proposals" in ids) is cut and summary.partial is cut
    assert ("older limit proposals not read" in summary.text) is cut
    read = rows[2:] if cut else rows
    assert [i for i in ids if i.startswith("proposal:")] == [f"proposal:{r['change_id']}" for r in read]
    if cut:
        items = {i.id: i for i in STABILITY.inbox(_ctx(tmp_path))}
        assert items["unread:older-proposals"].title == (
            "Stability: only the limit proposals written since 2026-01-03 were read"
        )


def test_an_alert_of_a_name_with_half_a_character_is_read_like_any_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Half(Sql):
        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            if "stability_open_alerts" in statement:
                return [{"dataset": "ord\ud800ers", "alert_id": "a1", "severity": "critical", "state": "open"}]
            return super().run(statement, params)

    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Operations(Half(), "main.mon")})
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    (item,) = STABILITY.inbox(_ctx(tmp_path))
    assert item.kind == "alert" and item.href == "#/stability/ord%3Fers~alerts"
