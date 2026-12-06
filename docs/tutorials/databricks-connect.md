---
type: tutorial
title: "Databricks Connect is not a deploy"
description: "How code on your laptop runs Spark on remote compute through Databricks Connect, and why that is not a deploy."
resource: "src/bricksmith/clients.py, src/bricksmith/context.py"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# 2. Databricks Connect is not a deploy

[Databricks Connect](https://docs.databricks.com/aws/en/dev-tools/databricks-connect/) is a Spark client. Your
Python process stays on your laptop; each DataFrame operation is sent to compute in the workspace, and the
results come back to you. It is the fastest way to try a task against real tables while you develop.

## What runs where

| | Databricks Connect run | Deployed job run |
|---|---|---|
| Python code runs on | your laptop | workspace compute |
| Spark work runs on | workspace compute | workspace compute |
| Code version | your working tree, saved or not | the files and wheel the bundle uploaded |
| Started by | you, from a terminal | a schedule, a trigger or a run request |
| Identity | your profile | the job's owner or service principal |
| Leaves in the workspace | the tables the task wrote | a job definition, uploaded files, a run history |

Running a task through Connect **writes real tables** but **deploys nothing**: no job exists afterwards,
nobody else can run what you ran, and closing your laptop stops it. A deploy is a separate, explicit step
(next lesson).

## One explicit environment

bricksmith never reads a global profile. Each command resolves one immutable execution context from explicit
arguments, then `BRICKSMITH_*` variables, then a dotenv file you name. Copy [`.env.example`](../../.env.example)
to `.env`, fill the `BRICKSMITH_FREE_*` fields with your Free Edition profile and host, and check what a
command would use without contacting anything:

```bash
uv run bricksmith context show --env-file .env --env free
```

`DEFAULT` is never substituted for a missing profile, and exported `DATABRICKS_*` credentials are rejected next
to a profile instead of mixed in. The [context guide](../how-to/context-and-cli.md) has the precedence rules.

## Connect from Python

Install the `spark` extra and ask the context for a session. Free Edition provides serverless compute, which
is the default:

```python
from bricksmith.clients import Clients
from bricksmith.context import resolve_context
from bricksmith.env import load_dotenv

ctx = resolve_context(dotenv=load_dotenv(".env"))  # BRICKSMITH_TEST_ENV=free in .env
spark = Clients(ctx).spark()
spark.sql("select 1").show()  # runs on the workspace, prints here
```

`uv run bricksmith env check --env-file .env --env free` runs a staged preflight of the same environment
(profile, host, compute) before you try anything larger.

## Plan before you run

A local run starts from a plan that says what would run and what it would write. Planning reads only the task
files, so it works offline:

```bash
uv run bricksmith run plan --project examples/shared_schema --task demo.ml.customer_features
```

The plan lists `customer_snapshots` as an upstream task and both writes. Applying it with
`bricksmith run apply --env-file .env --env free ...` would run that Python on your laptop and its Spark work
on the Free workspace: real tables, still no deploy. The [running guide](../how-to/running.md) covers apply
and replay; keep Free runs tiny and delete what a trial creates.

Next: [Bundles from Python](bundles-from-python.md)
