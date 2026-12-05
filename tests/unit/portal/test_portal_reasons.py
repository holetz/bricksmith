"""Short reasons: common statement errors map to one readable line; anything else is cut to its first line."""

from __future__ import annotations

import pytest

from bricksmith.portal.reasons import MAX_REASON, one_line, short_reason

NOT_FOUND = (
    "[TABLE_OR_VIEW_NOT_FOUND] The table or view `ws`.`mon`.`stability_status` cannot be found. Verify the spelling.\n"
    "== SQL (line 1, position 15) ==\nSELECT * FROM ws.mon.stability_status\n"
)


def test_a_missing_table_names_it_and_the_command_that_writes_it() -> None:
    reason = short_reason(RuntimeError(NOT_FOUND), "stability")
    assert reason == "table or view not found: ws.mon.stability_status; run `bricksmith monitor stability check`"
    assert "\n" not in reason


def test_a_missing_table_of_another_panel_points_at_the_settings() -> None:
    reason = short_reason(RuntimeError(NOT_FOUND), "model-monitoring")
    assert reason.startswith("table or view not found: ws.mon.stability_status; check that the monitor wrote it")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "PERMISSION_DENIED: User does not have SELECT on table `ws`.`mon`.`t`.\nmore",
            "permission denied on ws.mon.t; ask the owner for access",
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


def test_any_other_error_is_cut_to_its_first_line_and_length() -> None:
    assert short_reason(ValueError("\n  first line  \nsecond line")) == "ValueError: first line"
    long = short_reason(ValueError("x" * 500))
    assert "\n" not in long
    assert long.endswith("…")
    assert len(long) <= len("ValueError: ") + MAX_REASON
    assert short_reason(ValueError("")) == "ValueError"
    assert one_line("") == ""


def test_a_cancelled_costs_statement_names_the_billing_query() -> None:
    error = RuntimeError("stability sql: statement s1 timed out after 120 s and was cancelled")
    assert (
        short_reason(error, "costs")
        == "billing query timed out after 120 s (cancelled); narrow the window or try again"
    )
