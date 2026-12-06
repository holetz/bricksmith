"""Bundle plan parsing, rendering, destroy policy and staleness on synthetic CLI plan JSON."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from bricksmith.dab.plan import check_destroy, check_fresh, parse_plan, render
from bricksmith.errors import StalePlanError, ValidationError


def document() -> dict[str, Any]:
    return {
        "plan_version": 2,
        "plan": {
            "resources.jobs.new": {"action": "create", "new_state": {"value": {"name": "secret-path"}}},
            "resources.jobs.edit": {"action": "update", "changes": {"name": {"action": "update"}}},
            "resources.jobs.old": {"action": "delete", "remote_state": {"name": "old"}},
            "resources.schemas.s": {"action": "recreate", "remote_state": {"name": "s"}},
            "resources.jobs.same": {"action": "skip"},
        },
    }


def test_render_shows_symbols_counts_and_never_state() -> None:
    text = render(parse_plan(document()))
    assert "  + resources.jobs.new  (create)" in text
    assert "  ~ resources.jobs.edit  (update)" in text
    assert "  - resources.jobs.old  (delete)" in text
    assert "-/+ resources.schemas.s  (recreate)" in text
    assert "resources.jobs.same" not in text
    assert text.splitlines()[-1] == "plan: 1 create, 1 delete, 1 recreate, 1 skip, 1 update"
    assert "secret-path" not in text


def test_counts_and_dict_form() -> None:
    plan = parse_plan(document())
    assert plan.counts == {"create": 1, "delete": 1, "recreate": 1, "skip": 1, "update": 1}
    assert plan.to_dict()["destructive"] == ["resources.jobs.old", "resources.schemas.s"]
    assert "secret-path" not in repr(plan.to_dict())


def test_unknown_action_gets_a_question_mark() -> None:
    plan = parse_plan({"plan": {"resources.jobs.x": {"action": "teleport"}}})
    assert plan.changes[0].symbol == "?"
    assert not plan.destructive


def test_empty_plan_renders() -> None:
    assert render(parse_plan({"plan": {}})) == "plan: no resources"


@pytest.mark.parametrize("bad", [[], {}, {"plan": []}, {"plan": {"resources.jobs.x": {}}}, {"plan": {"k": "v"}}])
def test_unexpected_shape_is_a_validation_error(bad: object) -> None:
    with pytest.raises(ValidationError, match="unexpected bundle plan shape"):
        parse_plan(bad)


def test_destroy_policy() -> None:
    plan = parse_plan(document())
    with pytest.raises(ValidationError, match=r"resources.jobs.old"):
        check_destroy(plan, "fail")
    warning = check_destroy(plan, "warn")
    assert warning is not None
    assert "resources.schemas.s (recreate)" in warning
    assert check_destroy(plan, "allow") is None
    harmless = parse_plan({"plan": {"resources.jobs.x": {"action": "update"}}})
    assert check_destroy(harmless, "fail") is None


def test_signature_is_stable_and_ignores_new_state() -> None:
    first = parse_plan(document())
    other = document()
    other["plan"]["resources.jobs.new"]["new_state"] = {"value": {"name": "different"}}
    assert parse_plan(other).signatures == first.signatures
    check_fresh(first, parse_plan(other))


def test_remote_change_makes_a_saved_plan_stale() -> None:
    saved = parse_plan(document())
    changed = copy.deepcopy(document())
    changed["plan"]["resources.jobs.old"]["remote_state"] = {"name": "edited in the workspace"}
    with pytest.raises(StalePlanError, match=r"resources.jobs.old"):
        check_fresh(saved, parse_plan(changed))


def test_a_new_or_missing_resource_is_stale() -> None:
    saved = parse_plan(document())
    extra = document()
    extra["plan"]["resources.jobs.added"] = {"action": "create"}
    with pytest.raises(StalePlanError, match=r"resources.jobs.added"):
        check_fresh(saved, parse_plan(extra))
    fewer = document()
    del fewer["plan"]["resources.jobs.edit"]
    with pytest.raises(StalePlanError, match=r"resources.jobs.edit"):
        check_fresh(saved, parse_plan(fewer))
