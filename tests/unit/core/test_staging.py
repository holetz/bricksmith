"""Staged runs: the ``[staging]`` declaration and the staging name derived from a consumed name."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.staging import DEFAULT_SCHEMA_SUFFIX, StagingRule, load_staging, parse_staging

if TYPE_CHECKING:
    from pathlib import Path


def test_the_default_rule_suffixes_the_schema_and_keeps_catalog_and_table() -> None:
    assert StagingRule().schema_suffix == DEFAULT_SCHEMA_SUFFIX
    assert StagingRule().name("core.sales.orders") == "core.sales_staging.orders"


def test_a_declared_catalog_and_suffix_shape_the_staging_name() -> None:
    rule = StagingRule("__wip", "scratch")
    assert rule.name("dev_core.sales.orders") == "scratch.sales__wip.orders"


def test_a_rule_round_trips_through_its_dict() -> None:
    rule = StagingRule("_s", "lab")
    assert StagingRule.from_dict(rule.to_dict()) == rule


@pytest.mark.parametrize("suffix", ["", "-x", "Upper", "a.b"])
def test_an_unusable_suffix_is_refused(suffix: str) -> None:
    with pytest.raises(ConfigError, match="schema_suffix"):
        StagingRule(suffix)


def test_an_unusable_catalog_is_refused() -> None:
    with pytest.raises(ConfigError, match="catalog"):
        StagingRule("_s", "bad.catalog")


def test_a_name_without_three_parts_cannot_be_staged() -> None:
    with pytest.raises(ConfigError, match=r"catalog\.schema\.table"):
        StagingRule().name("sales.orders")


def test_parse_refuses_unknown_keys_and_non_strings() -> None:
    with pytest.raises(ConfigError, match="unknown keys prefix"):
        parse_staging({"prefix": "x"})
    with pytest.raises(ConfigError, match="must be strings"):
        parse_staging({"schema_suffix": 3})
    with pytest.raises(ConfigError, match="must be a table"):
        parse_staging("x")


def test_load_reads_the_project_file_or_returns_the_default(tmp_path: Path) -> None:
    assert load_staging(tmp_path) == StagingRule()
    (tmp_path / "bricksmith.toml").write_text('[tasks]\nroot = "catalogs"\n', encoding="utf-8")
    assert load_staging(tmp_path) == StagingRule()
    (tmp_path / "bricksmith.toml").write_text('[staging]\nschema_suffix = "_wip"\ncatalog = "lab"\n', encoding="utf-8")
    assert load_staging(tmp_path) == StagingRule("_wip", "lab")


def test_load_refuses_invalid_toml(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("[staging\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_staging(tmp_path)
