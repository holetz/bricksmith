"""Short reasons: common statement errors map to one readable line; anything else says its type."""

from __future__ import annotations

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.reasons import short_reason
from bricksmith.portal.work.source import WorkError

NOT_FOUND = (
    "[TABLE_OR_VIEW_NOT_FOUND] The table or view `ws`.`mon`.`stability_status` cannot be found. Verify the spelling.\n"
    "== SQL (line 1, position 15) ==\nSELECT * FROM ws.mon.stability_status\n"
)


def test_a_missing_table_names_the_command_that_writes_it() -> None:
    reason = short_reason(RuntimeError(NOT_FOUND), "stability")
    assert reason == "table or view not found; run `bricksmith monitor stability check`"
    assert "\n" not in reason


def test_a_missing_table_of_another_panel_points_at_the_settings() -> None:
    reason = short_reason(RuntimeError(NOT_FOUND), "model-monitoring")
    assert reason.startswith("table or view not found; check that the monitor wrote it")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "PERMISSION_DENIED: User does not have SELECT on table `ws`.`mon`.`t`.\nmore",
            "permission denied; ask the owner for access",
        ),
        ("Insufficient privileges:\nforbidden", "permission denied; ask the owner for access"),
        (
            "The SQL warehouse abc is stopped.\ndetail",
            "the SQL warehouse is stopped or unavailable; start it or set another with `--warehouse`",
        ),
        ("Request timed out after 30s\ntrace", "the workspace did not answer in time; try again"),
        ("DEADLINE_EXCEEDED", "the workspace did not answer in time; try again"),
        (
            "stability sql: statement s1 timed out after 120 s and was cancelled",
            "query timed out after 120 s (cancelled); narrow the window or try again",
        ),
    ],
)
def test_each_mapped_error_has_its_short_reason(message: str, expected: str) -> None:
    assert short_reason(RuntimeError(message)) == expected


def test_any_other_error_says_its_type_and_a_work_error_its_code() -> None:
    assert short_reason(ValueError("\n  first line  \nsecond line")) == "ValueError"
    assert short_reason(WorkError("work-timeout", "https://ana:s3cr3t@host")) == "WorkError (work-timeout)"
    assert short_reason(WorkError("https://ana:s3cr3t@host")) == "WorkError (work-refused)"


def test_a_refusal_never_says_its_text_and_one_of_the_work_source_says_its_code() -> None:
    wrapped = Refused(422, "the specs could not be read (work-timeout)")
    wrapped.__cause__ = WorkError("work-timeout", "https://ana:s3cr3t@host")
    assert short_reason(wrapped) == "WorkError (work-timeout)"
    assert short_reason(Refused(422, "https://ana:s3cr3t@host")) == "Refused"


def test_a_cancelled_costs_statement_names_the_billing_query() -> None:
    error = RuntimeError("stability sql: statement s1 timed out after 120 s and was cancelled")
    assert (
        short_reason(error, "costs")
        == "billing query timed out after 120 s (cancelled); narrow the window or try again"
    )
