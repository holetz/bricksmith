"""``--stage`` on ``run plan``, ``run apply`` and the deployed entrypoint: preview, staged writes and refusals."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, StalePlanError
from bricksmith.runner import InMemoryTableIO, run_entrypoint, service
from bricksmith.runner.load import LoadSheet
from bricksmith.runner.service import check_staging_rule, read_plan

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows([{"zone": "east", "visits": 1}])


    class ZoneVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows({"zone": row["zone"], "visits": row["visits"] * 10} for row in ctx.read("raw_visits"))
"""
TOML = '[staging]\nschema_suffix = "_wip"\n'
RAW, ZONES = "main.web.raw_visits", "main.web.zone_visits"
RAW_WIP, ZONES_WIP = "main.web_wip.raw_visits", "main.web_wip.zone_visits"
CONSUMED = [{"zone": "east", "visits": 0}]


@pytest.fixture
def stage_cli_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("BRICKSMITH_TARGET", raising=False)
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return tmp_path


def consumed() -> InMemoryTableIO:
    return InMemoryTableIO({RAW: list(CONSUMED), ZONES: list(CONSUMED)})


def test_run_plan_stage_lists_the_staging_names_and_writes_nothing(
    stage_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = stage_cli_root / "plan.json"
    code = main(["run", "plan", "--project", str(stage_cli_root), "--task", ZONES, "--stage", "--out", str(out)])
    text = capsys.readouterr().out
    assert code == EXIT_OK
    assert f"-> {RAW_WIP} (overwrite)  stages {RAW}" in text
    assert f"-> {ZONES_WIP} (overwrite)  stages {ZONES}" in text
    assert f"<- {RAW_WIP} (staged)" in text
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["selection"]["staging"] == {"catalog": "", "schema_suffix": "_wip"}


def test_run_plan_without_stage_is_unchanged(stage_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "plan", "--project", str(stage_cli_root), "--task", ZONES]) == EXIT_OK
    text = capsys.readouterr().out
    assert "stages" not in text
    assert "_wip" not in text


def test_a_staged_apply_writes_staging_and_names_each_table(
    stage_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    io = consumed()
    code = run_entrypoint(
        ["--project", str(stage_cli_root), "--task", ZONES, "--stage", "--no-input-check"], table_io=io
    )
    text = capsys.readouterr().out
    assert code == EXIT_OK
    assert io.tables[RAW] == CONSUMED
    assert io.tables[ZONES] == CONSUMED
    assert io.tables[ZONES_WIP] == [{"zone": "east", "visits": 10}]
    assert f"staged     {RAW} -> {RAW_WIP}" in text
    assert f"staged     {ZONES} -> {ZONES_WIP}" in text


def test_a_reviewed_staged_plan_applies_and_refuses_a_second_stage(
    stage_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = stage_cli_root / "plan.json"
    assert (
        main(["run", "plan", "--project", str(stage_cli_root), "--task", ZONES, "--stage", "--out", str(out)])
        == EXIT_OK
    )
    io = consumed()
    reviewed = ["--project", str(stage_cli_root), "--plan", str(out), "--no-input-check"]
    assert run_entrypoint(reviewed, table_io=io) == EXIT_OK
    assert io.tables[ZONES_WIP] == [{"zone": "east", "visits": 10}]
    capsys.readouterr()
    assert run_entrypoint([*reviewed, "--stage"], table_io=consumed()) == EXIT_USAGE
    assert "--stage select a new plan" in capsys.readouterr().err


def test_a_changed_staging_rule_makes_a_reviewed_plan_stale(stage_cli_root: Path) -> None:
    out = stage_cli_root / "plan.json"
    assert (
        main(["run", "plan", "--project", str(stage_cli_root), "--task", ZONES, "--stage", "--out", str(out)])
        == EXIT_OK
    )
    check_staging_rule(read_plan(str(out)), stage_cli_root)
    (stage_cli_root / "bricksmith.toml").write_text('[staging]\nschema_suffix = "_other"\n', encoding="utf-8")
    with pytest.raises(StalePlanError, match=r"\[staging\]"):
        check_staging_rule(read_plan(str(out)), stage_cli_root)
    assert run_entrypoint(["--project", str(stage_cli_root), "--plan", str(out)], table_io=consumed()) != EXIT_OK


def test_a_dry_staged_run_seeds_nothing(stage_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    io = consumed()
    code = run_entrypoint(["--project", str(stage_cli_root), "--task", ZONES, "--stage", "--dry-run"], table_io=io)
    assert code == EXIT_OK
    assert io.staged == []
    assert "staged     " not in capsys.readouterr().out


def staged_sheet(stage_cli_root: Path) -> Path:
    plan = stage_cli_root / "plan.json"
    assert (
        main(["run", "plan", "--project", str(stage_cli_root), "--task", ZONES, "--stage", "--out", str(plan)])
        == EXIT_OK
    )
    sheet = stage_cli_root / "sheet.json"
    loaded = LoadSheet("run", "fits", (), (read_plan(str(plan)),), ceiling_seconds=600)
    sheet.write_text(loaded.to_json(), encoding="utf-8")
    return sheet


def restage(stage_cli_root: Path) -> None:
    (stage_cli_root / "bricksmith.toml").write_text('[staging]\nschema_suffix = "_other"\n', encoding="utf-8")


def test_a_staged_load_sheet_applies_while_the_staging_rule_holds(stage_cli_root: Path) -> None:
    sheet = staged_sheet(stage_cli_root)
    io = consumed()
    assert (
        run_entrypoint(["--project", str(stage_cli_root), "--sheet", str(sheet), "--no-input-check"], table_io=io)
        == EXIT_OK
    )
    assert io.tables[ZONES_WIP] == [{"zone": "east", "visits": 10}]


def test_a_changed_staging_rule_makes_a_staged_load_sheet_stale(
    stage_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = staged_sheet(stage_cli_root)
    restage(stage_cli_root)
    capsys.readouterr()
    io = consumed()
    code = run_entrypoint(["--project", str(stage_cli_root), "--sheet", str(sheet), "--no-input-check"], table_io=io)
    assert code == StalePlanError.exit_code
    assert "stale_plan" in capsys.readouterr().err
    assert set(io.tables) == {RAW, ZONES}
    applied = consumed()
    monkeypatch.setattr(service, "default_table_io", lambda *_args, **_kwargs: applied)
    args = ["run", "apply", "--project", str(stage_cli_root), "--sheet", str(sheet), "--no-input-check"]
    assert main(args) == StalePlanError.exit_code
    assert "stale_plan" in capsys.readouterr().err
    assert set(applied.tables) == {RAW, ZONES}


def test_stage_does_not_combine_with_a_load_sheet(stage_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sheet = staged_sheet(stage_cli_root)
    capsys.readouterr()
    args = ["--project", str(stage_cli_root), "--sheet", str(sheet), "--stage", "--no-input-check"]
    assert run_entrypoint(args, table_io=consumed()) == EXIT_USAGE
    assert "--stage" in capsys.readouterr().err


def test_run_submit_refuses_a_stale_staged_load_sheet_before_any_remote_call(
    stage_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = staged_sheet(stage_cli_root)
    restage(stage_cli_root)
    capsys.readouterr()

    def prepare(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a stale sheet reached prepare_submit")

    monkeypatch.setattr("bricksmith.runner.submit.prepare_submit", prepare)
    args = ["run", "submit", "--project", str(stage_cli_root), "--target", "dev", "--sheet", str(sheet), "--apply"]
    assert main(args) == StalePlanError.exit_code
    assert "stale_plan" in capsys.readouterr().err
