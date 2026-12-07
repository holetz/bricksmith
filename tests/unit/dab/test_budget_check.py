"""The budget-policy permission check against an in-memory port and a fake SDK client."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.dab.budget import CALLER, Access, SdkBudgetPolicies, check_jobs, enforce
from bricksmith.dab.model import Environment, JobResource, RunIdentity
from bricksmith.errors import ValidationError


class Port:
    def __init__(self, answers: dict[tuple[str, str], Access]) -> None:
        self.answers = answers
        self.asked: list[tuple[str, str]] = []

    def access(self, policy_id: str, identity: str) -> Access:
        self.asked.append((policy_id, identity))
        return self.answers.get((policy_id, identity), Access.UNKNOWN)


def job(key: str, policy: str = "", user: str = "", principal: str = "") -> JobResource:
    run_as = RunIdentity(user, principal) if user or principal else None
    return JobResource(
        key=key, name=key, tasks=(), environment=Environment("2", (), ()), run_as=run_as, budget_policy_id=policy
    )


def test_only_jobs_with_a_policy_are_asked_and_the_identity_is_the_run_as() -> None:
    port = Port({("p1", "sp-1"): Access.ALLOWED})
    checks = check_jobs([job("a", "p1", principal="sp-1"), job("b"), job("c", "p1")], port)
    assert [(c.job, c.identity, c.access) for c in checks] == [
        ("a", "sp-1", Access.ALLOWED),
        ("c", CALLER, Access.UNKNOWN),
    ]
    assert port.asked == [("p1", "sp-1"), ("p1", "")]
    assert enforce(checks) == [f"warning: could not confirm that {CALLER} may use budget policy p1 (job c)"]


def test_a_denial_names_the_job_the_identity_and_the_policy() -> None:
    checks = check_jobs(
        [job("nightly", "p9", user="who@example.com")], Port({("p9", "who@example.com"): Access.DENIED})
    )
    with pytest.raises(ValidationError, match=r"job nightly: who@example\.com cannot use budget policy p9"):
        enforce(checks)


class Client:
    def __init__(self, entries: object, *, fail: bool = False) -> None:
        self.entries, self.fail = entries, fail
        self.api_client = self
        self.current_user = self

    def me(self) -> SimpleNamespace:
        return SimpleNamespace(user_name="me@example.com")

    def do(self, method: str, path: str) -> dict[str, Any]:
        assert (method, path) == ("GET", "/api/2.0/permissions/budget-policies/p1")
        if self.fail:
            msg = "boom"
            raise RuntimeError(msg)
        return {"access_control_list": self.entries}


def grant(level: str, **who: str) -> dict[str, Any]:
    return {**who, "all_permissions": [{"permission_level": level}]}


@pytest.mark.parametrize(
    ("entries", "identity", "expected"),
    [
        ([grant("CAN_USE", service_principal_name="sp")], "sp", Access.ALLOWED),
        ([grant("CAN_MANAGE", user_name="me@example.com")], "", Access.ALLOWED),
        ([grant("CAN_USE", service_principal_name="other")], "sp", Access.DENIED),
        ([grant("CAN_VIEW", service_principal_name="sp")], "sp", Access.DENIED),
        ([grant("CAN_USE", group_name="team")], "sp", Access.UNKNOWN),
        ([], "sp", Access.DENIED),
    ],
)
def test_the_sdk_adapter_reads_the_acl(entries: list[dict[str, Any]], identity: str, expected: Access) -> None:
    assert SdkBudgetPolicies(Client(entries)).access("p1", identity) is expected


def test_an_unreadable_policy_is_unknown_never_allowed() -> None:
    assert SdkBudgetPolicies(Client([], fail=True)).access("p1", "sp") is Access.UNKNOWN
    assert SdkBudgetPolicies(Client("nope")).access("p1", "sp") is Access.UNKNOWN
