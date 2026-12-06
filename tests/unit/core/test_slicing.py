"""Execution slices: the ``[slice]`` declaration, the selection grammar and the slice on the context."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ConfigError, ValidationError
from bricksmith.slicing import (
    ALL,
    ExecutionSlice,
    SliceConfig,
    load_slice_config,
    parse_selection,
    parse_slice_config,
    with_slice,
)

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


def test_the_context_carries_no_slice_by_default() -> None:
    context = ExecutionContext(environment="free")
    assert context.slice is None
    assert "slice" not in context.to_dict()


def test_a_project_without_a_slice_keeps_the_context(tmp_path: Path) -> None:
    context = ExecutionContext(environment="free", bundle_target="dev")
    assert with_slice(context, tmp_path, environ={}) is context


@pytest.mark.parametrize(("selection", "environ"), [("east", {}), (None, {"BRICKSMITH_SLICE": "east"})])
def test_a_selection_without_a_slice_declaration_is_refused(
    tmp_path: Path, selection: str | None, environ: dict[str, str]
) -> None:
    context = ExecutionContext(environment="free")
    with pytest.raises(ConfigError, match="declares no \\[slice\\]"):
        with_slice(context, tmp_path, selection, environ=environ)


def test_the_target_default_applies_without_a_selection(tmp_path: Path) -> None:
    root = write_toml(tmp_path, DECLARED)
    sliced = with_slice(ExecutionContext(environment="free", bundle_target="dev"), root, environ={})
    assert sliced.slice is not None
    assert sliced.slice.values == ("east", "west")
    assert sliced.to_dict()["slice"] == {"dimension": "zone", "selection": "@pilot", "values": ["east", "west"]}
    full = with_slice(ExecutionContext(environment="free", bundle_target="prod"), root, environ={})
    assert full.slice is not None
    assert full.slice.everything


def test_the_argument_wins_over_the_environment_and_the_environment_over_the_default(tmp_path: Path) -> None:
    root = write_toml(tmp_path, DECLARED)
    context = ExecutionContext(environment="free", bundle_target="dev")
    environ = {"BRICKSMITH_SLICE": "north"}
    by_argument = with_slice(context, root, "south", environ=environ).slice
    by_environment = with_slice(context, root, environ=environ).slice
    assert by_argument is not None
    assert by_argument.values == ("south",)
    assert by_environment is not None
    assert by_environment.values == ("north",)


def test_no_selection_and_no_default_is_an_error_not_a_full_run(tmp_path: Path) -> None:
    root = write_toml(tmp_path, DECLARED)
    for target in (None, "qa"):
        with pytest.raises(ConfigError, match="has no default"):
            with_slice(ExecutionContext(environment="free", bundle_target=target), root, environ={})


def test_an_empty_argument_is_an_error(tmp_path: Path) -> None:
    root = write_toml(tmp_path, DECLARED)
    with pytest.raises(ValidationError, match="is empty"):
        with_slice(ExecutionContext(environment="free", bundle_target="prod"), root, " ", environ={})
