"""``run_checks``: normalisation, isolation of errors and the exit mapping."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.consumption.checks import Verdict
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.panelcheck import FAILED, NOT_VERIFIED, PASSED, Check, Entry, Finding, run_checks
from bricksmith.panelcheck.runner import _consumption_entry, numbers_checks

if TYPE_CHECKING:
    from pathlib import Path


def _entry(verdict: str) -> Entry:
    findings = (Finding("r", "m"),) if verdict == FAILED else ()
    reasons = ("why",) if verdict == NOT_VERIFIED else ()
    return Entry("v", "s", verdict, findings, reasons)


def _check(*verdicts: str) -> Check:
    return Check("v", "s", lambda: [_entry(item) for item in verdicts])


def test_all_passed_exits_ok() -> None:
    report = run_checks([_check(PASSED, PASSED)])
    assert report.exit_code == EXIT_OK
    assert report.counts == {PASSED: 2, FAILED: 0, NOT_VERIFIED: 0}


def test_failure_exits_validation_even_with_not_verified() -> None:
    assert run_checks([_check(FAILED), _check(NOT_VERIFIED)], strict=True).exit_code == EXIT_VALIDATION


def test_not_verified_is_listed_and_exits_ok_unless_strict() -> None:
    assert run_checks([_check(PASSED, NOT_VERIFIED)]).exit_code == EXIT_OK
    strict = run_checks([_check(PASSED, NOT_VERIFIED)], strict=True)
    assert strict.exit_code == EXIT_CONFIG
    assert strict.to_dict()["ok"] is False


def test_nothing_applicable_is_never_a_pass() -> None:
    report = run_checks([])
    assert report.exit_code == EXIT_CONFIG
    assert report.to_dict()["notes"]


def test_a_library_error_becomes_not_verified_and_spares_the_others() -> None:
    def boom() -> list[Entry]:
        msg = "bad input"
        raise ConfigError(msg)

    report = run_checks([Check("a", "x", boom), _check(PASSED)])
    assert [entry.verdict for entry in report.entries] == [NOT_VERIFIED, PASSED]
    assert report.entries[0].reasons == ("bad input",)
    assert "not verified: bad input" in report.to_text()


def test_an_unresolved_consumption_read_fails_the_entry() -> None:
    entry = _consumption_entry(Verdict("d", "dashboard", NOT_VERIFIED, reasons=("SELECT 1",), unresolved=("SELECT 1",)))
    assert entry.verdict == FAILED
    assert [finding.rule for finding in entry.findings] == ["consumption.unresolved"]
    assert run_checks([Check("consumption", "s", lambda: [entry])]).exit_code == EXIT_VALIDATION


def test_a_resolved_consumption_verdict_is_kept() -> None:
    assert _consumption_entry(Verdict("d", "dashboard", PASSED)).verdict == PASSED


def test_any_exception_becomes_not_verified_and_spares_the_others() -> None:
    def boom() -> list[Entry]:
        raise FileNotFoundError

    report = run_checks([Check("a", "x", boom), _check(PASSED)])
    assert [entry.verdict for entry in report.entries] == [NOT_VERIFIED, PASSED]
    assert report.entries[0].reasons == ("FileNotFoundError",)


def test_a_missing_numbers_contract_is_not_verified(tmp_path: Path) -> None:
    (check,) = numbers_checks("missing.toml", lambda: None, tmp_path)  # type: ignore[arg-type,return-value]
    report = run_checks([check, _check(PASSED)])
    assert [entry.verdict for entry in report.entries] == [NOT_VERIFIED, PASSED]


def test_a_relative_numbers_contract_resolves_against_the_project(tmp_path: Path) -> None:
    (check,) = numbers_checks("sub/missing.toml", lambda: None, tmp_path)  # type: ignore[arg-type,return-value]
    (entry,) = run_checks([check]).entries
    assert str(tmp_path) in entry.reasons[0]
