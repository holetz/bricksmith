---
type: how-to
title: "Sustainment routines"
description: "How to declare a routine and its cadence in bricksmith.toml, run it with bricksmith routine, read the run ledger and the overdue verdict, deliver findings as alerts, and write a routine of your own."
resource: "src/bricksmith/routines/, src/bricksmith/routines/cli.py"
timestamp: "2026-12-11T17:40:00-03:00"
audience: both
authority: current
---

# Sustainment routines

A routine is a named check with a cadence. It is declared once in `bricksmith.toml`, implemented by
one function, run by one command and leaves one line in a ledger. A routine reads by default; the
library never schedules it. Whatever calls `bricksmith routine run` (a CI workflow, a job, a person)
is the scheduler, and `routine status` tells you when a routine is overdue.

## Declare

```toml
[routines.doctor]
every = "7d"                 # a duration: a whole number and one of s, m, h, d, w
severity = "warning"         # the alert severity of a failed run: info, warning or critical
options = { window_days = 30 }

[routines.team-check]
every = "12h"
enabled = false
use = "package.module:function"   # your own routine
```

The table key is the routine's name and must be a registered one unless `use` names the
implementation. `every` is required. Unknown keys, a bad duration or an unknown name are refused
with a `validation_error` (exit 4) before anything runs. `doctor` is the built-in: it runs the
[project doctor](doctor.md) and turns each failed check into a finding.

## The contract

A routine is `Callable[[RoutineContext], RoutineResult]`:

```python
from bricksmith.routines import RoutineContext, RoutineFinding, RoutineResult


def run(context: RoutineContext) -> RoutineResult:
    # context.root, context.execution (or None), context.options, context.clock()
    finding = RoutineFinding("TC001", "warning", "orders", "no refresh in 30 days")
    return RoutineResult("attention", (finding,), artifacts=(), summary="one table is stale")
```

`state` is `ok`, `attention` (findings, none blocking), `failed` or `unknown`. Finding codes are
stable. A routine you add with `use` is imported only when it runs, never at discovery; it is your
project's own code.

## Commands

```bash
uv run bricksmith routine list                       # every routine, cadence and implementation
uv run bricksmith routine plan doctor                # what it reads and writes; nothing runs
uv run bricksmith routine run doctor                 # one routine
uv run bricksmith routine run --all                  # every enabled routine
uv run bricksmith routine run --due --notify         # the overdue ones, with alerts
uv run bricksmith routine status --fail-on-overdue   # exit 4 when an enabled routine is overdue
```

Every command takes `--project` and `--json`; the JSON is sorted and stable. `run` and `status`
take `--now` (an ISO 8601 time) to judge overdue against another moment.

| Outcome | Exit |
| --- | --- |
| `ok` or `attention` | `0` |
| `failed`, or `unknown` (the routine raised) | `4` |
| `status --fail-on-overdue` and a routine never succeeded or is older than its cadence | `4` |

`unknown` is never a pass: a routine that raises is recorded with state `unknown`, the error class
and a finding `RT001`, and the command exits 4.

## The ledger

Each run appends one JSON line to `.bricksmith/routines/ledger.jsonl` with the routine, start and end
time, state, the finding codes, the library version and the error class when one was raised. Nothing
already written is rewritten. The store is a protocol (`append`, `last`, `entries`), so a table store
can replace the file.

A routine is overdue when it has never ended `ok` or `attention`, or its last such run is older than
`every`. A failed run does not reset that clock.

A CI checkout starts without the file. To judge `status` across runs, keep `ledger.jsonl` as a build
artifact between runs or commit it.

## Alerts

`routine run --notify` sends one alert per finding at or above the routine's `severity` through the
[alert notifier](operations.md), logging each one; the notifier's de-duplication key keeps a repeated
finding from alerting again inside its window, which `.bricksmith/routines/alerts.json` remembers.
Without `--notify` nothing is sent.

## Not covered

A routine does not run itself inside a Databricks job: make it a graph task for that. The ledger is
a local file, not a Delta table.
