"""The ``jobs`` panel over a fake Jobs API: availability, summary, inbox, reads and the routes that serve them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.jobs import PANEL, Jobs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.test_portal_jobsource import NOW
from tests.unit.portal.test_portal_jobsource import Jobs as FakeJobs

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "k" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = "jobs", value

    def load(self) -> object:
        return self.value


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the source's clock so the 24-hour window is the fake runs' frame."""
    import bricksmith.portal.jobsource as module  # noqa: PLC0415

    real = module.JobsSource.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        kwargs.setdefault("now", lambda: NOW)
        real(self, *args, **kwargs)

    monkeypatch.setattr(module.JobsSource, "__init__", init)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def fake() -> FakeJobs:
    return FakeJobs()


@pytest.fixture
def panel(fake: FakeJobs) -> Jobs:
    built: list[str] = []

    def factory(profile: str) -> SimpleNamespace:
        built.append(profile)
        return SimpleNamespace(jobs=fake)

    jobs = Jobs(factory, sdk=True)
    jobs.built = built  # type: ignore[attr-defined]
    return jobs


def _ctx(project: Path, profile: str | None = "free", role: str = "operator") -> PortalContext:
    return PortalContext(project, PortalConfig(profile=profile), identity="ana@example.com", role=role)


def test_the_module_panel_keeps_the_contract() -> None:
    assert check(PANEL) is None
    assert (PANEL.id, PANEL.section) == ("jobs", "engineering")
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


def test_without_a_profile_or_the_sdk_the_panel_says_why(project: Path) -> None:
    assert "no Databricks profile" in str(Jobs(sdk=True).available(_ctx(project, None)))
    assert "databricks-sdk is not installed" in str(Jobs(sdk=False).available(_ctx(project)))
    assert Jobs(sdk=True).available(_ctx(project)) is None


def test_summary_and_inbox_report_the_failures_of_the_last_day(panel: Jobs, project: Path) -> None:
    ctx = _ctx(project)
    summary = panel.summary(ctx)
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert summary.text == "1 failed run in the last 24 h · 2 jobs (bundle demo)"
    assert summary.source == "Databricks Jobs API"
    items = panel.inbox(ctx)
    assert [(i.panel, i.id, i.title, i.kind, i.href) for i in items] == [
        ("jobs", "run-11", "Daily load failed", "failed-run", "#/jobs")
    ]
    assert (items[0].role, dict(items[0].action)) == (
        "operator",
        {"label": "Repair", "write": "repair", "body": {"run_id": 11}},
    )
    assert panel.built == ["free"]  # type: ignore[attr-defined]


def test_summary_is_running_then_ok_when_nothing_failed(panel: Jobs, fake: FakeJobs, project: Path) -> None:
    fake.runs[1] = fake.runs[1][1:]
    assert panel.summary(_ctx(project)).state == "running"
    fake.runs[2] = fake.runs[2][1:]
    summary = panel.summary(_ctx(project))
    assert (summary.state, summary.text) == ("ok", "2 jobs, no failure in the last 24 h (bundle demo)")


def test_the_cli_names_the_profile(panel: Jobs, project: Path) -> None:
    assert panel.describe(_ctx(project))["cli"] == "databricks jobs list-runs --output json --profile free"
    assert panel.describe(_ctx(project, None))["cli"].endswith("--profile <profile>")


@pytest.fixture
def client(panel: Jobs, project: Path) -> Iterator[TestClient]:
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    app = create_portal(
        registry, project=project, config=PortalConfig(profile="free"), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    with TestClient(app, base_url=f"http://{HOST}") as found:
        yield found


def test_the_routes_serve_jobs_runs_and_the_screen(client: TestClient) -> None:
    jobs = client.get("/api/panels/jobs/jobs", headers=BEARER)
    assert jobs.status_code == 200
    assert [j["name"] for j in jobs.json()["jobs"]] == ["Daily load", "Hourly refresh"]
    runs = client.get("/api/panels/jobs/runs?job_id=2", headers=BEARER)
    assert [r["run_id"] for r in runs.json()["runs"]] == [21, 20]
    bad = client.get("/api/panels/jobs/runs?job_id=abc", headers=BEARER)
    assert (bad.status_code, bad.json()["error"]) == (400, "job_id must be a positive number")
    screen = client.get("/screens/jobs.js", headers=BEARER)
    assert screen.status_code == 200
    assert "export default function JobsScreen" in screen.text
    listed = client.get("/api/panels", headers=BEARER).json()["panels"][0]
    assert listed["summary"]["state"] == "attention"
    assert listed["cli"].endswith("--profile free")
    assert client.get("/api/inbox", headers=BEARER).json()["items"][0]["id"] == "run-11"


def test_a_failing_api_is_the_panels_unknown_state(fake: FakeJobs, project: Path) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        msg = "PERMISSION_DENIED"
        raise RuntimeError(msg)

    fake.list = broken  # type: ignore[method-assign]
    panel = Jobs(lambda _profile: SimpleNamespace(jobs=fake), sdk=True)
    summary = Registry.load(builtins=(), plugins=[Point(panel)]).summary(panel, _ctx(project))
    assert summary.state == "unknown"
    assert "permission denied" in summary.reason


def test_run_now_and_repair_start_work_and_answer_the_command(client: TestClient, fake: FakeJobs) -> None:
    started = client.post("/api/panels/jobs/run-now", headers=BEARER, json={"job_id": 1})
    assert started.status_code == 200
    assert started.json() == {"job_id": 1, "run_id": 99, "command": "databricks jobs run-now 1 --profile free"}
    repaired = client.post("/api/panels/jobs/repair", headers=BEARER, json={"run_id": 11})
    assert (repaired.status_code, repaired.json()["repair_id"]) == (200, 7)
    assert repaired.json()["command"] == "databricks jobs repair-run 11 --rerun-all-failed-tasks --profile free"
    assert fake.started == [("run-now", 1), ("repair", 11)]
    assert client.get("/api/panels", headers=BEARER).json()["panels"][0]["writes"] == ["repair", "run-now"]


def test_writes_refuse_foreign_jobs_unfailed_runs_and_bad_bodies(client: TestClient, fake: FakeJobs) -> None:
    foreign = client.post("/api/panels/jobs/run-now", headers=BEARER, json={"job_id": 404})
    assert (foreign.status_code, foreign.json()["error"]) == (404, "job 404 is not one of this bundle's jobs")
    running = client.post("/api/panels/jobs/repair", headers=BEARER, json={"run_id": 21})
    assert running.status_code == 409
    assert "nothing to repair" in running.json()["error"]
    assert client.post("/api/panels/jobs/repair", headers=BEARER, json={"run_id": 5}).status_code == 404
    assert client.post("/api/panels/jobs/run-now", headers=BEARER, json={"job_id": "x"}).status_code == 400
    assert fake.started == []


def test_a_read_only_portal_and_a_viewer_never_start_a_run(panel: Jobs, fake: FakeJobs, project: Path) -> None:
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    locked = create_portal(
        registry, project=project, config=PortalConfig(profile="free"), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"), read_only=True,
    )  # fmt: skip
    with TestClient(locked, base_url=f"http://{HOST}") as client:
        assert client.post("/api/panels/jobs/run-now", headers=BEARER, json={"job_id": 1}).status_code == 403
    groups = {"good-op": ["all", "ops"], "good-viewer": ["all"]}
    access = Access({"viewer": ("all",), "operator": ("ops",)}, groups_for=lambda token: groups.get(token or "", []))
    app = create_portal(
        registry, project=project, config=PortalConfig(profile="free"), allowed_hosts=(HOST,), on_behalf_of=True,
        access=access,
    )  # fmt: skip
    viewer = {TOKEN_HEADER: "good-viewer", EMAIL_HEADER: "v@example.com", "content-type": "application/json"}
    with TestClient(app, base_url=f"http://{HOST}") as client:
        refused = client.post("/api/panels/jobs/repair", headers=viewer, json={"run_id": 11})
        assert refused.status_code == 403
        assert "needs operator" in refused.json()["error"]
        operator = {**viewer, TOKEN_HEADER: "good-op", EMAIL_HEADER: "op@example.com"}
        assert client.post("/api/panels/jobs/repair", headers=operator, json={"run_id": 11}).status_code == 200
    assert fake.started == [("repair", 11)]


def _with_run_output(fake: FakeJobs) -> None:
    """Teach the fake the two read calls the diagnosis makes: run 11 failed in task ``clean``."""
    failed = SimpleNamespace(life_cycle_state="TERMINATED", result_state="FAILED", state_message="")
    task = SimpleNamespace(task_key="clean", run_id=111, state=failed)
    runs = {
        11: SimpleNamespace(run_id=11, job_id=1, state=failed, tasks=[task], run_page_url=""),
        30: SimpleNamespace(run_id=30, job_id=3, state=failed, tasks=[task], run_page_url=""),
    }
    fake.get_run = lambda run_id: runs[run_id]  # type: ignore[attr-defined]
    trace = '\x1b[31mKeyError\x1b[0m File "/Workspace/Users/u@example.com/.bundle/demo/dev/files/src/a/b.py", line 3'
    fake.get_run_output = lambda **_kw: SimpleNamespace(error="KeyError: x", error_trace=trace, logs="")  # type: ignore[attr-defined]


def test_diagnose_read_summarises_a_failed_run_of_the_bundle(client: TestClient, fake: FakeJobs) -> None:
    _with_run_output(fake)
    found = client.get("/api/panels/jobs/diagnose?run_id=11", headers=BEARER)
    assert found.status_code == 200
    data = found.json()
    assert data["state"] == "failed"
    assert data["failed_tasks"][0]["task_key"] == "clean"
    assert data["failed_tasks"][0]["traceback"] == 'KeyError File "src/a/b.py", line 3'


def test_diagnose_read_refuses_foreign_runs_and_bad_ids(client: TestClient, fake: FakeJobs) -> None:
    _with_run_output(fake)
    assert client.get("/api/panels/jobs/diagnose?run_id=30", headers=BEARER).status_code == 404
    assert client.get("/api/panels/jobs/diagnose?run_id=abc", headers=BEARER).status_code == 400
    assert "Diagnose" in client.get("/screens/jobs.js", headers=BEARER).text
