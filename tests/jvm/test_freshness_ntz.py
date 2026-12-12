"""Freshness of a TIMESTAMP_NTZ column agrees on the Spark and rows engines under a non-UTC session time zone.

Needs classic pyspark and Java: ``uv run --isolated --with pyspark==4.0.1 pytest tests/jvm/test_freshness_ntz.py -q``.
"""
# ruff: noqa: ANN401 - Spark objects are untyped here

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.quality import Check, run_check

if TYPE_CHECKING:
    from collections.abc import Iterator

NAIVE = dt.datetime(2026, 12, 12, 10, 0, 0, 123456)  # noqa: DTZ001 - naive values read as UTC
NOW = dt.datetime(2026, 12, 12, 11, 0, 0, tzinfo=dt.UTC)


@pytest.fixture(scope="module")
def spark_sao_paulo() -> Iterator[Any]:
    pyspark = pytest.importorskip("pyspark")
    if not (Path(pyspark.__file__).parent / "jars").is_dir():
        pytest.skip("classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)")
    if shutil.which("java") is None:
        pytest.skip("java is not on PATH")
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    session = (
        SparkSession.builder.master("local[1]")
        .appName("bricksmith-freshness-ntz")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.session.timeZone", "America/Sao_Paulo")
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


def test_ntz_freshness_matches_the_rows_engine_under_a_non_utc_session(spark_sao_paulo: Any) -> None:
    frame = spark_sao_paulo.sql("SELECT timestamp_ntz'2026-12-12 10:00:00.123456' AS seen")
    assert frame.schema["seen"].dataType.simpleString() == "timestamp_ntz"
    for max_age in (3600.0, 3599.0):
        check = Check.freshness("seen", max_age_seconds=max_age)
        spark = run_check(check, frame, now=NOW)
        rows = run_check(check, [{"seen": NAIVE}], now=NOW)
        assert spark.status == rows.status
        assert spark.observed["age_seconds"] == pytest.approx(rows.observed["age_seconds"])
    assert run_check(Check.freshness("seen", max_age_seconds=3600.0), frame, now=NOW).status == "passed"
    assert run_check(Check.freshness("seen", max_age_seconds=3599.0), frame, now=NOW).status == "failed"
