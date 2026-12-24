"""Run the local-Spark parity tests in an isolated classic-pyspark environment and fail if any is skipped.

Usage: ``python scripts/local_spark_check.py [pytest args...]``. The project environment carries Databricks Connect,
whose ``pyspark`` refuses local sessions, so ``uv run pytest`` skips the tests that use the ``local_spark`` fixture.
This runs them with ``uv run --isolated --with pyspark==4.0.1 --with delta-spark==4.0.0 --with mlflow`` and sets
``BRICKSMITH_REQUIRE_LOCAL_SPARK=true``; it also fails when the run reports any skip or selects no test, so the gate
cannot pass vacuously.

``python scripts/local_spark_check.py --warm`` only resolves the delta-spark jars into Spark's Ivy repository, in the
same isolated environment, retrying with a growing backoff: CI runs it before the tests so an unavailable Maven
repository fails one step with Ivy's error instead of the test workers.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from bootstrap import ROOT

if TYPE_CHECKING:
    from collections.abc import Sequence

PYSPARK = "pyspark==4.0.1"
#: Delta for the durable task queue's local proof; its jars are downloaded by the first session.
DELTA = "delta-spark==4.0.0"
#: MLflow for the logit pyfunc ``spark_udf`` proof; it lives in the ``mlops`` extra, which an isolated run lacks.
MLFLOW = "mlflow"
TESTS = (
    "tests/unit/monitor/test_spark_parity.py",
    "tests/unit/monitor/model/test_engine_parity.py",
    "tests/unit/monitor/stability/test_stability_spark_parity.py",
    "tests/unit/execution/test_validate_plan_spark.py",
    "tests/unit/execution/test_task_queue_delta.py",
    "tests/unit/quality/test_breakdown_spark_parity.py",
    "tests/unit/mlops/test_logit_pyfunc_spark.py",
)
#: Tests whose own session needs Delta. Spark loads its packages when its JVM starts, so after a session without Delta
#: no later one of the same process has it: these get a process of their own.
DELTA_TESTS = ("tests/unit/monitor/stability/test_stability_first_seen_delta.py",)
#: The isolated environment both the check and the warm-up run in.
ISOLATED = ("uv", "run", "--isolated", "--with", PYSPARK, "--with", DELTA, "--with", MLFLOW)
#: Starts one Delta session, which makes Spark resolve the delta-spark package through Ivy.
WARM = """
from delta import configure_spark_with_delta_pip
from pyspark.sql import SparkSession

builder = (
    SparkSession.builder.master("local[1]")
    .config("spark.ui.enabled", "false")
    .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
    .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
)
configure_spark_with_delta_pip(builder).getOrCreate().stop()
"""
#: Seconds to wait after each failed warm-up attempt but the last: four attempts in all.
BACKOFF = (15, 30, 60)
#: Per attempt; four of them plus the backoff stay inside the job's 15-minute limit, so the step reports Ivy's error.
WARM_TIMEOUT = 180


def warm() -> int:
    """Resolve the delta-spark jars once, retrying after each backoff; fail with the last attempt's error."""
    command = [*ISOLATED, "python", "-c", WARM]
    env = {**os.environ, "SPARK_LOCAL_IP": "127.0.0.1"}
    last = ""
    for attempt, delay in enumerate((*BACKOFF, None), start=1):
        try:
            result = subprocess.run(
                command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=WARM_TIMEOUT, check=False
            )
        except subprocess.TimeoutExpired:
            last = f"timed out after {WARM_TIMEOUT} s"
        else:
            if result.returncode == 0:
                return 0
            last = result.stderr[-4000:]
        if delay is None:
            break
        sys.stderr.write(f"warm-up attempt {attempt} failed; retrying in {delay} s\n")
        time.sleep(delay)
    sys.stderr.write(f"could not resolve {DELTA} after {len(BACKOFF) + 1} attempts:\n{last}\n")
    return 1


def main(argv: list[str]) -> int:
    """Run the parity tests and return a non-zero code on any failure, skip or empty run."""
    if argv == ["--warm"]:
        return warm()
    return next((code for tests in ([argv] if argv else [TESTS, DELTA_TESTS]) if (code := _check(tests))), 0)


def _check(tests: Sequence[str]) -> int:
    """Run one pytest process over ``tests`` in the isolated environment and return its verdict."""
    command = [*ISOLATED, "pytest", "-q", "-rs", *tests]
    env = {**os.environ, "BRICKSMITH_REQUIRE_LOCAL_SPARK": "true"}
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode != 0:
        return result.returncode
    if re.search(r"\b\d+ skipped\b", result.stdout) or not re.search(r"\b\d+ passed\b", result.stdout):
        sys.stderr.write("local Spark parity tests must all run: a skip or an empty selection fails the gate\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
