---
type: standard
title: "Validation"
description: "How a change to project code is proven before it merges: local gate, synthetic tests and live proofs"
resource: "**/*.py"
tags: [code, validation, tests]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Validation

A change is done when a check that would have failed without it now passes, and the whole gate is green. This
page says which proof each kind of change needs.

## Rules

- **Run the gate before you ask for review.** Lint, format check, type check and tests in one command
  (`scripts/verify_repo.sh` in bricksmith; the project's equivalent in a generated project). A red gate is
  never merged.
- **Prove a fix with a test that fails without it.** Write or extend the test first, see it fail on the base,
  then make it pass.
- **Test transformations on small synthetic DataFrames.** Build the input inline, run the task's build, and
  assert on rows and schema. No test reads a shared or production table.
- **Prove data shape, not just code paths.** Check grain and keys, join cardinality and null handling with the
  quality checks ([joins and cardinality](../data-modeling/joins-and-cardinality.md)).
- **Preview workspace changes.** Deploy and other workspace-changing commands run as a preview first; the
  preview's plan is part of the review.
- **Run live proofs against an explicit test context.** Select the profile by name, create only what the proof
  needs and delete it afterwards ([Databricks tests](../../project/databricks-tests.md)).
- **Record what you could not prove.** When an environment lacks a feature, say which claim is unproven and why;
  never mark it as passed.
- **Fix the cause of a red test.** A failure that is not yours is reproduced on the base and reported or fixed
  on its own; it is never skipped to get green.

## Before and after

The task keeps its transformation in a plain function, so the test builds a tiny input and asserts on the result.

```python
# before
def test_clean_orders_runs(spark):
    assert clean_orders(spark.table("orders")) is not None
```

```python
# after
def test_clean_orders_drops_non_positive_amounts(spark):
    orders = spark.createDataFrame([(1, 10.0), (2, 0.0)], "order_id int, amount double")
    rows = clean_orders(orders).collect()
    assert [row.order_id for row in rows] == [1]
```
