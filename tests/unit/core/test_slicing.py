"""Execution slices: the ``[slice]`` declaration, the selection grammar and the slice on the context."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.slicing import ALL, ExecutionSlice, SliceConfig, load_slice_config, parse_selection, parse_slice_config

if TYPE_CHECKING:
    from pathlib import Path

DECLARED = """
    [targets.dev]
    schema_prefix = "dev_"

    [targets.prod]

    [slice]
    dimension = "zone"

    [slice.tables]
    "shop.visits" = "zone_code"
    "shop.totals" = "zone"

    [slice.defaults]
    dev = "@pilot"
    prod = "all"

    [slice.sets]
    pilot = ["east", "west"]
"""


def write_toml(root: Path, text: str) -> Path:
    (root / "bricksmith.toml").write_text(textwrap.dedent(text), encoding="utf-8")
    return root


@pytest.fixture
def config() -> SliceConfig:
    return SliceConfig("zone", {"shop.visits": "zone_code"}, {"dev": "east"}, {"pilot": ("east", "west")})


def test_the_declaration_is_read_from_bricksmith_toml(tmp_path: Path) -> None:
    config = load_slice_config(write_toml(tmp_path, DECLARED))
    assert config is not None
    assert config.dimension == "zone"
    assert dict(config.tables) == {"shop.totals": "zone", "shop.visits": "zone_code"}
    assert dict(config.defaults) == {"dev": "@pilot", "prod": "all"}
    assert dict(config.sets) == {"pilot": ("east", "west")}


def test_a_project_without_a_slice_table_declares_none(tmp_path: Path) -> None:
    assert load_slice_config(tmp_path) is None
    assert load_slice_config(write_toml(tmp_path, "[targets.dev]\n")) is None


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"dimension": "zone", "tables": {"a.b": "zone"}, "extra": 1}, "unknown keys extra"),
        ({"tables": {"a.b": "zone"}}, "dimension must be an identifier"),
        ({"dimension": "zone"}, "tables must map at least one table"),
        ({"dimension": "zone", "tables": {"a.b": "not a column"}}, "the column of 'a.b'"),
        ({"dimension": "zone", "tables": {"a.b": "zone"}, "sets": {"pilot": []}}, "set 'pilot' must be a non-empty"),
        ({"dimension": "zone", "tables": {"a.b": "zone"}, "defaults": {"qa": "east"}}, "target 'qa'"),
        ({"dimension": "zone", "tables": {"a.b": "zone"}, "defaults": {"dev": " , "}}, "the default of 'dev'"),
        ({"dimension": "zone", "tables": {"a.b": "zone"}, "defaults": {"dev": "@nope"}}, "set 'nope'"),
    ],
)
def test_an_invalid_declaration_is_refused(table: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_slice_config(table, ("dev", "prod"))


def test_a_default_may_be_a_list_of_values() -> None:
    table = {"dimension": "zone", "tables": {"a.b": "zone"}, "defaults": {"dev": ["east", "west"]}}
    assert parse_slice_config(table, ("dev",)).defaults["dev"] == "east,west"


def test_values_are_split_trimmed_and_deduplicated(config: SliceConfig) -> None:
    chosen = parse_selection(" east, west ,east ", config)
    assert chosen.values == ("east", "west")
    assert chosen.selection == "east,west"
    assert not chosen.everything
    assert chosen.label() == "east,west"


def test_all_is_the_explicit_everything(config: SliceConfig) -> None:
    chosen = parse_selection("all", config)
    assert chosen.everything
    assert chosen.values == ()
    assert chosen.label() == ALL


def test_a_set_name_expands_to_its_values(config: SliceConfig) -> None:
    chosen = parse_selection("@pilot", config)
    assert chosen.values == ("east", "west")
    assert chosen.selection == "@pilot"


@pytest.mark.parametrize("text", ["", "  ", ",", " , ,"])
def test_an_empty_selection_is_an_error_never_everything(config: SliceConfig, text: str) -> None:
    with pytest.raises(ValidationError, match="is empty"):
        parse_selection(text, config)


def test_an_unknown_set_is_refused(config: SliceConfig) -> None:
    with pytest.raises(ConfigError, match="'other' is not declared"):
        parse_selection("@other", config)


def test_the_slice_names_the_column_of_a_declared_table() -> None:
    chosen = ExecutionSlice("zone", ("east",), "east", {"shop.visits": "zone_code"})
    assert chosen.column_of("main.shop.visits", "shop.visits") == "zone_code"
    assert chosen.column_of("shop.other") is None
    assert chosen.scope("zone_code") == {
        "column": "zone_code", "dimension": "zone", "selection": "east", "values": ["east"]
    }  # fmt: skip
    assert chosen.to_dict() == {"dimension": "zone", "selection": "east", "values": ["east"]}
