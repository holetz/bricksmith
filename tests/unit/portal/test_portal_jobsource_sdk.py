"""The jobs read through the SDK's own client: which requests a refresh makes, whatever the size of a job."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.ops.runs import diagnose_run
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


def test_a_task_output_the_api_refuses_is_named_by_its_type_and_the_command_keeps_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "s3cr3tInvented"  # noqa: S105 - looked for in what the screen gets
    failed = {"state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED"}}
    answers = {
        "runs/get": (
            200,
            {"run_id": 7, "job_id": 1, "tasks": [{"task_key": "load", "run_id": 71, **failed}], **failed},
        ),
        "runs/get-output": (400, {"error_code": "INVALID_PARAMETER_VALUE", "message": f"near SELECT '{secret}'"}),
    }
    api = JobsApi({1: ("load", "demo", 1)})
    others = api.answer

    def answer(method: str, url: str, params: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        return answers.get(url.rsplit("/jobs/", 1)[-1].split("?", maxsplit=1)[0]) or others(method, url, params)

    monkeypatch.setattr(api, "answer", answer)
    workspace = api.client(monkeypatch)
    panel = Jobs(lambda _profile: workspace, sdk=True)
    found = panel.read_diagnose(PortalContext(tmp_path, PortalConfig(profile="free")), {"run_id": "7"})
    assert [t["message"] for t in found["failed_tasks"]] == ["output unavailable: InvalidParameterValue"]
    assert secret not in str(found)
    [told] = diagnose_run(workspace, 7).tasks
    assert told.message == f"output unavailable: near SELECT '{secret}'"


#: The job's queue as the API may send it, and whether its bound then holds the 48 h a run can wait.
QUEUES = {
    "on": ({"queue": {"enabled": True}}, True),
    "off": ({"queue": {"enabled": False}}, False),
    "no-queue": ({}, True),
    "no-enabled": ({"queue": {}}, True),
}
TIMEOUT = 3600


def _busy(settings: dict[str, Any], oldest: timedelta, count: int = 100) -> JobsApi:
    """One job that may overlap with ``count`` successful runs, newest first, the oldest ``oldest`` before now."""
    now, state = datetime.now(UTC), {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}
    starts = [now - timedelta(minutes=n) for n in range(count - 1)] + [now - oldest]
    runs = [
        {"run_id": n + 1, "job_id": 1, "state": state, "start_time": int(at.timestamp() * 1000),
         "end_time": int((at + timedelta(seconds=30)).timestamp() * 1000)}
        for n, at in enumerate(starts)
    ]  # fmt: skip
    return JobsApi({1: ("Sown often", "demo", 1)}, runs={1: runs},
                   settings={1: {"max_concurrent_runs": 3, **settings}})  # fmt: skip


def _ctx(tmp_path: Path, api: JobsApi, monkeypatch: pytest.MonkeyPatch) -> tuple[Jobs, PortalContext]:
    client = api.client(monkeypatch)
    return Jobs(lambda _profile: client), PortalContext(
        tmp_path, PortalConfig(profile="free"), identity="a@example.com"
    )


@pytest.mark.parametrize("queue", QUEUES)
@pytest.mark.parametrize("past", [True, False], ids=["past", "short"])
def test_a_timeout_settles_a_job_from_its_bound_on(
    queue: str,
    past: bool,  # noqa: FBT001 - a parameter of the test
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, waits = QUEUES[queue]
    bound = timedelta(hours=24 + (48 if waits else 0), seconds=TIMEOUT)
    oldest = bound + timedelta(minutes=2 if past else -2)
    api = _busy({**settings, "timeout_seconds": TIMEOUT}, oldest)
    panel, ctx = _ctx(tmp_path, api, monkeypatch)
    summary, inbox, found = panel.summary(ctx), panel.inbox(ctx), panel.read_jobs(ctx, {})
    assert (found["partial"], found["uncovered"], found["settle"]) == (not past, [] if past else ["Sown often"], [])
    assert (summary.state, summary.partial) == (("ok", False) if past else ("unknown", True))
    assert [item.id for item in inbox] == ([] if past else ["unread-runs"])


@pytest.mark.parametrize("queue", QUEUES)
@pytest.mark.parametrize("timeout", [{}, {"timeout_seconds": 0}])
def test_with_no_timeout_a_job_stays_partial_and_a_timeout_would_settle_it(
    queue: str, timeout: dict[str, int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _ = QUEUES[queue]
    api = _busy({**settings, **timeout}, timedelta(days=30))
    panel, ctx = _ctx(tmp_path, api, monkeypatch)
    assert panel.summary(ctx).state == "unknown"
    assert [item.id for item in panel.inbox(ctx)] == ["unread-runs"]
    found = panel.read_jobs(ctx, {})
    assert (found["uncovered"], found["settle"]) == (["Sown often"], ["Sown often"])


def test_no_timeout_is_promised_where_none_could_settle_it(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _busy({"queue": {"enabled": False}}, timedelta(hours=20))
    found = JobsSource(api.client(monkeypatch), profile="free", bundle="demo").jobs()
    assert (found["uncovered"], found["settle"]) == (["Sown often"], [])


def test_a_run_with_no_start_is_not_the_oldest_and_a_huge_timeout_is_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _busy({"queue": {"enabled": False}, "timeout_seconds": TIMEOUT}, timedelta(days=30))
    api.runs[1][-1]["start_time"] = 0
    assert JobsSource(api.client(monkeypatch), profile="free", bundle="demo").jobs()["partial"] is True
    api = _busy({"timeout_seconds": 10**15}, timedelta(days=30))
    assert JobsSource(api.client(monkeypatch), profile="free", bundle="demo").jobs()["partial"] is True
