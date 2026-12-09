"""``--slice`` on ``run apply`` and the deployed entrypoint: the selection, its default and its refusals."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK
from bricksmith.runner import InMemoryTableIO, run_entrypoint

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        slice_mode = "sliceable"
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows()


    class ZoneVisits(OverwriteTable):
        slice_mode = "sliceable"
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows(dict(row) for row in ctx.read("raw_visits"))
"""
TOML = """
    [targets.dev]

    [slice]
    dimension = "zone"

    [slice.tables]
    raw_visits = "zone"
    zone_visits = "zone"

    [slice.defaults]
    dev = "@pilot"

    [slice.sets]
    pilot = ["east"]
"""
RAW = "main.web.raw_visits"
ZONES = "main.web.zone_visits"
RAW_ROWS = [{"zone": "east", "visits": 1}, {"zone": "west", "visits": 2}]


@pytest.fixture
def slice_cli_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("BRICKSMITH_SLICE", raising=False)
    monkeypatch.delenv("BRICKSMITH_TARGET", raising=False)
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(textwrap.dedent(TOML), encoding="utf-8")
    return tmp_path


def entrypoint(slice_cli_root: Path, *extra: str) -> tuple[int, InMemoryTableIO]:
    io = InMemoryTableIO({RAW: list(RAW_ROWS)})
    selection = ["--project", str(slice_cli_root), "--task", ZONES, "--no-upstream", "--partial", "--no-input-check"]
    return run_entrypoint([*selection, *extra], table_io=io), io


def test_a_sliced_run_writes_only_the_slice_and_names_it(
    slice_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, io = entrypoint(slice_cli_root, "--slice", "west")
    assert code == EXIT_OK
    assert io.tables[ZONES] == [{"zone": "west", "visits": 2}]
    assert io.properties[ZONES]["bricksmith.slice.values"] == "west"
    assert "slice      zone=west" in capsys.readouterr().out


def test_all_runs_everything(slice_cli_root: Path) -> None:
    code, io = entrypoint(slice_cli_root, "--slice", "all")
    assert code == EXIT_OK
    assert io.tables[ZONES] == RAW_ROWS
    assert io.properties[ZONES]["bricksmith.slice.values"] == "all"


def test_the_target_default_applies_without_a_selection(
    slice_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, io = entrypoint(slice_cli_root, "--target", "dev")
    assert code == EXIT_OK
    assert io.tables[ZONES] == [{"zone": "east", "visits": 1}]
    assert "slice      zone=east  (@pilot)" in capsys.readouterr().out


def test_the_environment_selects_when_no_argument_does(slice_cli_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRICKSMITH_SLICE", "west")
    code, io = entrypoint(slice_cli_root)
    assert code == EXIT_OK
    assert io.tables[ZONES] == [{"zone": "west", "visits": 2}]


@pytest.mark.parametrize(("extra", "message"), [(("--slice", " "), "is empty"), ((), "has no default")])
def test_an_empty_or_missing_selection_fails_before_anything_runs(
    slice_cli_root: Path, capsys: pytest.CaptureFixture[str], extra: tuple[str, ...], message: str
) -> None:
    code, io = entrypoint(slice_cli_root, *extra)
    assert code != EXIT_OK
    assert io.writes == []
    assert message in capsys.readouterr().err


def test_run_apply_accepts_the_option(slice_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", "apply", "--project", str(slice_cli_root), "--task", ZONES, "--slice", "", "--dry-run"])
    assert code != EXIT_OK
    assert "is empty" in capsys.readouterr().err
