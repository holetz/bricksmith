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
from bricksmith.portal.server import create_portal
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
    assert "PERMISSION_DENIED" in summary.reason
