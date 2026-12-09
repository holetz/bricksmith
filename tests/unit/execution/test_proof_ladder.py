"""The proof ladder: a paid load needs a plan proof and a slice proof for the same revision, or a waiver."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError
from bricksmith.runner import InMemoryTableIO, proof, service
from bricksmith.runner.report import RunReport

if TYPE_CHECKING:
    from pathlib import Path

REV = "a" * 40
PAID = ExecutionContext(environment="corp", bundle_target="prod")
FREE = ExecutionContext(environment="free")


def test_a_free_run_needs_no_proof(tmp_path: Path) -> None:
    assert proof.check_ladder(tmp_path, FREE, revision=REV) is None
    assert not proof.is_paid(FREE) and proof.is_paid(PAID)


def test_a_paid_load_without_proofs_is_refused_naming_each_rung(tmp_path: Path) -> None:
    with pytest.raises(proof.ProofLadderError, match=r"missing plan, slice") as error:
        proof.check_ladder(tmp_path, PAID, revision=REV)
    assert "--dry-run" in str(error.value) and "--slice" in str(error.value) and "--waive-proof" in str(error.value)


def test_both_proofs_for_the_same_revision_and_target_allow_the_load(tmp_path: Path) -> None:
    assert proof.record_proof(tmp_path, proof.PLAN, target="prod", revision=REV)
    assert proof.record_proof(tmp_path, proof.SLICE, target="prod", revision=REV)
    result = proof.check_ladder(tmp_path, PAID, revision=REV)
    assert result is not None and result.ok and not result.missing
    assert result.proved == (proof.PLAN, proof.SLICE) and "proved" in result.line()


def test_a_proof_does_not_carry_to_another_revision_or_target(tmp_path: Path) -> None:
    proof.record_proof(tmp_path, proof.PLAN, target="prod", revision=REV)
    proof.record_proof(tmp_path, proof.SLICE, target="prod", revision=REV)
    with pytest.raises(proof.ProofLadderError):
        proof.check_ladder(tmp_path, PAID, revision="b" * 40)
    with pytest.raises(proof.ProofLadderError):
        proof.check_ladder(tmp_path, ExecutionContext(environment="corp", bundle_target="dev"), revision=REV)


def test_a_sliced_real_run_is_itself_the_slice_rung(tmp_path: Path) -> None:
    proof.record_proof(tmp_path, proof.PLAN, target="prod", revision=REV)
    result = proof.check_ladder(tmp_path, PAID, sliced=True, revision=REV)
    assert result is not None and result.ok
    with pytest.raises(proof.ProofLadderError, match="missing slice"):
        proof.check_ladder(tmp_path, PAID, revision=REV)


def test_a_dirty_or_unknown_revision_records_and_satisfies_nothing(tmp_path: Path) -> None:
    assert not proof.record_proof(tmp_path, proof.PLAN, target="prod", revision=f"{REV}+dirty")
    assert not proof.record_proof(tmp_path, proof.PLAN, target="prod", revision="unknown")
    assert not (tmp_path / proof.DEFAULT_PATH).exists()
    with pytest.raises(proof.ProofLadderError, match="dirty"):
        proof.check_ladder(tmp_path, PAID, revision=f"{REV}+dirty")


def test_a_waiver_lets_the_load_run_and_is_recorded_and_shown(tmp_path: Path) -> None:
    result = proof.check_ladder(tmp_path, PAID, waive="one-off backfill, nothing to slice", revision=REV)
    assert result is not None and result.ok and result.missing == (proof.PLAN, proof.SLICE)
    assert "waived" in result.line() and "one-off backfill" in result.line()
    assert result.to_dict()["waiver"] == "one-off backfill, nothing to slice"
    entries = json.loads((tmp_path / proof.DEFAULT_PATH).read_text(encoding="utf-8"))["entries"]
    assert entries[-1]["kind"] == "waiver" and entries[-1]["reason"] == "one-off backfill, nothing to slice"


def test_a_blank_waiver_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="needs a reason"):
        proof.check_ladder(tmp_path, PAID, waive="  ", revision=REV)


def test_an_unknown_rung_is_refused_and_a_damaged_ledger_reads_empty(tmp_path: Path) -> None:
    with pytest.raises(UsageError):
        proof.record_proof(tmp_path, "load", target=None, revision=REV)
    ledger = tmp_path / proof.DEFAULT_PATH
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{not json", encoding="utf-8")
    assert proof.proved_rungs(tmp_path, REV, None) == ()


PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class ZoneVisits(OverwriteTable):
        slice_mode = "sliceable"
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows()
"""
TOML = """
    [targets.dev]

    [slice]
    dimension = "zone"

    [slice.tables]
    zone_visits = "zone"
"""
TASK = "main.web.zone_visits"


@pytest.fixture
def proof_ladder_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("BRICKSMITH_SLICE", "BRICKSMITH_TARGET", "BRICKSMITH_ENV"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(textwrap.dedent(TOML), encoding="utf-8")
    monkeypatch.setattr(service, "default_table_io", lambda *_a, **_k: InMemoryTableIO())
    monkeypatch.setattr(proof, "code_revision", lambda _cwd=None: REV)
    return tmp_path


def run(proof_ladder_root: Path, *extra: str, env: str = "corp") -> int:
    base = ["run", "apply", "--project", str(proof_ladder_root), "--env", env, "--target", "dev", "--task", TASK]
    return main([*base, "--no-upstream", "--partial", "--no-input-check", *extra])


def test_a_paid_apply_is_refused_until_both_rungs_are_recorded(
    proof_ladder_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(proof_ladder_root, "--slice", "all") == EXIT_VALIDATION
    assert "missing plan, slice" in capsys.readouterr().err
    assert run(proof_ladder_root, "--dry-run", "--slice", "all") == EXIT_OK
    assert proof.proved_rungs(proof_ladder_root, REV, "dev") == (proof.PLAN,)
    assert run(proof_ladder_root, "--slice", "all") == EXIT_VALIDATION
    assert (
        run(proof_ladder_root, "--slice", "east") == EXIT_OK
    )  # a sliced real run is the slice rung, with the plan proved
    assert proof.proved_rungs(proof_ladder_root, REV, "dev") == (proof.PLAN, proof.SLICE)
    capsys.readouterr()
    assert run(proof_ladder_root, "--slice", "all") == EXIT_OK
    assert "proof      plan + slice proved" in capsys.readouterr().out


def test_a_waiver_runs_a_paid_apply_and_is_shown_in_the_summary_json_and_report(
    proof_ladder_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = proof_ladder_root / "report.json"
    assert (
        run(proof_ladder_root, "--slice", "all", "--waive-proof", "tiny backfill", "--report", str(report)) == EXIT_OK
    )
    assert "waived" in capsys.readouterr().out
    saved = json.loads(report.read_text(encoding="utf-8"))
    assert saved["proof"]["waiver"] == "tiny backfill" and saved["proof"]["missing"] == ["plan", "slice"]
    assert RunReport.from_json(report.read_text(encoding="utf-8")).proof == saved["proof"]
    assert run(proof_ladder_root, "--slice", "all", "--waive-proof", "again", "--json") == EXIT_OK
    assert json.loads(capsys.readouterr().out)["proof"]["waiver"] == "again"


def test_a_free_apply_needs_no_proof_and_leaves_the_ledger_alone(proof_ladder_root: Path) -> None:
    assert run(proof_ladder_root, "--slice", "all", env="free") == EXIT_OK
    assert run(proof_ladder_root, "--slice", "east", env="free") == EXIT_OK
    assert proof.proved_rungs(proof_ladder_root, REV, "dev") == (proof.SLICE,)


def test_a_dirty_tree_cannot_hold_a_proof(proof_ladder_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proof, "code_revision", lambda _cwd=None: f"{REV}+dirty")
    assert run(proof_ladder_root, "--dry-run", "--slice", "all") == EXIT_OK
    assert proof.proved_rungs(proof_ladder_root, f"{REV}+dirty", "dev") == ()
    assert run(proof_ladder_root, "--slice", "east") == EXIT_VALIDATION


def test_a_paid_submit_apply_is_refused_before_anything_is_submitted(
    proof_ladder_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bricksmith.runner import submit as launcher  # noqa: PLC0415
    from bricksmith.runner.load import LoadSheet  # noqa: PLC0415

    sheet = proof_ladder_root / "sheet.json"
    sheet.write_text(LoadSheet("run", "measured load, no budget given", (), (), 10.0, 60).to_json(), encoding="utf-8")
    built: list[object] = []
    monkeypatch.setattr(launcher, "sdk_submitter", lambda _context: built.append(1))
    base = [
        "run",
        "submit",
        "--project",
        str(proof_ladder_root),
        "--sheet",
        str(sheet),
        "--env",
        "corp",
        "--target",
        "dev",
    ]
    assert main([*base, "--apply", "--root", "/Workspace/x", "--wheel", "bricksmith==1"]) == EXIT_VALIDATION
    assert "missing plan, slice" in capsys.readouterr().err and built == []
