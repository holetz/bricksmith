"""Malformed slice defaults, plan files and datetime windows raise the documented errors."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from bricksmith.errors import ConfigError, PlanError, ValidationError
from bricksmith.params import parse_date, parse_window
from bricksmith.plan.model import Plan, Selection
from bricksmith.slicing import parse_slice_config


def test_slice_default_list_of_non_strings_is_a_config_error() -> None:
    table = {"dimension": "region", "tables": {"s.t": "r"}, "defaults": {"dev": [1, 2]}}
    with pytest.raises(ConfigError, match=r"\[slice\].*dev"):
        parse_slice_config(table)


def test_slice_default_list_of_strings_still_parses() -> None:
    table = {"dimension": "region", "tables": {"s.t": "r"}, "sets": {"a": ["x"]}, "defaults": {"dev": ["a"]}}
    assert parse_slice_config(table).defaults == {"dev": "a"}


def _valid() -> dict[str, object]:
    return json.loads(Plan(selection=Selection(), graph_fingerprint="g").to_json())


def test_plan_round_trips() -> None:
    assert Plan.from_json(Plan(selection=Selection(), graph_fingerprint="g").to_json()).graph_fingerprint == "g"


@pytest.mark.parametrize("text", ["{", "", "[]", "null", '"x"'])
def test_plan_from_json_rejects_bad_json_or_shape(text: str) -> None:
    with pytest.raises(PlanError):
        Plan.from_json(text)


def test_plan_missing_top_level_key_names_it() -> None:
    with pytest.raises(PlanError, match="selection"):
        Plan.from_dict({"version": 1})


@pytest.mark.parametrize("key", ["selection", "graph_fingerprint", "entries", "issues"])
def test_plan_missing_each_key_is_a_plan_error(key: str) -> None:
    data = _valid()
    del data[key]
    with pytest.raises(PlanError, match=key):
        Plan.from_dict(data)


@pytest.mark.parametrize(
    ("key", "value"),
    [("selection", []), ("entries", 3), ("entries", [1]), ("issues", [{}]), ("authorizations", {"grants": 1})],
)
def test_plan_wrong_types_are_plan_errors(key: str, value: object) -> None:
    data = _valid()
    data[key] = value
    with pytest.raises(PlanError):
        Plan.from_dict(data)


def test_parse_date_refuses_a_datetime() -> None:
    with pytest.raises(ValidationError, match="datetime"):
        parse_date(datetime(2024, 1, 1))  # noqa: DTZ001


def test_parse_window_with_a_datetime_is_a_validation_error() -> None:
    with pytest.raises(ValidationError):
        parse_window(start=datetime(2024, 1, 1), end=date(2024, 1, 2))  # noqa: DTZ001
