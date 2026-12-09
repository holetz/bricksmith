"""Shared fixtures for the ``unit`` proof layer (reach: ``session``)."""

from __future__ import annotations

import importlib
import os
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


# QUENCHING PROOF FIXTURE LIBRARY: BEGIN
# The declared reach is the ceiling for this module: session.


@pytest.fixture(scope="module")
def local_spark() -> Iterator[Any]:
    """Yield a one-core local Spark session; skip where pyspark is missing or cannot start one.

    ``BRICKSMITH_REQUIRE_LOCAL_SPARK=true`` (set by ``scripts/local_spark_check.py`` and CI) turns the skip into a
    failure, so the parity tests cannot pass by being skipped.
    """
    required = os.environ.get("BRICKSMITH_REQUIRE_LOCAL_SPARK") == "true"
    try:
        sql = importlib.import_module("pyspark.sql")
        session = (
            sql.SparkSession.builder.master("local[1]")
            .config("spark.ui.enabled", "false")
            .config("spark.sql.shuffle.partitions", "1")
            .getOrCreate()
        )
    except Exception as exc:  # noqa: BLE001 - any refusal to start a local session skips (or fails when required)
        reason = f"no local Spark session: {exc}"
        if required:
            pytest.fail(reason)
        pytest.skip(reason)
    yield session
    session.stop()


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the caller's target and Databricks settings so a test sees only what it declares."""
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def pbix(tmp_path: Path) -> Path:
    """A small ``sales.pbix`` file to publish."""
    path = tmp_path / "sales.pbix"
    path.write_bytes(b"report-bytes")
    return path


# QUENCHING PROOF FIXTURE LIBRARY: END
