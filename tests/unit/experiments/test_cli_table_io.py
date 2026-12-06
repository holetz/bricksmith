"""The experiments CLI builds its table backend with the project's registry; synthetic projects only."""

from __future__ import annotations

import argparse
from types import SimpleNamespace
from typing import TYPE_CHECKING

import bricksmith.clients
from bricksmith.experiments import cli
from bricksmith.storage import SparkTableIO

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

TABLE = "main.demo.events"
REGISTRY = f"""
version = 1

[[columns]]
name = "event_id"
type = "bigint"
description = "Synthetic event key."
not_null = true

[tables."{TABLE}"]
description = "One synthetic row per event."

[tables."{TABLE}".columns.event_id]
"""


def build(monkeypatch: pytest.MonkeyPatch, root: Path) -> SparkTableIO:
    monkeypatch.setattr(bricksmith.clients, "Clients", lambda _: SimpleNamespace(spark=object()))
    monkeypatch.setattr(cli, "context_from_args", lambda _args: SimpleNamespace())
    io = cli._table_io(argparse.Namespace(project=str(root)))  # noqa: SLF001 - the helper under test
    assert isinstance(io, SparkTableIO)
    return io


def test_the_backend_carries_the_project_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    (tmp_path / "registry").mkdir()
    (tmp_path / "registry" / "columns.toml").write_text(REGISTRY, encoding="utf-8")
    io = build(monkeypatch, tmp_path)
    assert io.registry is not None
    assert TABLE in io.registry.tables
    assert io.registry_tables == {TABLE: TABLE}


def test_a_project_without_a_registry_builds_a_plain_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    io = build(monkeypatch, tmp_path)
    assert io.registry is None
    assert io.registry_tables == {}
