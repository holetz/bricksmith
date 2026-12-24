"""The jobs read through the SDK's own client: which requests a refresh makes, whatever the size of a job."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bricksmith.portal.jobsource import JobsSource
from tests.fixtures.jobs_api import JobsApi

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
