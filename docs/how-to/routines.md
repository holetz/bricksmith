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

## Built-in routines

Each wraps an existing command's function and turns its report into findings. All read by default; the three that
change something need `apply = true` in the routine's `options`, and none of them applies on its own.

| Routine | Wraps | Finding when | `apply = true` |
| --- | --- | --- | --- |
| `doctor` | [`doctor`](doctor.md) | a prerequisite check fails | none |
| `platform-impact` | [`platform impact`](platform-knowledge.md) | a platform change touches the project | none |
| `finops` | [`costs check`](finops.md) | a FinOps rule fails or warns | none |
| `genie` | [Genie checks](genie-runbooks.md) | a quality, cost or doctor check fails | none |
| `maintenance` | `schema maintain` | a declared table has a due cluster, optimize or vacuum step (`maintenance_due`) | runs the steps |
| `governance-drift` | `governance audit` | a control is missing, drifted, unverified or unavailable | never |
| `sandbox-sweep` | `sandbox sweep` | an object is past its expiry or untagged past `untagged_days` (`sandbox_expired`, `sandbox_untagged`) | drops the candidates |
| `code-backup` | `ops backup-code` | a declared folder selects no file (`backup_empty`) or its archive was not written (`backup_unwritten`) | writes the archives |
| `stability` | `stability status` | a dataset's last run failed its gate (`stability_gate_failed`) or errored, or its latest period is red | never |

The routines that read the workspace (`maintenance` with `apply`, `governance-drift`, `sandbox-sweep`, `code-backup`,
`stability`) need an explicit context, so run them with `routine run --env <name>`; without one they answer `unknown`.
Their options:

```toml
[routines.maintenance]
every = "1d"
options = { apply = false }          # a table's `schedule = "7d"` (a duration) skips it until 7d after the last applied run

[routines.governance-drift]
every = "1d"
options = { config = "governance.toml", tasks = true, variables = { schema = "gold" } }

[routines.sandbox-sweep]
every = "1d"
options = { apply = false }          # needs [sandbox]; true drops the expired and stale objects

[routines.code-backup]
every = "1d"
options = { apply = false, date = "2026-12-12" }   # needs [ops.backup]; a preview proves the selection, not a backup

[routines.stability]
every = "1d"
options = { warehouse = "<id>", scope = "main.monitor", prefix = "stability_" }
```

`code-backup` does not look for the last archive on the volume: with `apply = true` it is the ledger that tells a
backup is stale, as `routine status --fail-on-overdue` fails when the last successful run is older than `every`.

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
uv run bricksmith routine plan doctor                # what it reads and writes, including what `apply = true` would change; nothing runs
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

A routine is overdue when it has never ended `ok` or `attention`, or `every` has elapsed since its last such run
*started*, less a grace of a quarter of `every` (never under five minutes nor over six hours: `1h` gets 15
minutes, `1d` six hours), so a daily scheduler that starts a run hours later than yesterday still runs a `1d`
routine every day. A manual run inside that window makes the next scheduled tick skip. A failed run does not reset that clock. A routine that cannot be loaded (a bad `use` path or a
module that raises) is recorded as an `unknown` ledger line with its error class, like any other failure.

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
