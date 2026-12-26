"""The jobs source over a fake Jobs API: bundle jobs, runs, 24-hour failures, next schedule, run-now and repair."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.portal.jobsource import RUNS_READ, JobsSource, bundle_name, job_link, job_shape, next_fire, run_state

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NS = SimpleNamespace
NOW = datetime(2026, 3, 4, 10, 0, 0, tzinfo=UTC)  # a Wednesday


def _ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def run(run_id: int, job_id: int, life: str, result: str | None, hours_ago: float, **extra: Any) -> NS:  # noqa: ANN401
    start = NOW - timedelta(hours=hours_ago)
    return NS(
        run_id=run_id, job_id=job_id, state=NS(life_cycle_state=NS(value=life), result_state=result,
                                               state_message=extra.pop("message", "")),
        start_time=_ms(start), end_time=_ms(start + timedelta(minutes=5)), trigger=NS(value="PERIODIC"),
        run_page_url=f"https://example.invalid/run/{run_id}", **extra,
    )  # fmt: skip


def job(job_id: int, name: str, bundle: str | None, schedule: NS | None = None) -> NS:
    deployment = NS(kind="BUNDLE", metadata_file_path=f"/Workspace/Users/u/.bundle/{bundle}/dev/state/metadata.json")
    return NS(job_id=job_id, settings=NS(name=name, schedule=schedule, deployment=deployment if bundle else None))


class Jobs:
    def __init__(self) -> None:
        self.jobs = [
            job(
                1,
                "Daily load",
                "demo",
                NS(
                    quartz_cron_expression="0 30 6 * * ?",
                    timezone_id="America/Sao_Paulo",
                    pause_status=NS(value="UNPAUSED"),
                ),
            ),
            job(
                2,
                "Hourly refresh",
                "demo",
                NS(quartz_cron_expression="0 0 * * * ?", timezone_id="UTC", pause_status="PAUSED"),
            ),
            job(3, "Other bundle job", "other"),
            job(4, "Hand-made job", None),
        ]
        self.runs = {
            1: [
                run(11, 1, "TERMINATED", "FAILED", 2, message="task clean failed"),
                run(10, 1, "TERMINATED", "SUCCESS", 26),
            ],
            2: [run(21, 2, "RUNNING", None, 0.2), run(20, 2, "TERMINATED", "FAILED", 30)],
            3: [],
            4: [],
        }
        self.started: list[tuple[str, int]] = []
        self.calls: list[str] = []

    def list(self, *, expand_tasks: bool) -> list[NS]:
        assert expand_tasks is True
        self.calls.append("list")
        return self.jobs

    def get(self, *, job_id: int) -> NS:
        self.calls.append("get")
        found = next(j for j in self.jobs if j.job_id == job_id)
        return NS(**vars(found), run_as_user_name="loader@example.com")

    def list_runs(self, *, job_id: int, limit: int, expand_tasks: bool) -> Iterator[NS]:
        assert not expand_tasks
        self.calls.append("list_runs")
        assert 0 < limit <= 25  # the size of a page; the SDK goes on to the next page by itself
        return iter(self.runs[job_id])

    def run_now(self, *, job_id: int) -> NS:
        self.started.append(("run-now", job_id))
        return NS(run_id=99)

    def repair_run(self, *, run_id: int, rerun_all_failed_tasks: bool) -> NS:
        assert rerun_all_failed_tasks
        self.started.append(("repair", run_id))
        return NS(repair_id=7)


@pytest.fixture
def source() -> JobsSource:
    return JobsSource(NS(jobs=Jobs()), profile="free", bundle="demo", now=lambda: NOW)


def test_jobs_lists_the_bundle_jobs_with_runs_schedule_and_24_hour_failures(source: JobsSource) -> None:
    found = source.jobs()
    assert [j["name"] for j in found["jobs"]] == ["Daily load", "Hourly refresh"]
    daily, hourly = found["jobs"]
    assert daily["last_state"] == "failed"
    assert [r["run_id"] for r in daily["runs"]] == [11, 10]
    assert daily["runs"][0]["message"] == "task clean failed"
    assert daily["runs"][0]["trigger"] == "periodic"
    assert daily["schedule"] == {
        "expression": "0 30 6 * * ?", "timezone": "America/Sao_Paulo", "paused": False,
        "next": "2026-03-05T09:30:00+00:00", "note": "",
    }  # fmt: skip
    assert hourly["schedule"]["paused"] is True
    assert hourly["schedule"]["next"] == ""
    assert hourly["last_state"] == "running"
    assert daily["command"] == "databricks jobs run-now 1 --profile free"
    assert [f["run_id"] for f in found["failures"]] == [11]
    assert found["failures"][0]["job_name"] == "Daily load"
    assert found["failures"][0]["repair"] == "databricks jobs repair-run 11 --rerun-all-failed-tasks --profile free"
    assert (found["running"], found["capped"], found["bundle"]) == (1, False, "demo")


def _one(runs: list[NS], **settings: Any) -> dict[str, Any]:  # noqa: ANN401
    """Read a workspace whose only job, a night watering, has ``runs``, newest first."""
    jobs = Jobs()
    jobs.jobs = [job(7, "Night watering", None)]
    vars(jobs.jobs[0].settings).update(settings)
    jobs.runs = {7: runs}
    return JobsSource(NS(jobs=jobs), profile="free", now=lambda: NOW).jobs()


def test_a_failure_followed_by_more_runs_than_are_shown_still_counts() -> None:
    later = [run(100 - n, 7, "TERMINATED", "SUCCESS", n + 1) for n in range(6)]
    found = _one([*later, run(50, 7, "TERMINATED", "FAILED", 20), run(49, 7, "TERMINATED", "SUCCESS", 40)])
    assert [f["run_id"] for f in found["failures"]] == [50]
    assert len(found["jobs"][0]["runs"]) == 5
    assert (found["partial"], found["uncovered"]) == (False, [])


def test_a_failure_counts_by_when_the_run_ended() -> None:
    long = run(50, 7, "TERMINATED", "FAILED", 30)
    long.end_time = _ms(NOW - timedelta(hours=1))
    assert [f["run_id"] for f in _one([long])["failures"]] == [50]
    endless = run(51, 7, "INTERNAL_ERROR", None, 2)
    endless.end_time = 0  # no end recorded: the start is all there is
    assert [f["run_id"] for f in _one([endless])["failures"]] == [51]
    assert _one([run(52, 7, "TERMINATED", "FAILED", 26)])["failures"] == []


def test_a_job_is_read_on_only_until_its_runs_cover_the_window() -> None:
    daily = [run(500 - n, 7, "TERMINATED", "SUCCESS", 24 * n + 1) for n in range(200)]
    read: list[int] = []

    def count(runs: list[NS]) -> Any:  # noqa: ANN401 - a lazy listing, as the SDK's
        for item in runs:
            read.append(item.run_id)
            yield item

    assert _one(count(daily))["partial"] is False
    assert len(read) == 25  # one page, the call that read five
    read.clear()
    busy = [run(900 - n, 7, "TERMINATED", "SUCCESS", n * 0.5) for n in range(200)]
    assert _one(count(busy))["partial"] is False
    assert len(read) == 50  # 48 runs a day: read on until a run ended before the window
    read.clear()
    found = _one(count([run(900 - n, 7, "TERMINATED", "SUCCESS", n * 0.1) for n in range(400)]))
    assert (found["partial"], found["uncovered"], len(read)) == (True, ["Night watering"], RUNS_READ)


def test_skipped_runs_and_jobs_that_overlap_prove_nothing_about_older_runs() -> None:
    long = run(50, 7, "TERMINATED", "FAILED", 60)
    long.end_time = _ms(NOW - timedelta(hours=1))
    skipped = [run(900 - n, 7, "SKIPPED", None, n + 1) for n in range(50)]  # each found the long run going
    assert [f["run_id"] for f in _one([*skipped, long])["failures"]] == [50]
    beside = [run(900 - n, 7, "TERMINATED", "SUCCESS", n + 1) for n in range(50)]
    assert [f["run_id"] for f in _one([*beside, long], max_concurrent_runs=2)["failures"]] == [50]


def test_without_a_bundle_every_job_is_listed_up_to_the_cap() -> None:
    source = JobsSource(NS(jobs=Jobs()), profile="free", now=lambda: NOW, cap=3)
    found = source.jobs()
    assert len(found["jobs"]) == 3
    assert (found["capped"], found["partial"], found["uncovered"]) == (True, True, [])


def test_run_now_and_repair_start_without_waiting_and_carry_the_command(source: JobsSource) -> None:
    assert source.run_now(1) == {"job_id": 1, "run_id": 99, "command": "databricks jobs run-now 1 --profile free"}
    assert source.repair(11) == {
        "run_id": 11, "repair_id": 7,
        "command": "databricks jobs repair-run 11 --rerun-all-failed-tasks --profile free",
    }  # fmt: skip
    assert source.workspace.jobs.started == [("run-now", 1), ("repair", 11)]


@pytest.mark.parametrize(
    ("life", "result", "state"),
    [
        ("RUNNING", None, "running"), ("QUEUED", None, "running"), ("TERMINATED", "SUCCESS", "succeeded"),
        ("TERMINATED", "FAILED", "failed"), ("TERMINATED", "TIMEDOUT", "failed"), ("INTERNAL_ERROR", None, "failed"),
        ("TERMINATED", "CANCELED", "canceled"), ("SKIPPED", None, "skipped"),
        ("TERMINATED", "SUCCESS_WITH_FAILURES", "failed"),
    ],
)  # fmt: skip
def test_run_state_maps_life_cycle_and_result(life: str, result: str | None, state: str) -> None:
    assert run_state(NS(state=NS(life_cycle_state=life, result_state=result))) == state


@pytest.mark.parametrize(
    ("expression", "zone", "expected"),
    [
        ("0 30 6 * * ?", "America/Sao_Paulo", "2026-03-05T09:30:00+00:00"),
        ("0 0 * * * ?", "UTC", "2026-03-04T11:00:00+00:00"),
        ("0 0/15 * * * ?", "UTC", "2026-03-04T10:15:00+00:00"),
        ("0 0 8 ? * MON-FRI", "UTC", "2026-03-05T08:00:00+00:00"),
        ("0 0 8 ? * 1", "UTC", "2026-03-08T08:00:00+00:00"),
        ("0 0 0 1 JAN,JUL ?", "UTC", "2026-07-01T00:00:00+00:00"),
        ("30 0 10 4 3 ? *", "UTC", "2026-03-04T10:00:30+00:00"),
        ("0 0 2 29 2 ?", "UTC", "2028-02-29T02:00:00+00:00"),
    ],
)
def test_next_fire_evaluates_quartz_expressions_in_their_time_zone(expression: str, zone: str, expected: str) -> None:
    assert next_fire(expression, zone, NOW).isoformat() == expected


@pytest.mark.parametrize(
    ("expression", "zone", "message"),
    [
        ("0 0 12 L * ?", "UTC", "not evaluated"), ("0 0 12 ? * 6#3", "UTC", "not evaluated"),
        ("0 0 12 * *", "UTC", "6 or 7 fields"), ("0 0 25 * * ?", "UTC", "out of range"),
        ("0 0 12 * * ?", "Mars/Olympus", "unknown time zone"), ("0 0 12 * * ? 2030", "UTC", "year"),
        ("0 0 12 31 2 ?", "UTC", "never fires"), ("0 0/x * * * ?", "UTC", "step"), ("0 0 12 * FOO ?", "UTC", "value"),
    ],
)  # fmt: skip
def test_next_fire_refuses_what_it_cannot_evaluate(expression: str, zone: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        next_fire(expression, zone, NOW)


def test_an_unsupported_schedule_is_a_note_never_a_wrong_time() -> None:
    jobs = Jobs()
    jobs.jobs = [job(5, "Odd", None, NS(quartz_cron_expression="0 0 12 L * ?", timezone_id="UTC", pause_status=None))]
    jobs.runs[5] = []
    found = JobsSource(NS(jobs=jobs), profile="free", now=lambda: NOW).jobs()["jobs"][0]
    assert found["schedule"]["next"] == ""
    assert "not evaluated" in found["schedule"]["note"]
    assert found["last_state"] == "no-run"


def test_bundle_name_reads_databricks_yml_without_yaml(tmp_path: Path) -> None:
    assert bundle_name(tmp_path) is None
    (tmp_path / "databricks.yml").write_text(
        '# a bundle\nvariables:\n  name: not-this\nbundle:\n  # comment\n  name: "demo_project"  # the name\n'
        "targets:\n  dev:\n    name: nope\n",
        encoding="utf-8",
    )
    assert bundle_name(tmp_path) == "demo_project"
    (tmp_path / "databricks.yml").write_text("bundle:\n  uuid: x\nresources:\n  name: no\n", encoding="utf-8")
    assert bundle_name(tmp_path) is None


def _task(**kind: Any) -> NS:  # noqa: ANN401
    return NS(**kind)


NOTEBOOK = _task(notebook_task=NS(warehouse_id=None))
ON_CLUSTER = _task(job_cluster_key="small", notebook_task=NS(warehouse_id=None))
ON_EXISTING = _task(existing_cluster_id="c-1", spark_python_task=NS())
QUERY = _task(sql_task=NS(warehouse_id="w"))
CLUSTERS = [NS(job_cluster_key="small", new_cluster=NS()), NS(job_cluster_key="elastic", serverless_compute=NS())]


@pytest.mark.parametrize(
    ("tasks", "kind", "other"),
    [
        ([NOTEBOOK, _task(python_wheel_task=NS())], "serverless", 0),
        ([ON_CLUSTER, ON_CLUSTER], "job cluster", 0),
        ([_task(new_cluster=NS(), notebook_task=NS())], "job cluster", 0),
        ([_task(job_cluster_key="elastic", notebook_task=NS())], "serverless", 0),
        ([ON_EXISTING], "existing cluster", 0),
        ([ON_CLUSTER, NOTEBOOK], "mixed", 0),
        ([ON_CLUSTER, QUERY], "job cluster", 1),
        ([_task(for_each_task=NS(task=ON_EXISTING))], "existing cluster", 0),
        ([_task(notebook_task=NS(warehouse_id="w")), QUERY, _task(condition_task=NS())], "", 3),
        ([], "", 0),
    ],
)
def test_the_compute_kind_comes_from_what_the_tasks_name(tasks: list[NS], kind: str, other: int) -> None:
    found = job_shape(NS(settings=NS(tasks=tasks, job_clusters=CLUSTERS)))
    assert found["compute"] == {"kind": kind, "other": other, "partial": False}
    assert found["tasks"] == {"count": len(tasks), "partial": False}


def test_a_job_with_more_than_100_tasks_is_a_floor() -> None:
    settings = NS(tasks=[NOTEBOOK] * 99 + [_task(job_cluster_key="unread", notebook_task=NS())], job_clusters=[])
    found = job_shape(NS(settings=settings, has_more=True))
    assert found["tasks"] == {"count": 100, "partial": True}
    assert found["compute"] == {"kind": "serverless", "other": 1, "partial": True}
    exact = job_shape(NS(settings=NS(tasks=[NOTEBOOK], job_clusters=[]), has_more=True))
    assert exact["tasks"] == {"count": 1, "partial": False}


def test_creator_and_parameters_are_read_and_a_secret_shows_its_name_only() -> None:
    parameters = [
        NS(name="region", default="north"), NS(name="api_token", default="abc123"), NS(name="note", default=""),
        NS(name="source", default="postgres://ana:hunter2@db.example.invalid/seeds"),
    ]  # fmt: skip
    found = job_shape(NS(creator_user_name="ana@example.com", settings=NS(parameters=parameters)))
    assert found["creator"] == "ana@example.com"
    shown = {p["name"]: p["default"] for p in found["parameters"]}
    assert (shown["region"], shown["api_token"], shown["note"]) == ("north", None, "")
    assert "hunter2" not in shown["source"]
    assert found["parameters_partial"] is False
    nothing = job_shape(NS(settings=None))
    assert (nothing["creator"], nothing["parameters"], nothing["tasks"]["count"]) == ("", [], 0)


def test_the_list_is_read_without_the_sdk_installed(source: JobsSource, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "databricks.sdk.service.jobs", None)  # the import then raises
    assert [j["name"] for j in source.jobs()["jobs"]] == ["Daily load", "Hourly refresh"]


def test_one_read_lists_once_and_run_as_asks_for_one_job_of_the_bundle(source: JobsSource) -> None:
    fake = source.workspace.jobs
    source.jobs()
    assert fake.calls == ["list", "list_runs", "list_runs"]
    fake.calls.clear()
    assert source.run_as(1) == "loader@example.com"
    assert source.run_as(3) is None  # another bundle's job
    assert fake.calls == ["get", "get"]


def test_every_run_read_of_the_window_is_kept_for_the_day(source: JobsSource) -> None:
    recent = source.jobs()["recent"]
    assert recent["since"] == "2026-03-03T10:00:00+00:00"
    assert recent["floors"] == []
    assert [(r["job"], r["run_id"], r["state"]) for r in recent["runs"]] == [
        ("Daily load", 11, "failed"), ("Hourly refresh", 21, "running"),
    ]  # fmt: skip
    assert recent["runs"][0]["started"] == "2026-03-04T08:00:00+00:00"
    assert recent["runs"][0]["ended"] == "2026-03-04T08:05:00+00:00"


def test_a_job_with_more_runs_than_are_read_says_from_when_they_are_known() -> None:
    found = _one([run(n, 1, "TERMINATED", "SUCCESS", n / 20) for n in range(1, 300)])["recent"]
    assert len(found["runs"]) == RUNS_READ  # more than the five each job shows
    oldest = (NOW - timedelta(hours=RUNS_READ / 20)).isoformat(timespec="seconds")
    assert [f["since"] for f in found["floors"]] == [oldest]


@pytest.mark.parametrize(
    ("job_id", "link"),
    [(7, "#/jobs/7"), (10**30, f"#/jobs/{10**30}"), (0, "#/jobs"), (-1, "#/jobs"), (None, "#/jobs"), (True, "#/jobs"),
     ("7", "#/jobs")],
)  # fmt: skip
def test_only_an_id_has_an_address_of_its_own(job_id: object, link: str) -> None:
    assert job_link(job_id) == link
