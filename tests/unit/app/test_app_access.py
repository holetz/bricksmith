"""Identity, roles and the audit line of the app, without a web stack."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import logging

import pytest

from bricksmith.app.access import (
    Access,
    Groups,
    Identity,
    audit,
    parse_role_groups,
    permission_denied,
    require,
    shown_name,
)
from bricksmith.app.guards import Refused
from bricksmith.errors import UsageError


def test_role_groups_are_parsed_and_bad_ones_refused() -> None:
    assert parse_role_groups(["viewer=a,b", "operator=c", "viewer=d"]) == {
        "viewer": ("a", "b", "d"),
        "operator": ("c",),
    }
    for bad in ("admin=x", "viewer", "viewer="):
        with pytest.raises(UsageError, match="--role-group"):
            parse_role_groups([bad])


def test_the_identity_is_the_forwarded_email_and_a_local_author_only_off_behalf() -> None:
    access = Access(local_author="me")
    assert access.identity("ana@x", None, on_behalf_of=False) == Identity("ana@x")
    assert access.identity(None, None, on_behalf_of=False) == Identity("me")
    with pytest.raises(Refused) as refused:
        access.identity(None, "tok", on_behalf_of=True)
    assert refused.value.status == 401
    with pytest.raises(Refused) as local:
        Access().identity(None, None, on_behalf_of=False)
    assert local.value.status == 400 and "author" in local.value.message


def _roles(groups: list[str]) -> Access:
    mapping = {"viewer": ("v",), "operator": ("o",), "approver": ("a",)}
    return Access(mapping, groups_for=lambda _token: groups)


def test_the_highest_mapped_role_wins_and_unmapped_users_are_refused() -> None:
    assert _roles(["V", "o"]).identity("u", "t", on_behalf_of=True).role == "operator"
    assert _roles(["a", "v"]).identity("u", "t", on_behalf_of=True).role == "approver"
    with pytest.raises(Refused) as refused:
        _roles(["other"]).identity("u", "t", on_behalf_of=True)
    assert refused.value.status == 403 and "no group" in refused.value.message


def test_the_display_name_of_the_answer_with_the_groups_is_the_persons_name() -> None:
    who = _roles(Groups(["v"], display_name="Ana Moss")).identity("ana.moss@x", "t", on_behalf_of=True)
    assert (who.email, who.role, who.name) == ("ana.moss@x", "viewer", "Ana Moss")
    assert _roles(["v"]).identity("ana.moss@x", "t", on_behalf_of=True).name == ""


@pytest.mark.parametrize("name", [None, "", "  ", "ana.moss@x", "bo@y", "Ana.Moss", "ANA.MOSS@X"])
def test_an_email_or_a_login_is_never_a_name(name: str | None) -> None:
    assert shown_name(name, "ana.moss@x") == ""


def test_roles_need_the_group_lookup_and_a_failed_lookup_is_a_refusal() -> None:
    with pytest.raises(Refused, match="cannot read"):
        Access({"viewer": ("v",)}).identity("u", "t", on_behalf_of=True)

    def boom(_token: str | None) -> list[str]:
        raise RuntimeError

    with pytest.raises(Refused, match="iam scope"):
        Access({"viewer": ("v",)}, groups_for=boom).identity("u", "t", on_behalf_of=True)


def test_require_orders_the_roles_and_is_open_when_roles_are_off() -> None:
    require(Identity("u"), "approver")
    require(Identity("u", "operator"), "viewer")
    with pytest.raises(Refused) as refused:
        require(Identity("u", "viewer"), "operator")
    assert refused.value.status == 403 and "needs operator" in refused.value.message


def test_permission_denial_is_read_from_the_error_text_and_the_audit_line_names_the_caller(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert permission_denied("stability sql: statement failed: [INSUFFICIENT_PERMISSIONS] User does not have SELECT")
    assert not permission_denied("stability sql: statement failed: table not found")
    with caplog.at_level(logging.INFO, logger="bricksmith.app.audit"):
        audit(Identity("ana@x", "operator"), "POST /api/x", "200")
        audit(None, "GET /", "401")
    assert "user=ana@x role=operator route=POST /api/x outcome=200" in caplog.text
    assert "user=- role=- route=GET / outcome=401" in caplog.text
