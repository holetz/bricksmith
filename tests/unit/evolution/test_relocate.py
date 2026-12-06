"""Table relocation: map parsing, planning, the running-job check and a verified, resumable apply (fake Spark)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.evolution.relocate import (
    BLOCKED,
    CONFLICT,
    COPY,
    DONE,
    MISSING,
    PARTIAL,
    PENDING,
    RENAME,
    Journal,
    RelocationBlockedError,
    RelocationSpecError,
    RelocationVerificationError,
    apply_relocation,
    default_journal,
    load_relocation_map,
    parse_relocation_map,
    plan_live,
    plan_relocation,
    running_dependents,
)

if TYPE_CHECKING:
    from pathlib import Path


def _name(text: str) -> str:
    return text.replace("`", "").lower()


@dataclass
class Table:
    rows: int
    versions: list[int] = field(default_factory=lambda: [0, 1])


class FakeSpark:
    """Tables as row counts and version lists; understands exactly the SQL relocation issues."""

    def __init__(self, tables: dict[str, int]) -> None:
        self.tables = {k.lower(): Table(v) for k, v in tables.items()}
        self.statements: list[str] = []
        self.fail_on: str | None = None
        self.catalog = self

    def tableExists(self, name: str) -> bool:  # noqa: N802 - Spark's API
        return name.lower() in self.tables

    def sql(self, statement: str) -> FakeSpark:
        self.statements.append(statement)
        if self.fail_on and self.fail_on in statement:
            msg = "injected failure"
            raise RuntimeError(msg)
        self._result: list[Any] = []
        if m := re.fullmatch(r"SELECT COUNT\(\*\) FROM (\S+)", statement):
            self._result = [(self.tables[_name(m[1])].rows,)]
        elif m := re.fullmatch(r"DESCRIBE HISTORY (\S+)( LIMIT 1)?", statement):
            versions = sorted(self.tables[_name(m[1])].versions, reverse=True)
            self._result = [{"version": v} for v in (versions[:1] if m[2] else versions)]
        elif m := re.fullmatch(r"ALTER TABLE (\S+) RENAME TO (\S+)", statement):
            self.tables[_name(m[2])] = self.tables.pop(_name(m[1]))
        elif m := re.fullmatch(r"CREATE TABLE (\S+) DEEP CLONE (\S+)", statement):
            self.tables[_name(m[1])] = Table(self.tables[_name(m[2])].rows, [0])
        elif m := re.fullmatch(r"DROP TABLE (\S+)", statement):
            del self.tables[_name(m[1])]
        else:
            raise AssertionError(statement)
        return self

    def collect(self) -> list[Any]:
        return self._result

    @property
    def changes(self) -> list[str]:
        return [s for s in self.statements if not s.startswith(("SELECT", "DESCRIBE"))]


def relocation(**extra: Any) -> Any:  # noqa: ANN401
    moves = extra.pop("moves", {"c.s.orders": "c.s.orders_v2", "c.s.items": "c.t.items"})
    return parse_relocation_map({"moves": moves, **extra})


def live_plan(spark: FakeSpark, reloc: Any, journal: Journal | None = None, workspace: Any = None) -> Any:  # noqa: ANN401
    return plan_live(spark, reloc, workspace=workspace or FakeWorkspace([]), journal=journal)


# --- parsing ---------------------------------------------------------------------------------------------------------


def test_strategy_is_rename_inside_a_catalog_and_copy_across() -> None:
    reloc = relocation(moves={"c.s.a": "c.t.b", "c.s.x": "d.s.x"})
    assert [m.strategy for m in reloc.moves] == [RENAME, COPY]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"moves": {}}, "non-empty"),
        ({"moves": {"s.a": "c.s.b"}}, "three-part"),
        ({"moves": {"c.s.a": "c.s.b", "c.s.x": "c.s.B"}}, "share a target"),
        ({"moves": {"c.s.a": "c.s.b", "c.s.b": "c.s.c"}}, "chained"),
        ({"moves": {"c.s.a": "C.S.A"}}, "itself"),
        ({"moves": {"c.s.a": "c.s.b"}, "extra": 1}, "unknown"),
        ({"moves": {"c.s.a": "c.s.b"}, "watch_jobs": "nightly"}, "watch_jobs"),
        ({"moves": {"c.s.a": 3}}, "table name"),
    ],
)
def test_malformed_maps_are_refused(data: dict[str, Any], message: str) -> None:
    with pytest.raises(RelocationSpecError, match=message):
        parse_relocation_map(data)


def test_load_toml_and_json_maps(tmp_path: Path) -> None:
    toml = tmp_path / "moves.toml"
    toml.write_text('allow_copy = true\nwatch_jobs = ["nightly"]\n[moves]\n"c.s.a" = "d.s.a"\n', "utf-8")
    loaded = load_relocation_map(toml)
    assert loaded.allow_copy
    assert loaded.watch_jobs == ("nightly",)
    assert loaded.moves[0].target == "d.s.a"
    js = tmp_path / "moves.json"
    js.write_text('{"moves": {"c.s.a": "c.s.b"}}', "utf-8")
    assert load_relocation_map(js).moves[0].strategy == RENAME
    assert default_journal(toml) == tmp_path / "moves.journal.json"
    with pytest.raises(RelocationSpecError, match="cannot read"):
        load_relocation_map(tmp_path / "absent.toml")


# --- planning --------------------------------------------------------------------------------------------------------


def test_plan_states_from_the_catalog() -> None:
    reloc = relocation(
        moves={"c.s.a": "c.s.a2", "c.s.b": "c.s.b2", "c.s.c": "c.s.c2", "c.s.d": "c.s.d2", "c.s.e": "x.s.e"}
    )
    present = {"c.s.a", "c.s.b2", "c.s.c", "c.s.c2", "c.s.e"}
    plan = plan_relocation(reloc, lambda n: n in present)
    assert [s.state for s in plan.steps] == [PENDING, DONE, CONFLICT, MISSING, BLOCKED]
    assert not plan.ok
    assert len(plan.refusals) == 3
    assert plan.steps[4].history == "lost"
    assert plan.steps[0].history == "kept"
    assert "allow_copy" in plan.to_text()


def test_plan_without_a_job_check_refuses() -> None:
    plan = plan_relocation(relocation(moves={"c.s.a": "c.s.b"}), lambda n: n == "c.s.a", running=None)
    assert not plan.jobs_checked
    assert not plan.ok
    assert plan.to_dict()["refusals"] == ["running jobs could not be checked (no workspace client)"]


def test_live_plan_lists_rows_and_version_and_changes_nothing() -> None:
    spark = FakeSpark({"c.s.orders": 5, "c.s.items": 3})
    plan = live_plan(spark, relocation())
    assert plan.ok
    assert [(s.rows, s.version) for s in plan.steps] == [(5, 1), (3, 1)]
    assert spark.changes == []


# --- running jobs ----------------------------------------------------------------------------------------------------


@dataclass
class Run:
    job_id: int
    run_id: int


@dataclass
class Settings:
    data: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return self.data


@dataclass
class Job:
    settings: Settings


class FakeJobs:
    def __init__(self, runs: list[Run], jobs: dict[int, dict[str, Any]]) -> None:
        self.runs, self.jobs, self.calls = runs, jobs, []

    def list_runs(self, *, active_only: bool) -> list[Run]:
        assert active_only
        return self.runs

    def get(self, job_id: int) -> Job:
        self.calls.append(job_id)
        return Job(Settings(self.jobs[job_id]))


class FakeWorkspace:
    def __init__(self, runs: list[Run], jobs: dict[int, dict[str, Any]] | None = None) -> None:
        self.jobs = FakeJobs(runs, jobs or {})


def test_running_jobs_that_reference_a_moved_name_refuse_apply() -> None:
    workspace = FakeWorkspace(
        [Run(1, 10), Run(1, 11), Run(2, 20), Run(3, 30), Run(4, 40)],
        {
            1: {"name": "load", "parameters": [{"default": "C.S.ORDERS"}]},
            2: {"name": "other", "tasks": [{"sql": "select * from c.s.orders_history"}]},
            3: {"name": "nightly"},
            4: {"name": "ticked", "query": "from `c`.`t`.`items`"},
        },
    )
    reloc = relocation(watch_jobs=["Nightly"])
    found = running_dependents(workspace, reloc)
    assert [(j.job_id, j.matched) for j in found] == [
        (1, ("c.s.orders",)),
        (3, ("watch_jobs:nightly",)),
        (4, ("c.t.items",)),
    ]
    assert workspace.jobs.calls == [1, 2, 3, 4]
    spark = FakeSpark({"c.s.orders": 5, "c.s.items": 3})
    plan = live_plan(spark, reloc, workspace=workspace)
    assert not plan.ok
    assert "job load (run 10)" in plan.refusals[0]
    with pytest.raises(RelocationBlockedError, match="nothing was changed"):
        apply_relocation(spark, plan, Journal())
    assert spark.changes == []


# --- apply -----------------------------------------------------------------------------------------------------------


def test_apply_renames_verifies_and_rerun_is_a_noop(tmp_path: Path) -> None:
    spark = FakeSpark({"c.s.orders": 5, "c.s.items": 3})
    reloc = relocation()
    journal = Journal.read(tmp_path / "j.json")
    ran = apply_relocation(spark, live_plan(spark, reloc, journal), journal)
    assert [s.source for s in ran] == ["c.s.orders", "c.s.items"]
    assert set(spark.tables) == {"c.s.orders_v2", "c.t.items"}
    assert spark.changes == [
        "ALTER TABLE `c`.`s`.`orders` RENAME TO `c`.`s`.`orders_v2`",
        "ALTER TABLE `c`.`s`.`items` RENAME TO `c`.`t`.`items`",
    ]
    stored = Journal.read(tmp_path / "j.json")
    assert stored.entries["c.s.orders"] == {
        "source": "c.s.orders", "target": "c.s.orders_v2", "strategy": RENAME, "rows": 5, "version": 1,
        "step": "verified",
    }  # fmt: skip
    again = live_plan(spark, reloc, stored)
    assert [s.state for s in again.steps] == [DONE, DONE]
    assert again.ok
    assert apply_relocation(spark, again, stored) == ()


def test_a_failure_resumes_without_repeating_finished_moves(tmp_path: Path) -> None:
    spark = FakeSpark({"c.s.orders": 5, "c.s.items": 3})
    reloc = relocation()
    path = tmp_path / "j.json"
    spark.fail_on = "RENAME TO `c`.`t`.`items`"
    with pytest.raises(RuntimeError, match="injected"):
        apply_relocation(spark, live_plan(spark, reloc, Journal.read(path)), Journal.read(path))
    assert Journal.read(path).entries["c.s.items"]["step"] == "started"
    spark.fail_on = None
    spark.statements.clear()
    journal = Journal.read(path)
    plan = live_plan(spark, reloc, journal)
    assert [s.state for s in plan.steps] == [DONE, PENDING]
    apply_relocation(spark, plan, journal)
    assert spark.changes == ["ALTER TABLE `c`.`s`.`items` RENAME TO `c`.`t`.`items`"]


def test_a_rename_that_lost_rows_or_history_fails_verification(tmp_path: Path) -> None:
    spark = FakeSpark({"c.s.orders": 5})
    reloc = relocation(moves={"c.s.orders": "c.s.orders_v2"})
    journal = Journal.read(tmp_path / "j.json")
    plan = live_plan(spark, reloc, journal)
    real = spark.sql

    def lossy(statement: str) -> FakeSpark:
        result = real(statement)
        if "RENAME TO" in statement:
            spark.tables["c.s.orders_v2"].rows = 4
        return result

    spark.sql = lossy  # type: ignore[method-assign]
    with pytest.raises(RelocationVerificationError, match="4 rows after the move, 5 before"):
        apply_relocation(spark, plan, journal)
    assert Journal.read(tmp_path / "j.json").entries["c.s.orders"]["step"] == "moved"
    spark.sql = real  # type: ignore[method-assign]
    spark.tables["c.s.orders_v2"] = Table(5, [7])
    resumed = live_plan(spark, reloc, Journal.read(tmp_path / "j.json"))
    assert resumed.steps[0].state == PARTIAL
    with pytest.raises(RelocationVerificationError, match="no longer holds version 1"):
        apply_relocation(spark, resumed, Journal.read(tmp_path / "j.json"))


def test_a_copy_clones_verifies_and_drops_and_resumes_after_the_clone(tmp_path: Path) -> None:
    spark = FakeSpark({"c.s.a": 4, "c.s.b": 2})
    reloc = relocation(moves={"c.s.a": "d.s.a", "c.s.b": "d.s.b"}, allow_copy=True)
    path = tmp_path / "j.json"
    spark.fail_on = "DROP TABLE `c`.`s`.`a`"
    with pytest.raises(RuntimeError):
        apply_relocation(spark, live_plan(spark, reloc, Journal.read(path)), Journal.read(path))
    spark.fail_on = None
    spark.statements.clear()
    plan = live_plan(spark, reloc, Journal.read(path))
    assert [s.state for s in plan.steps] == [PARTIAL, PENDING]
    apply_relocation(spark, plan, Journal.read(path))
    assert spark.changes == [
        "DROP TABLE `c`.`s`.`a`",
        "CREATE TABLE `d`.`s`.`b` DEEP CLONE `c`.`s`.`b`",
        "DROP TABLE `c`.`s`.`b`",
    ]
    assert set(spark.tables) == {"d.s.a", "d.s.b"}


def test_a_copy_without_allow_copy_is_blocked() -> None:
    spark = FakeSpark({"c.s.a": 4})
    plan = live_plan(spark, relocation(moves={"c.s.a": "d.s.a"}))
    assert plan.steps[0].state == BLOCKED
    with pytest.raises(RelocationBlockedError):
        apply_relocation(spark, plan, Journal())
    assert spark.changes == []


def test_a_journal_for_another_target_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "j.json"
    path.write_text('{"moves": {"c.s.a": {"source": "c.s.a", "target": "c.s.z", "step": "moved"}}}', "utf-8")
    plan = plan_relocation(relocation(moves={"c.s.a": "c.s.b"}), lambda n: n == "c.s.b", journal=Journal.read(path))
    assert plan.steps[0].state == DONE
    path.write_text("not json", "utf-8")
    with pytest.raises(RelocationSpecError, match="cannot read journal"):
        Journal.read(path)


# --- command line ----------------------------------------------------------------------------------------------------


def test_relocate_command_previews_then_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json  # noqa: PLC0415

    from bricksmith.cli.main import main  # noqa: PLC0415

    spark = FakeSpark({"c.s.orders": 5, "c.s.items": 3})
    monkeypatch.setattr("bricksmith.evolution.cli._relocation_clients", lambda _args: (spark, FakeWorkspace([])))
    path = tmp_path / "moves.toml"
    path.write_text('[moves]\n"c.s.orders" = "c.s.orders_v2"\n"c.s.items" = "c.t.items"\n', "utf-8")
    assert main(["schema", "relocate", str(path)]) == 0
    assert "preview only" in capsys.readouterr().out
    assert spark.changes == []
    assert not (tmp_path / "moves.journal.json").exists()
    assert main(["schema", "relocate", str(path), "--apply", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] == ["c.s.orders -> c.s.orders_v2", "c.s.items -> c.t.items"]
    assert payload["journal"] == str(tmp_path / "moves.journal.json")
    assert set(spark.tables) == {"c.s.orders_v2", "c.t.items"}


def test_relocate_command_exits_4_on_a_refused_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bricksmith.cli.main import main  # noqa: PLC0415

    spark = FakeSpark({"c.s.a": 1, "d.s.a": 1})
    monkeypatch.setattr("bricksmith.evolution.cli._relocation_clients", lambda _args: (spark, FakeWorkspace([])))
    path = tmp_path / "moves.json"
    path.write_text('{"moves": {"c.s.a": "d.s.a"}, "allow_copy": true}', "utf-8")
    assert main(["schema", "relocate", str(path), "--apply", "--journal", str(tmp_path / "j.json")]) == 4
    assert "refused" in capsys.readouterr().out
    assert spark.changes == []
