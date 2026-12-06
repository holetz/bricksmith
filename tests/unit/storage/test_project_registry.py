"""The project registry on the default Spark backend, against the recording fake; synthetic projects only."""
# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

import bricksmith.clients
from bricksmith.errors import ConfigError
from bricksmith.registry.project import project_registry
from bricksmith.runner.io import default_table_io
from bricksmith.storage import SparkTableIO, WriteCheckError
from tests.unit.storage.test_executor import frame, mutations, opts
from tests.unit.storage.test_registry_write import MetaFake, statements

if TYPE_CHECKING:
    from pathlib import Path

LOGICAL = "main.sales.orders"
PHYSICAL = "dev_main.sales.orders"
REGISTRY = f"""
version = 1

[[columns]]
name = "id"
type = "bigint"
description = "Order key."
not_null = true

[tables."{LOGICAL}"]
description = "One synthetic row per order."

[tables."{LOGICAL}".columns.id]
"""


def project(tmp_path: Path, settings: str = "", file: str = "registry/columns.toml") -> Path:
    (tmp_path / "bricksmith.toml").write_text(settings, encoding="utf-8")
    path = tmp_path / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REGISTRY, encoding="utf-8")
    return tmp_path


def backend(monkeypatch: pytest.MonkeyPatch, root: Path | None, spark: MetaFake) -> SparkTableIO:
    monkeypatch.setattr(bricksmith.clients, "Clients", lambda _: SimpleNamespace(spark=spark))
    io = default_table_io(SimpleNamespace(), project_root=root)  # type: ignore[arg-type]
    assert isinstance(io, SparkTableIO)
    return io


def write_options(**extra: Any) -> dict[str, Any]:  # noqa: ANN401
    return opts(target=LOGICAL, **extra)


def test_the_default_registry_file_is_loaded(tmp_path: Path) -> None:
    registry = project_registry(project(tmp_path))
    assert registry is not None and LOGICAL in registry.tables


def test_a_declared_file_is_loaded_and_a_missing_one_refused(tmp_path: Path) -> None:
    root = project(tmp_path, '[registry]\nfile = "meta/cols.toml"\n', "meta/cols.toml")
    assert project_registry(root) is not None
    (root / "bricksmith.toml").write_text('[registry]\nfile = "meta/none.toml"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="does not exist"):
        project_registry(root)


def test_no_file_or_the_opt_out_yields_no_registry(tmp_path: Path) -> None:
    assert project_registry(tmp_path) is None
    assert project_registry(project(tmp_path, "[registry]\nwrites = false\n")) is None


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ("[registry]\nwrite = false\n", "unknown keys write"),
        ('[registry]\nwrites = "no"\n', "true or false"),
        ("[registry]\nfile = 3\n", "non-empty path"),
        ("registry = 1\n", "must be a table"),
    ],
)
def test_malformed_settings_are_refused(tmp_path: Path, settings: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        project_registry(project(tmp_path, settings))


def test_a_task_write_gets_the_registry_check_and_comments_by_logical_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spark = MetaFake({PHYSICAL: ["id", "v"]})
    io = backend(monkeypatch, project(tmp_path), spark)
    io.write(PHYSICAL, frame(spark), operation="merge", options=write_options())
    assert "registry not_null: id" in [s.description for s in io.plans[-1].steps]
    events = statements(spark)
    merge = max(i for i, e in enumerate(events) if e.startswith("sql MERGE"))
    assert events.index("sql COMMENT") > merge


def test_a_null_fails_before_any_mutation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spark = MetaFake({PHYSICAL: ["id", "v"]}, counts={"`id` IS NOT NULL": 1})
    io = backend(monkeypatch, project(tmp_path), spark)
    with pytest.raises(WriteCheckError, match="registry not_null: id"):
        io.write(PHYSICAL, frame(spark), operation="merge", options=write_options())
    assert mutations(spark) == []


@pytest.mark.parametrize("opt_out", [True, False])
def test_the_opt_out_or_no_root_keeps_the_backend_without_a_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, opt_out: bool
) -> None:
    root = project(tmp_path, "[registry]\nwrites = false\n") if opt_out else None
    spark = MetaFake({PHYSICAL: ["id", "v"]}, counts={"`id` IS NOT NULL": 1})
    io = backend(monkeypatch, root, spark)
    assert io.registry is None
    io.write(PHYSICAL, frame(spark), operation="merge", options=write_options())
    assert mutations(spark) and "sql COMMENT" not in statements(spark)
