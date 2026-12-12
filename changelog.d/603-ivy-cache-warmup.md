The local-Spark CI job caches Spark's Ivy repository (`~/.ivy2.5.2`) with the pinned `actions/cache` restore and
save actions and pre-resolves delta-spark in its own step through `python scripts/local_spark_check.py --warm`, which
runs in the check's isolated environment and makes four attempts in all, waiting 15, 30 and 60 seconds between them (three retries), so a Maven
repository that does not answer fails one step with Ivy's error instead of the parity test workers.
