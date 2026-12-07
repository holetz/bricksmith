"""``run_checks``: normalisation, isolation of errors and the exit mapping."""

from __future__ import annotations

from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.panelcheck import FAILED, NOT_VERIFIED, PASSED, Check, Entry, Finding, run_checks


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
