"""The jobs read through the SDK's own client: which requests a refresh makes, whatever the size of a job."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.jobsource import JobsSource
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.home import Home
from bricksmith.portal.panels.jobs import Jobs
from tests.fixtures.jobs_api import JobsApi

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 3, 4, 10, 0, 0, tzinfo=UTC)
JOBS = {1: ("Big planting", "demo", 130), 2: ("Small watering", "demo", 2), 3: ("Another bundle's", "other", 130)}


def _source(api: JobsApi, monkeypatch: pytest.MonkeyPatch) -> JobsSource:
    return JobsSource(api.client(monkeypatch), profile="free", bundle="demo", now=lambda: NOW)


def test_a_refresh_makes_one_list_request_and_no_get(monkeypatch: pytest.MonkeyPatch) -> None:
    api = JobsApi(JOBS)
    _source(api, monkeypatch).jobs()
    assert api.requests == ["GET list", "GET runs/list", "GET runs/list"]  # the requests of a read without tasks


def test_a_job_over_100_tasks_is_a_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    big, small = _source(JobsApi(JOBS), monkeypatch).jobs()["jobs"]
    assert big["tasks"] == {"count": 100, "partial": True}
    assert big["compute"] == {"kind": "serverless", "other": 0, "partial": True}
    assert small["tasks"] == {"count": 2, "partial": False}


@pytest.mark.parametrize("refused", [1, 3])
def test_a_job_whose_get_is_refused_does_not_break_the_list(refused: int, monkeypatch: pytest.MonkeyPatch) -> None:
    found = _source(JobsApi(JOBS, refused=(refused,)), monkeypatch).jobs()
    assert [job["name"] for job in found["jobs"]] == ["Big planting", "Small watering"]


def test_run_as_is_the_one_get_of_the_opened_job(monkeypatch: pytest.MonkeyPatch) -> None:
    api = JobsApi(JOBS)
    assert _source(api, monkeypatch).run_as(1) == "loader@example.com"
    assert api.requests == ["GET get"]


def test_home_shows_the_schedule_and_the_day_of_the_answer_the_jobs_panel_got(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    start, end = (int((now - timedelta(minutes=ago)).timestamp() * 1000) for ago in (9, 4))
    state = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}
    going = {"run_id": 8, "job_id": 2, "start_time": end, "end_time": 0, "state": {"life_cycle_state": "RUNNING"}}
    paused = {"quartz_cron_expression": "0 0 7 * * ?", "timezone_id": "UTC", "pause_status": "PAUSED"}
    api = JobsApi(
        {1: ("Big planting", "demo", 3), 2: ("Small watering", "demo", 2)},
        schedules={1: {**paused, "pause_status": "UNPAUSED"}, 2: paused},
        runs={1: [{"run_id": 7, "job_id": 1, "start_time": start, "end_time": end, "state": state}], 2: [going]},
    )
    client = api.client(monkeypatch)
    ctx = PortalContext(tmp_path, PortalConfig(profile="free"), identity="ana@example.com")
    Jobs(lambda _profile: client).summary(ctx)
    asked = list(api.requests)
    found = Home().read_now(ctx, {})["jobs"]
    assert api.requests == asked == ["GET list", "GET runs/list", "GET runs/list"]
    assert [(r["job"], r["at"][11:16], r["tasks"]["count"]) for r in found["next"]["runs"]] == [
        ("Big planting", "07:00", 3)
    ]
    assert found["next"]["paused"] == 1
    assert [(e["run"], e["what"]) for e in found["events"]] == [("7", "ended"), ("8", "started"), ("7", "started")]
