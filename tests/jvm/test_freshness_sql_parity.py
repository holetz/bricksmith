"""The SQL freshness condition agrees with ``run_check`` for DATE, TIMESTAMP_NTZ and TIMESTAMP under a non-UTC session.

Needs classic pyspark and Java: ``uv run --isolated --with pyspark==4.0.1 pytest <this file> -q``.
"""
# ruff: noqa: ANN401 - Spark objects are untyped here

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.quality import Check, condition_sql, run_check

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(scope="module")
def spark_sao_paulo_sql() -> Iterator[Any]:
    pyspark = pytest.importorskip("pyspark")
    if not (Path(pyspark.__file__).parent / "jars").is_dir():
        pytest.skip("classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)")
    if shutil.which("java") is None:
        pytest.skip("java is not on PATH")
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    session = (
        SparkSession.builder.master("local[1]")
        .appName("bricksmith-freshness-sql-parity")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.session.timeZone", "America/Sao_Paulo")
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


_NOW = dt.datetime.now(dt.UTC)
_HOUR_AGO = (_NOW - dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.mark.parametrize(
    ("expr", "kind"),
    [
        (f"date'{_NOW:%Y-%m-%d}'", "date"),
        (f"timestamp_ntz'{_HOUR_AGO}'", "timestamp_ntz"),
        (f"timestamp'{_HOUR_AGO}+00:00'", "timestamp"),
    ],
    # pytest-xdist refuses the suite when workers collect different names, so the clock stays out of them.
    ids=["date", "timestamp_ntz", "timestamp"],
)
def test_sql_condition_matches_run_check_under_a_non_utc_session(
    spark_sao_paulo_sql: Any, expr: str, kind: str
) -> None:
    frame = spark_sao_paulo_sql.sql(f"SELECT {expr} AS seen")
    frame.createOrReplaceTempView("fresh_parity")
    now = dt.datetime.now(dt.UTC)
    # Probe thresholds just either side of the age the engines read, so a 3 h skew flips a verdict.
    reference = run_check(Check.freshness("seen", max_age_seconds=10**9), frame, now=now)
    age = cast("float", reference.observed["age_seconds"])
    for delta in (-60.0, 60.0):
        check = Check.freshness("seen", max_age_seconds=max(age + delta, 0.0))
        engine = run_check(check, frame, now=now).status == "passed"
        # The condition reads current_timestamp() itself; the 60 s margin absorbs the gap to ``now``.
        sql = bool(
            spark_sao_paulo_sql.sql(f"SELECT {condition_sql(check, relation='fresh_parity')} AS ok").collect()[0]["ok"]
        )
        assert sql == engine, (kind, delta)
