---
type: how-to
title: "Genie spaces as code"
description: "How to declare a Genie space in Python, resolve its tables to physical names, render it as a deterministic bundle resource and read the limits it is checked against."
resource: "src/bricksmith/dab/genie.py"
timestamp: "2026-12-06T10:30:00-03:00"
audience: both
authority: current
---

# Genie spaces as code

A Genie space is declared in Python and deployed as the `genie_spaces` bundle resource, next to the jobs of
[Bundles and jobs](bundles-and-jobs.md). The portal's Genie screen only reads spaces; this page is how a project
owns one. Nothing is generated to YAML, and rendering the same declaration twice gives byte-identical output, so a
redeploy changes nothing unless the declaration changed.

## Declare a space

List the files that define spaces in `bricksmith.toml`. Every module-level `GenieSpaceSpec` in them is one space:

```toml
[bundle]
genie_spaces = ["genie/sales.py"]   # project-relative .py files; importing one runs its code
```

```python
# genie/sales.py
from bricksmith.dab.genie import Benchmark, ColumnConfig, ExampleSql, GenieSpaceSpec, JoinSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",  # the bundle resource key
    title="Sales questions",
    warehouse_id="${var.warehouse_id}",  # a literal id or a bundle variable
    sources=(
        TableSource(
            task="main.sales.orders",  # a graph task id, resolved to its physical table
            columns=(ColumnConfig("status", "Order state", synonyms=("state", "stage")),),
        ),
        TableSource(task="main.sales.customers", description="One row per customer"),
        TableSource(identifier="ref.shared.calendar"),  # a table no task writes
    ),
    instructions=("Answer in the project currency.",),
    examples=(ExampleSql("How many orders?", "SELECT COUNT(*) FROM orders"),),
    joins=(JoinSpec("main.sales.orders", "main.sales.customers", "`orders`.`cid` = `customers`.`cid`"),),
    functions=("ref.shared.fiscal_quarter",),
    sample_questions=("What sold last week?",),
    benchmarks=(Benchmark("Order count", "SELECT COUNT(*) FROM main.sales.orders"),),
)
```

A task source resolves through the same project mappings as every other resource, so `main` becomes the physical
catalog of the context. A task that writes several tables needs `output="<name>"` to choose one. Joins name sources by
the same `task` id or `identifier` they were declared with; the relationship is one of `ONE_TO_ONE`, `ONE_TO_MANY`,
`MANY_TO_ONE` (default) and `MANY_TO_MANY`. `targets=("prod",)` limits the space to those deploy targets, `parent_path`
chooses the workspace folder and `description` the text shown beside the title.

Check and read the result offline, without Spark or a workspace:

```bash
bricksmith bundle validate --project .          # counts genie_spaces and lists every finding
bricksmith bundle resources --project . --json  # the serialized_space of each space
```

## What is rendered

The body follows the Genie `serialized_space` schema version 2. Ids are 32 lowercase hex characters derived from the
space key, the item kind and its content, so they never change between renders and never collide. Arrays are sorted
(items by id, tables by identifier, columns by name, synonyms alphabetically), keys are sorted and text is stored as
arrays of lines. `instructions` become the space's single text instruction.

## Give a benchmark a stable id

Without an `id`, a benchmark's id derives from its question and SQL, so rewording either one makes it a new benchmark.
Declare `Benchmark("How many orders?", "SELECT ...", id="orders")` and the rendered id and the stored verdict key derive
from `id` alone: the question and SQL can change, and reordering the list changes nothing. A benchmark without `id`
renders exactly as before. Ids are unique per space; a repeat is `genie_duplicate`.

`genie-test --benchmark` and `genie-rehearse` store and compare verdicts by this key (the question text for a
benchmark without `id`), so a reworded question stays the same question in a regression comparison.

## Limits that fail the build

A declaration that the API would reject is an error of `bundle validate` and of `load_resources`, so nothing is
deployed. Nothing is truncated silently.

| Check | Code |
|---|---|
| A line over 25,000 characters, a description over 16,384 bytes, a repeated field over 10,000 items, more than 500 benchmarks | `genie_limit` |
| No table source, an unknown task, a task with several outputs and no `output`, a malformed table or function identifier | `genie_source` |
| Two identical items (same id), a table or column declared twice | `genie_duplicate` |
| A join side that is not a declared source, an unknown relationship | `genie_join` |
| A benchmark `id` that is not letters, digits, `_` or `-` starting with a letter | `genie_benchmark` |
| An empty title, warehouse or text, a malformed key | `genie_empty`, `genie_key` |
| A declaration file outside the project, missing, failing to import or defining no space | `genie_load` |

## Deploy

Deploying is the ordinary bundle flow: `bricksmith.dab:load_resources` adds each space with the `databricks-bundles`
`add_genie_space` call, so it needs the `bundle` extra and a Databricks CLI that supports the `genie_spaces` resource.
Preview with `bundle plan` and apply with `bundle apply` as described in [Bundles and jobs](bundles-and-jobs.md).

## Check before deploying

`bundle genie-preflight` checks what the declared spaces need in the workspace before anything is deployed. It
renders the spaces for the selected target, so task sources are checked under their physical names:

```bash
bricksmith --profile <profile> --target dev bundle genie-preflight --project .               # preview
bricksmith --profile <profile> --target dev bundle genie-preflight --project . --inventory   # plus deployed spaces
bricksmith --profile <profile> --target dev bundle genie-preflight --project . --apply       # create folders, deploy
```

`--project` is the root that holds both `bricksmith.toml` and `databricks.yml`. The command runs in this order:

1. Every table and SQL function a space names must exist in Unity Catalog. A missing one is listed under its space
   and the command exits 4 before planning anything.
2. Each `parent_path` folder is looked up. A missing folder is reported as "would create"; an empty `parent_path` uses
   the workspace default, and a path holding a bundle variable (`${...}`) is reported unchecked and never created.
3. The read-only `databricks bundle plan` runs and its changes are shown. A plan that deletes or recreates a resource
   exits 4 unless `--allow-destroy` is given.
4. Without `--apply` the command stops there: nothing is created and nothing is deployed. With `--apply` it creates the
   missing folders and deploys exactly the plan it showed.

`--inventory` lists the spaces the caller can see in the workspace and matches them to the declarations by title:
matched, declared but not deployed, deployed but not declared, and ambiguous when two remote spaces share a declared
title. The inventory only reports; it never deletes or renames a space. `--json` prints the same as one object with
`spaces`, `plan`, `inventory`, `created_folders` and `applied`.

The checks need the `sdk` extra and a profile allowed to read the catalogs and the workspace folders.

## Adopt an existing space instead of duplicating it

With `--inventory`, `genie-preflight` also checks the plan: when it would `create` a declared space whose title a
deployed space already carries, the command exits 4 before `--apply` can deploy and prints the call that adopts it:

```bash
databricks bundle deployment bind sales <space id>
```

Bind it, run the preflight again, and the plan updates the space instead of creating a second one. Nothing is bound,
renamed or deleted by bricksmith.

## Rehearse a candidate before the published space changes

`bundle genie-rehearse` benchmarks the declared (candidate) space in a throwaway rehearsal space and compares it with
the published one, so a change is judged before anyone publishes it:

```bash
bricksmith bundle genie-rehearse --project . --space sales --label my-branch            # preview, no call
bricksmith --profile <profile> bundle genie-rehearse --project . --space sales --label my-branch --apply
```

Without `--apply` the command prints the rehearsal title and the benchmark ids and calls nothing. With `--apply` it
needs an explicit profile and:

1. looks the workspace's spaces up by exact title: a space titled `<title> [rehearsal: <label>]` is adopted and updated
   to the candidate body, otherwise one is created (the label defaults to the target; two spaces with the same title
   block the run);
2. benchmarks the rehearsal space and, when one is deployed under the declared title, the published space;
3. compares verdicts by stable benchmark key: a question that passes in the published space and fails in the candidate
   is a regression and the command exits 4, as does a run that does not finish `DONE`;
4. trashes the rehearsal space unless `--keep` is given, even when a benchmark fails.

A space whose `warehouse_id` is a bundle variable needs `--warehouse-id` for the rehearsal. The published space is only
read. Runs are stored under `.bricksmith/genie/<space>/rehearsal/candidate` and `.../published`; `--json` prints both
benchmarks and every change. A project with no published space has nothing to compare with, and the report says so.

## Test a deployed space

`bricksmith bundle genie-test` is a quality gate for one declared space that is already deployed. It needs an explicit
profile, because it asks the space questions as you:

```bash
bricksmith --profile <profile> bundle genie-test --project . --space sales               # sample questions
bricksmith --profile <profile> bundle genie-test --project . --space sales --benchmark   # plus a benchmark run
```

The space is found by `--space-id`, or else as the one deployed space whose title equals the declared `title`; no match
or several matches is a usage error that lists the candidates.

- **Sample questions.** Each declared `sample_questions` entry is asked in a new conversation through the Genie
  Conversation API. A question passes only when the answer executed a SQL statement and that statement `SUCCEEDED`; an
  answer with text only, a failed message or a failed statement fails.
- **Caller identity.** Each executed statement is looked up in query history and must have run as the identity that
  asked (the profile's current user). Query history can lag, so the lookup is retried a few times; a statement that
  never appears fails as `identity-unverified`, distinct from a statement that ran as someone else.
- **Benchmarks.** `--benchmark` starts a benchmark evaluation of the space's benchmark questions, waits for it (at most
  `--timeout` seconds, default 1200) and stores the result as `<UTC time>-<run id>.json` under `--history` (default
  `.bricksmith/genie/<space>/`; commit it if the team should share the baseline). The platform's assessment of each
  question is the verdict: `GOOD` is pass, `BAD` is fail, `NEEDS_REVIEW` is review. The run is compared question by
  question, by question text, with the latest stored run that finished: a question that went from pass to fail is a
  regression. Other changes, new questions and removed questions are listed without failing. A run that does not
  finish `DONE` fails and is stored but never used as a baseline. A question whose own result ended
  `EVALUATION_FAILED` (Genie could not answer, or the benchmark SQL could not run) is a fail. `NEEDS_REVIEW` questions
  are listed apart and never count as a pass.
- **What a stored run keeps.** Besides the verdicts, each run stores per question the platform's assessment, its
  assessment reasons (for example `EMPTY_RESULT` or `RESULT_MISSING_ROWS`), the SQL Genie generated and whether a
  person set the assessment by hand, plus the run's `revision` (`--revision`, default the project's git `HEAD`), its
  `target` (`--target`) and `mode`. `genie-rehearse` stamps its runs the same way.

Any failure exits 4; `--json` prints every sample's verdict, the benchmark counts, the questions needing review, each
question's details and each change. The checks call the Databricks SDK, so they need the `sdk` extra. Both commands
need an explicit profile, or an explicit workspace host (`BRICKSMITH_<ENV>_WORKSPACE_HOST` with the token exported, as
in CI); a fallback profile is never used.

## Benchmark in CI and on a schedule

The benchmark eval-run API (beta) grades **chat mode** only: it runs asynchronously, compares Genie's result with the
benchmark SQL's result (`GOOD`, `BAD`, `NEEDS_REVIEW`) and keeps response details for one week, so the runs are copied
into a table to last. Agent mode has no public grading API; every stored run says `mode = chat`, and agent-mode
grading stays **unproven** until the platform offers it.

- **Pull requests.** The template recipe `genie-benchmarks.yml` rehearses every agent the diff affects
  (`bricksmith tasks affected --only genie_spaces`) with `bundle genie-rehearse --apply` and fails on a regression
  against the published agent. Its runs are kept as a workflow artifact, not loaded into the production table: they
  come from unmerged code and throwaway rehearsal spaces. See [the template's CI recipes](template.md#ci-recipes).
- **Production, on a schedule.** A `benchmarks` usage table with `usage_run_benchmarks = True` first runs one
  evaluation per `usage_spaces` id through the job's own workspace client, stores it under
  `<usage_history>/<space id>/`, then loads every stored run. Schedule its job for the regression cadence you want; on
  Databricks point `usage_history` at a Unity Catalog volume so the history outlives the run:

```python
class GenieBenchmarkRuns(GenieUsageTable):
    usage = "benchmarks"
    usage_spaces = ("<space-id>",)
    usage_history = "/Volumes/<catalog>/<schema>/<volume>/genie"
    usage_run_benchmarks = True
```

The rows of scheduled runs carry the space id in `space`; runs stored by `genie-test` carry the declaration key. A
`regression` row is the signal a monitor or alert reads; the task itself does not fail on a regression, so the rows that
explain it are always written.

## Track usage and feedback

`GenieUsageTable` is a table base that loads Genie usage into project tables. Each concrete task sets `usage` to one
kind, and the kind fixes the table's schema, merge keys and primary key. Declaring `schema`, `keys` or `primary_key`
yourself is refused. Each run merges the rows it collects, so history builds up across runs. A run with nothing new
writes nothing.

| `usage` | One row per | Source |
|---|---|---|
| `messages` | message: space, conversation, created time, status, `failed`, rating, `has_sql` | the Genie API, the recent conversations of each space |
| `feedback` | rating of a message (`source = rating`) or triage row (`source = triage`: class, decision, spec, reviewer) | the Genie API and the portal's triage log |
| `benchmarks` | question of each stored benchmark run: verdict, run time, assessment, reasons, generated SQL, `manual`, `mode`, `revision`, `target` and `regression` | the runs `bundle genie-test --benchmark`, `genie-rehearse` or a scheduled `usage_run_benchmarks` task store |
| `cost` | warehouse, day and SKU: usage quantity and list cost | `system.billing.usage` joined with `system.billing.list_prices` |

```python
# catalogs/main/genie_ops/usage.py
from bricksmith.tasks import GenieUsageTable


class GenieMessages(GenieUsageTable):
    usage = "messages"
    usage_spaces = ("<space-id>",)  # empty: every space the job identity can see
    usage_conversations = 50  # recent conversations read per space


class GenieFeedback(GenieUsageTable):
    usage = "feedback"
    usage_triage = "state/genie-triage.jsonl"


class GenieBenchmarks(GenieUsageTable):
    usage = "benchmarks"
    usage_history = ".bricksmith/genie"  # every <space>/<time>-<run>.json below it


class GenieCost(GenieUsageTable):
    usage = "cost"
    usage_warehouses = ("<warehouse-id>",)
    usage_cost_days = 30
```

Relative paths resolve against the run's working directory. Cost counts every query on the named warehouses, so name
warehouses dedicated to Genie, or read the number as an upper bound.

**Message text stays out by default.** The question, the answer, the generated SQL (it can quote values a user typed),
the triage note and the triage question excerpt are written as null. Benchmark rows are not message text: their
question and generated SQL answer an authored benchmark, so the `benchmarks` kind writes them without this policy. To keep them, set `usage_include_text = True` and
list the restricted scopes in `usage_text_scopes = ("<catalog>.<schema>",)`. Text then goes only to a target whose
`catalog.schema` is in that list. A target outside the list refuses to run before anything is read, so text never lands
in an open schema by mistake.

**Dashboard.** `bricksmith.dab.genie_usage.usage_dashboard()` declares a tracking dashboard with the
[dashboards-as-code](dashboards-as-code.md) model. It has three pages:

- **Usage:** messages, failures and negative ratings per day and space, and the rating split.
- **Quality:** triage classes and decisions, and benchmark passes, failures and questions needing review per run.
- **Cost:** list cost and usage per day.

It reads the four tables through their logical names (`genie_messages`, `genie_feedback`, `genie_benchmarks` and
`genie_cost` by default; pass `messages=`, `feedback=`, `benchmarks=` and `cost=` for yours) and shows no text column.
Deploy it with `dashboard_resources(usage_dashboard(), dataset_catalog=..., dataset_schema=..., names=...)`.

The Genie client comes from the `sdk` extra and Spark from the job; the collectors import neither until a task builds.
