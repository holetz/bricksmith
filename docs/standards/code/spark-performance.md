---
type: standard
title: "Spark performance"
description: "Five rules that keep Spark jobs from moving, recomputing or scanning more data than they need"
resource: "**/*.py"
tags: [code, spark, performance]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Spark performance

Spark builds a plan lazily and runs it when an action asks for a result. Most slow jobs either make the plan
carry more rows than it needs, or trigger the same plan many times. Each rule below shows a synthetic
before and after; the tables (`orders`, `customers`, `order_updates`) are illustrative.

## Rules

### Filter and project before joining

Shrink both sides before the shuffle a join causes. Filter rows and select only the columns the result
needs, so fewer bytes cross the network and the optimizer can push the filter down to the files.

```python
# before
joined = spark.table("orders").join(spark.table("customers"), "customer_id")
result = joined.where("order_date >= '2026-01-01' AND country = 'BR'")
```

```python
# after
orders = (
    spark.table("orders")
    .where("order_date >= '2026-01-01'")
    .select("order_id", "customer_id", "amount")
)
customers = spark.table("customers").where("country = 'BR'").select("customer_id", "segment")
result = orders.join(customers, "customer_id")
```

### Keep data off the driver

`collect()`, `toPandas()` and Python loops over rows pull the data into one process. Keep the work in
DataFrame operations; bring back only a bounded sample or an aggregate.

```python
# before
rows = spark.table("orders").collect()
totals = {}
for row in rows:
    totals[row.customer_id] = totals.get(row.customer_id, 0) + row.amount
```

```python
# after
from pyspark.sql import functions as F

totals = spark.table("orders").groupBy("customer_id").agg(F.sum("amount").alias("total_amount"))
preview = totals.limit(20).collect()  # bounded, for a log line only
```

### Do not count between steps

Every `count()` is an action that runs the whole plan up to that point. Counting after each step to log
progress runs the pipeline once per count. Count once at the end, or read the row counts the write
reports.

```python
# before
orders = spark.table("orders").where("amount > 0")
print(orders.count())
enriched = orders.join(spark.table("customers"), "customer_id")
print(enriched.count())
enriched.write.mode("overwrite").saveAsTable("orders_enriched")
```

```python
# after
orders = spark.table("orders").where("amount > 0")
enriched = orders.join(spark.table("customers"), "customer_id")
enriched.write.mode("overwrite").saveAsTable("orders_enriched")
written = spark.table("orders_enriched").count()  # one count, over the stored result
```

### Materialize once before several MERGEs

A DataFrame used as the source of several `MERGE` statements is recomputed for each one, and a
non-deterministic source can differ between them. Write the source once to a staging table (or
checkpoint it) and merge from that.

```python
# before
updates = spark.table("order_updates").join(spark.table("customers"), "customer_id")
for target in ("orders_current", "orders_by_customer"):
    (
        DeltaTable.forName(spark, target)
        .alias("t")
        .merge(updates.alias("s"), "t.order_id = s.order_id")
        .whenMatchedUpdateAll()
        .whenNotMatchedInsertAll()
        .execute()
    )
```

```python
# after
updates = spark.table("order_updates").join(spark.table("customers"), "customer_id")
updates.write.mode("overwrite").saveAsTable("stage_order_updates")
staged = spark.table("stage_order_updates")
for target in ("orders_current", "orders_by_customer"):
    (
        DeltaTable.forName(spark, target)
        .alias("t")
        .merge(staged.alias("s"), "t.order_id = s.order_id")
        .whenMatchedUpdateAll()
        .whenNotMatchedInsertAll()
        .execute()
    )
```

### Lay out tables for the readers' filters

Data skipping works on the columns readers filter by. Cluster a table by those columns (liquid clustering)
instead of partitioning by a high-cardinality column or leaving it unordered. Choose the keys from the
queries that read the table, not from the writer's convenience.

```python
# before
orders.write.partitionBy("order_id").saveAsTable("orders_history")
```

```python
# after
orders.writeTo("orders_history").using("delta").clusterBy("order_date", "customer_id").createOrReplace()
```

## How to check

- Read the plan with `df.explain()`: filters should appear below the join, and an action should run once.
- In the Spark UI, a job repeated with the same stages points at a recomputed plan.
- `bricksmith` scores and evaluates models on executors; follow the same pattern in project code.
