Freshness on Spark reads a `TIMESTAMP_NTZ` column as UTC, like the rows engine, instead of in the session time zone, so the verdict no longer depends on `spark.sql.session.timeZone`.
