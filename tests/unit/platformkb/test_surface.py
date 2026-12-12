"""The platform surface: the shipped manifest, a project's watch items and its declared runtimes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.billing import tables
from bricksmith.errors import ValidationError
from bricksmith.platformkb.surface import (
    library_surface,
    parse_items,
    project_surface,
    runtime_version,
    version_key,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_library_surface_loads_and_ids_are_unique() -> None:
    items = library_surface()
    assert len({item.id for item in items}) == len(items)
    assert all(item.terms for item in items)


def test_billing_stage_comes_from_the_tables_module() -> None:
    by_id = {item.id: item for item in library_surface()}
    for name, stage in tables.STAGE.items():
        assert by_id[name].stage == stage
    assert by_id[tables.USAGE].stage == "ga"


def test_project_surface_adds_watch_items_and_runtimes(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        """
[[platform.watch]]
id = "serverless-gpu"
kind = "feature"
terms = ["Serverless GPU"]
used_by = ["proj.train"]

[bundle.clusters.etl]
spark_version = "15.4.x-scala2.12"
node_type_id = "m5.xlarge"

[bundle.clusters.ml]
spark_version = "15.4.x-cpu-ml-scala2.12"
node_type_id = "m5.xlarge"
""",
        encoding="utf-8",
    )
    extra = {item.id: item for item in project_surface(tmp_path)}
    assert extra["serverless-gpu"].terms == ("Serverless GPU",)
    assert extra["runtime:15.4"].kind == "runtime"
    assert extra["runtime:15.4"].terms == ("databricks runtime 15.4", "dbr 15.4")
    assert len([i for i in extra.values() if i.kind == "runtime"]) == 1


def test_project_without_a_file_has_the_library_surface(tmp_path: Path) -> None:
    assert project_surface(tmp_path) == library_surface()


@pytest.mark.parametrize(
    "rows",
    [
        [{"kind": "feature"}],
        [{"id": "a", "kind": "nope"}],
        [{"id": "a", "stage": "nope"}],
        [{"id": "a", "terms": "x"}],
        [{"id": "a", "extra": 1}],
        [{"id": "a"}, {"id": "a"}],
        {"id": "a"},
    ],
)
def test_invalid_items_are_refused(rows: object) -> None:
    with pytest.raises(ValidationError):
        parse_items(rows, "x")


def test_runtime_versions() -> None:
    assert runtime_version("15.4.x-scala2.12") == "15.4"
    assert runtime_version("custom") is None
    assert version_key("17.3 LTS") > version_key("15.4")
    assert version_key("n/a") == ()
