"""Per-target physical names: parsing ``[targets]``, resolution order, prefixes and placeholders."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.context import NAMING_KEYS, resolve_context
from bricksmith.errors import ConfigError
from bricksmith.tasks.naming import read_levels, resolve_naming, safe_value
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
[mappings.catalogs]
core = "core_base"

[mappings.schemas]
sales = "sales_base"

[targets.dev]
catalog_prefix = "dev_"
schema_prefix = "{user}_"
read_fallback = ["shared", "prod"]

[targets.dev.mappings.schemas]
sales = "sales_dev"

[targets.shared.mappings.catalogs]
core = "core_shared"

[targets.prod]
"""


def _project(tmp_path: Path, text: str = PROJECT) -> Path:
    (tmp_path / "bricksmith.toml").write_text(text, encoding="utf-8")
    return tmp_path


def test_targets_are_parsed_with_their_overlays(tmp_path: Path) -> None:
    project = load_project(_project(tmp_path))
    assert sorted(project.targets) == ["dev", "prod", "shared"]
    dev = project.targets["dev"]
    assert dev.schemas == {"sales": "sales_dev"}
    assert dev.catalog_prefix == "dev_"
    assert dev.read_fallback == ("shared", "prod")
    assert project.targets["prod"].catalogs == {}


def test_no_target_keeps_the_project_mappings(tmp_path: Path) -> None:
    naming = resolve_naming(load_project(_project(tmp_path)))
    assert naming.physical("core.sales.orders") == "core_base.sales_base.orders"
    assert naming.physical("other.misc.t") == "other.misc.t"


def test_target_overlay_prefix_and_placeholder(tmp_path: Path) -> None:
    naming = resolve_naming(load_project(_project(tmp_path)), "dev", values={"user": "Ana.Lima"})
    assert naming.physical("core.sales.orders") == "dev_core_base.ana_lima_sales_dev.orders"
    assert naming.physical("other.misc.t") == "dev_other.ana_lima_misc.t"


def test_explicit_mappings_win_verbatim(tmp_path: Path) -> None:
    project = load_project(_project(tmp_path))
    naming = resolve_naming(project, "dev", values={"user": "ana"}, catalogs={"core": "pinned"}, schemas={"sales": "s"})
    assert naming.physical("core.sales.orders") == "pinned.s.orders"


def test_undeclared_target_names_like_no_target(tmp_path: Path) -> None:
    project = load_project(_project(tmp_path))
    assert resolve_naming(project, "staging").physical("core.sales.x") == "core_base.sales_base.x"
    assert read_levels(project, resolve_naming(project, "staging")) == ()


def test_missing_placeholder_value_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="BRICKSMITH_USER"):
        resolve_naming(load_project(_project(tmp_path)), "dev")


def test_unknown_placeholder_is_refused(tmp_path: Path) -> None:
    project = load_project(_project(tmp_path, '[targets.dev]\ncatalog_prefix = "{team}_"\n'))
    with pytest.raises(ConfigError, match="unknown placeholder"):
        resolve_naming(project, "dev")


def test_unknown_placeholder_error_lists_every_naming_key(tmp_path: Path) -> None:
    project = load_project(_project(tmp_path, '[targets.dev]\ncatalog_prefix = "{wrk}_"\n'))
    with pytest.raises(ConfigError, match="unknown placeholder") as caught:
        resolve_naming(project, "dev")
    assert all(f"{{{key}}}" in str(caught.value) for key in NAMING_KEYS)


def test_read_levels_follow_the_declared_order(tmp_path: Path) -> None:
    project = load_project(_project(tmp_path))
    levels = read_levels(project, resolve_naming(project, "dev", values={"user": "ana"}))
    assert [level.target for level in levels] == ["dev", "shared", "prod"]
    assert [level.physical("core.sales.t") for level in levels] == [
        "dev_core_base.ana_sales_dev.t",
        "core_shared.sales_base.t",
        "core_base.sales_base.t",
    ]
    assert read_levels(project, resolve_naming(project, "prod")) == ()


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("[targets.dev]\nread_fallback = ['dev']\n", "not another declared target"),
        ("[targets.dev]\nread_fallback = ['prod']\n", "not another declared target"),
        ("[targets.dev]\nread_fallback = ['prod', 'prod']\n[targets.prod]\n", "repeats"),
        ("[targets.dev]\ncolour = 'x'\n", "unknown keys colour"),
        ("[targets.Dev]\n", "target name"),
        ("[targets.dev]\ncatalog_prefix = 1\n", "must be strings"),
        ("[targets.dev.mappings.volumes]\nx = 'y'\n", "only catalogs and schemas"),
        ("[targets.dev.mappings.catalogs]\nx = ''\n", "non-empty strings"),
        ("targets = 1\n", r"\[targets\] must be a table"),
    ],
)
def test_invalid_targets_are_refused(tmp_path: Path, text: str, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        load_project(_project(tmp_path, text))


def test_safe_value_makes_an_identifier() -> None:
    assert safe_value(" Feature/ABC-12 ") == "feature_abc_12"


def test_context_resolves_naming_values_through_the_layers() -> None:
    ctx = resolve_context(
        environ={"BRICKSMITH_USER": "from-env"}, dotenv={"BRICKSMITH_USER": "dot", "BRICKSMITH_BRANCH": "main"}
    )
    assert dict(ctx.naming) == {"branch": "main", "user": "from-env"}
    assert ctx.to_dict()["naming"] == {"branch": "main", "user": "from-env"}
    explicit = resolve_context(environ={"BRICKSMITH_USER": "env"}, naming={"user": "arg"})
    assert explicit.naming["user"] == "arg"
    assert "naming" not in resolve_context(environ={}).to_dict()


def test_workitem_and_variant_placeholders_expand(tmp_path: Path) -> None:
    text = '[targets.dev]\nschema_prefix = "{workitem}_"\n[targets.mid]\nschema_prefix = "{workitem}_{variant}_"\n'
    project = load_project(_project(tmp_path, text))
    values = {"workitem": "WI-42", "variant": "Blue/2"}
    assert resolve_naming(project, "dev", values=values).physical("core.sales.t") == "core.wi_42_sales.t"
    assert resolve_naming(project, "mid", values=values).schema("sales") == "wi_42_blue_2_sales"
    with pytest.raises(ConfigError, match="BRICKSMITH_VARIANT"):
        resolve_naming(project, "mid", values={"workitem": "x"})


def test_context_reads_workitem_and_variant_from_the_environment() -> None:
    ctx = resolve_context(environ={"BRICKSMITH_WORKITEM": "w1", "BRICKSMITH_VARIANT": "v1"})
    assert dict(ctx.naming) == {"variant": "v1", "workitem": "w1"}
