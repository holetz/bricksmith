`docs/project/databricks-tests.md` now explains how to run the local Spark parity check
(`scripts/local_spark_check.py`). It lists the packages the check adds to its isolated environment (`pyspark`,
`delta-spark` and `mlflow`) and the test files it runs. It also states that a skipped test or an empty run fails the
check.
