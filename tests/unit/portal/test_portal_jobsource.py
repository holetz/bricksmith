"""The jobs source over a fake Jobs API: bundle jobs, runs, 24-hour failures, next schedule, run-now and repair."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.portal.jobsource import JobsSource, bundle_name, next_fire, run_state

if TYPE_CHECKING:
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

    def list(self, *, expand_tasks: bool) -> list[NS]:
        assert expand_tasks is False
        return self.jobs

    def list_runs(self, *, job_id: int, limit: int, expand_tasks: bool) -> list[NS]:
        assert not expand_tasks
        return self.runs[job_id][:limit]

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


def test_without_a_bundle_every_job_is_listed_up_to_the_cap() -> None:
    source = JobsSource(NS(jobs=Jobs()), profile="free", now=lambda: NOW, cap=3)
    found = source.jobs()
    assert len(found["jobs"]) == 3
    assert found["capped"] is True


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
    assert found["last_state"] == "never-run"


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
