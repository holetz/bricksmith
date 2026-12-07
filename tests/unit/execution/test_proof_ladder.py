"""The proof ladder: a paid load needs a plan proof and a slice proof for the same revision, or a waiver."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import UsageError
from bricksmith.runner import proof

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
