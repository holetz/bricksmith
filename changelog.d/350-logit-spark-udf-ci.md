The local-Spark check (`scripts/local_spark_check.py`, run by the CI `local-spark` job) now installs mlflow in its
isolated environment and runs the logit pyfunc `spark_udf` test, so CI proves that a registered logit version scores a
Spark DataFrame.
