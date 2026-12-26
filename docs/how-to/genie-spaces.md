---
type: how-to
title: "Genie spaces as code"
description: "How to declare a Genie space in Python with its full agent model, import an existing agent, resolve its tables to physical names, render it as a deterministic bundle resource and read the limits it is checked against."
resource: "src/bricksmith/dab/genie.py"
timestamp: "2026-12-07T19:00:00-03:00"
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

## Declare the rest of the agent

Genie Agents (formerly Genie spaces) carry more than tables and examples. Every block below is optional and renders
into the documented `serialized_space` fields:

```python
from bricksmith.dab.genie import (
    ExampleSql,
    McpConnection,
    QueryParameter,
    SqlExpression,
    SqlFilter,
    SqlMeasure,
    TableSource,
)

SALES = GenieSpaceSpec(
    ...,
    metric_views=(TableSource(identifier="ref.shared.revenue_metrics"),),  # data_sources.metric_views
    examples=(
        ExampleSql(  # a trusted parameterized query
            "Sales in a region",
            "SELECT SUM(amount) FROM orders WHERE region = :region",
            parameters=(QueryParameter("region", "STRING", "The region", default=("North",)),),
        ),
    ),
    filters=(SqlFilter("orders.amount > 1000", "high value orders", synonyms=("large orders",)),),
    expressions=(SqlExpression("order_year", "YEAR(orders.order_date)", "year"),),
    measures=(SqlMeasure("total_revenue", "SUM(orders.amount)", "total revenue", instruction="Use for revenue"),),
    mcp_connections=(McpConnection("tickets", guidance="Use for support tickets", disabled_tools=("delete",)),),
)
```

`ColumnConfig(..., exclude=True)` hides a column; `JoinSpec` also takes `instruction`, `left_alias` and
`right_alias`. A parameter must appear as `:name` in its SQL. A space needs at least one table or metric view.

Items keep a deployed id when they declare `uid` (32 lowercase hex): `ExampleSql`, `JoinSpec`, `Benchmark`, the SQL
expressions, `SampleQuestion(question, uid)` and `SqlFunction(identifier, uid)` (plain strings still work in
`sample_questions` and `functions`) and `instructions_uid`. Without `uid` the id derives from the content as before.

Fields the model does not represent travel verbatim as `ExtraField(path, value)`: `value` is JSON text and `path`
is dotted keys where `name[key]` selects the array item whose `id`, `identifier`, `column_name`,
`connection_name`, `name` or `format` is `key`, for example `data_sources.tables[c.s.t].column_configs[day].x`. The
Agent mode Unity Catalog volumes and subagents have no publicly documented serialized fields, so bricksmith does not
model them; an imported agent keeps them as extra fields, and that path is unproven until a workspace confirms it.

## Import an existing agent

`bundle genie-import` writes a declaration from an agent built in the UI. It reads
`GET /api/2.0/genie/spaces/{id}?include_serialized_space=true` (CAN EDIT on the agent, an explicit `--profile`)
and never writes to the workspace:

```bash
bricksmith --profile <profile> bundle genie-import <space id> --project .            # preview the file
bricksmith --profile <profile> bundle genie-import <space id> --project . --apply    # write genie/<key>.py
bricksmith bundle genie-import --file agent.json --project . --key sales             # offline, from a saved response
```

The key derives from the title unless `--key` is given; `--output` chooses another project-relative `.py` file, and
an existing file is never overwritten. Sources are literal identifiers and every item keeps its deployed `uid`, so the
declaration renders the body it was imported from. Then list the file under `[bundle] genie_spaces` and bind the
deployed agent as in [Adopt an existing space](#adopt-an-existing-space-instead-of-duplicating-it).

| Finding | Meaning |
|---|---|
| `genie_import_unknown` (warning) | a field the model does not represent; kept as an `ExtraField` |
| `genie_import_normalized` (warning) | the rendered declaration differs from the agent at that path (for example text split into lines differently); the first deploy rewrites it |
| `genie_import_shape` (error, exit 4) | a shape the model cannot hold: a version other than 2, more than one text instruction, a join `sql` that is not the condition plus one relationship, a benchmark without exactly one SQL answer |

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
| No table or metric view source, an unknown task, a task with several outputs and no `output`, a malformed table or function identifier | `genie_source` |
| Two identical items (same id), a table or column declared twice | `genie_duplicate` |
| A join side that is not a declared source, an unknown relationship | `genie_join` |
| A benchmark `id` that is not letters, digits, `_` or `-` starting with a letter | `genie_benchmark` |
| An empty title, warehouse or text, a malformed key | `genie_empty`, `genie_key` |
| A parameter that is not an identifier, repeated, absent from its SQL or with a malformed `type_hint` | `genie_parameter` |
| A SQL expression with empty SQL or an alias that is not an identifier | `genie_snippet` |
| A `uid` that is not 32 lowercase hex characters (a repeated one is `genie_duplicate`) | `genie_uid` |
| An MCP connection without a name, or declared twice | `genie_mcp` |
| An extra field that is not JSON, names a modeled field, is already rendered or reaches no object | `genie_extra` |
| A declaration file outside the project, missing, failing to import or defining no space | `genie_load` |

## Check the SQL and benchmarks offline

`bundle genie-check` reads the example SQL, the benchmark SQL and the benchmark list of every declared space before
anything is deployed. It renders the spaces for the selected target, so each source is checked under its physical name:
a query that names `main.sales.orders` where the target maps it to `dev_main.sales.orders` is reported.

```bash
bricksmith --target dev bundle genie-check --project .                                  # offline, no workspace
bricksmith --target dev bundle genie-check --project . --columns columns.json           # plus column references
bricksmith --profile <profile> --target dev bundle genie-check --project . --explain --warehouse-id <id>
```

Every example and benchmark statement must be one query (`SELECT`, `WITH`, `VALUES` or `TABLE`) and read only the
space's own table and metric view sources. `--columns` takes a JSON object of table identifier to column names; with it,
a qualified reference such as `o.discount` whose table lacks the column is an error. Unqualified columns are never
guessed.

`--explain` also runs `EXPLAIN` for every statement on the named warehouse, which catches what the offline reading
cannot (types, functions, unqualified columns). Nothing runs for results. It needs `--warehouse-id`, an explicit
`--profile` (the `DEFAULT` profile is never used) and the `sdk` extra; an example's parameters are passed their first
default value, or NULL.

The benchmark lint follows the guidance for benchmarks: phrasings that share the same SQL are one question, a space needs
at least five questions and each question two to four phrasings, and the SQL is the ground truth. It reads the
declaration itself, so a space over the 500 limit is reported here as well as by `genie_limit`.

| Check | Severity | Code |
|---|---|---|
| A statement that does not parse: an unterminated string or comment, unbalanced parentheses, several statements, not a query | error | `genie_check_sql_parse` |
| A table that is not a source of the space | error | `genie_check_unknown_table` |
| With `--columns`, a qualified column its table lacks | error | `genie_check_unknown_column` |
| With `--explain`, a statement the warehouse cannot plan | error | `genie_check_explain` |
| More than 500 benchmark phrasings | error | `genie_check_benchmark_limit` |
| Fewer than five distinct benchmark questions | warning | `genie_check_benchmark_few` |
| A question with fewer than two or more than four phrasings | warning | `genie_check_benchmark_phrasings` |
| Ground truth that needs manual review: no SQL, or SQL using `current_date`, `current_timestamp`, `now`, `rand`, `random` or `uuid` | warning | `genie_check_benchmark_review` |

An error exits 4; warnings alone exit 0. `--json` prints `ok`, `explained` (the statements sent to `EXPLAIN`),
`spaces` (each with its `findings`) and the build's `diagnostics`.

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

## Declare who may use the agent

Who may view, ask, edit or manage an agent is part of its declaration. Each `GeniePermission` names one level and
exactly one principal: a group, a user or a service principal (by its application id):

```python
from bricksmith.dab.genie import GeniePermission, GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales questions",
    warehouse_id="${var.warehouse_id}",
    sources=(TableSource(task="main.sales.orders"),),
    permissions=(
        GeniePermission("CAN_RUN", group="sales-analysts"),
        GeniePermission("CAN_MANAGE", group="data-platform"),
        GeniePermission("CAN_RUN", service_principal="<application id>", api_caller=True),
    ),
)
```

The levels are `CAN_VIEW`, `CAN_RUN`, `CAN_EDIT` and `CAN_MANAGE`. They render into the bundle resource's
`permissions` list, so a deploy sets them like any other bundle permission. Keep the identity that deploys the
bundle at `CAN_MANAGE` in the list. A space with no `permissions` renders as before.

`api_caller=True` marks a service principal that calls the Genie API (an app, a scheduled report). It changes
nothing in the workspace; it lets cost reports separate API callers from human users. The build fails with a
`genie_permission` finding when a level is unknown, an entry names zero or several principals, the same principal is
declared twice, or `api_caller` is set on a user or group.

## Check the grants consumers need

Genie answers with each user's own Unity Catalog permissions, so a missing grant shows up only as empty or refused
answers. Every principal declared at `CAN_RUN` or above is a consumer. `bundle genie-grants` checks, for each
consumer of each space, the grants its answers need:

```bash
bricksmith --profile <profile> --target dev bundle genie-grants --project .          # text
bricksmith --profile <profile> --target dev bundle genie-grants --project . --json   # one object with `spaces`
```

| Code | Missing grant |
| --- | --- |
| `genie-grant-use-catalog` | `USE CATALOG` on the catalog of a source or function |
| `genie-grant-use-schema` | `USE SCHEMA` on the schema of a source or function |
| `genie-grant-select` | `SELECT` on a table or metric view |
| `genie-grant-execute` | `EXECUTE` on a SQL function |
| `genie-grant-warehouse` | `CAN USE` (or higher) on the space's warehouse |

Each finding names the space, the principal, its identity kind, the object and the privilege. `ALL PRIVILEGES`
counts for any Unity Catalog privilege. The command exits 4 when anything is missing and 0 otherwise. It only reports:
grant the privileges yourself, as a deliberate change. Each space also lists its declared principals with
`identity` and `api_caller`.

Objects whose name holds a bundle variable (`${...}`) and grants the profile may not read are listed as `unchecked`,
never as missing or present. The warehouse check reads the principal's own entry and, for users and groups, the
workspace `users` group; access through a nested group shows up as missing, so confirm the membership before
granting. Ownership alone is not a grant: an owner with no grant shows up as missing too. The check needs the `sdk`
extra and is separate from `genie-preflight`, so it never blocks a deploy.

## Adopt an existing space instead of duplicating it

With `--inventory`, `genie-preflight` also checks the plan: when it would `create` a declared space whose title a
deployed space already carries, the command exits 4 before `--apply` can deploy and prints the call that adopts it:

```bash
databricks bundle deployment bind sales <space id>
```

Bind it, run the preflight again, and the plan updates the space instead of creating a second one. Nothing is bound,
renamed or deleted by bricksmith.

When two or more deployed spaces already carry the declared title and the plan would `create` the declared space, the
command also exits 4 and lists every candidate id (`ambiguities` in `--json`). Databricks does not keep titles unique,
so bricksmith cannot choose for you: keep one space, delete or rename the others in the workspace, and run the
`bind` call above with the id you kept. A declared space the plan only updates is never blocked by this check.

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
3. compares verdicts by stable benchmark key. The eval results carry only the question text, so the published run is
   keyed through the published space's own benchmark ids, read from its serialized body
   (`genie.get_space(include_serialized_space=True)`, which needs CAN EDIT): a benchmark reworded since the deploy still
   meets its candidate by `id`. A benchmark with no `id`, or an unreadable body (reported as a note, matching by
   question text), can only meet by text; a key present in only one run is listed as an `unmatched` finding and does not
   fail the run. Reading the serialized body works on the free tier for the caller who owns the space ([evidence](../project/evidence/genie-lifecycle-free.md)); a caller without CAN EDIT is unproven. A question that passes in the published space and fails in the candidate
   is a regression and the command exits 4, as does a run that does not finish `DONE`;
4. trashes the rehearsal space unless `--keep` is given, even when a benchmark fails.

A space whose `warehouse_id` is a bundle variable needs `--warehouse-id` for the rehearsal. The published space is only
read. Runs are stored under `.bricksmith/genie/<space>/rehearsal/candidate` and `.../published`; `--json` prints both
benchmarks and every change. A project with no published space has nothing to compare with, and the report says so.

## Promote to a protected target

On a [protected target](bundles-and-jobs.md#deploy-guard), `bundle apply --apply` and `bundle genie-preflight --apply`
change an agent only when a rehearsal of the revision being deployed passed. Two optional keys tune the gate:

```toml
[targets.prod]
protected = true
origins = ["svc-pipeline"]
branch = "main"
genie_min_pass_rate = 0.9      # share of graded benchmarks that must pass (GOOD); NEEDS_REVIEW counts as not passing
genie_recreate = ["sales"]     # agents whose recreation is a declared migration
```

After the deploy guard passes, each declared agent is compared with the target's **ledger**: a JSON file in the
workspace beside the deploy marker (`<marker>.genie.json`, default
`/Shared/.bricksmith/deployed/<project-dir>-<target>.genie.json`) holding the last five deployed bodies of every agent,
each stamped with the revision that deployed it. An agent whose title and serialized body match the latest entry is
unchanged and needs nothing. A changed agent, or one the ledger has never seen, needs **rehearsal evidence**: the latest
finished candidate run under `.bricksmith/genie/<space>/rehearsal/candidate` whose revision is `HEAD` and whose target is
the protected target. Produce it at that revision with:

```bash
bricksmith --profile <profile> --target prod bundle genie-rehearse --project . --space sales --apply
```

The run must also carry the fingerprint of the body being deployed (`genie-rehearse` stamps it), so a rehearsal of
another body, or a run stored without a fingerprint, is not evidence; rehearse again. The evidence passes when the run
graded at least one benchmark, the published agent's run for the same revision and target finished (an unfinished one
blocks, because no regression check is possible), no question that passed in the published agent during the same
rehearsal fails in the candidate, and the pass rate meets `genie_min_pass_rate` when declared. Otherwise
nothing is deployed and the command exits 4 with `genie_gate_refused`, naming each agent and reason. Keep `.bricksmith/`
in `.gitignore` (the template does), because the deploy guard refuses untracked files.

A plan that deletes or recreates an agent (a key or folder change) loses its id, conversations and monitoring history,
so on a protected target it is refused unless the key is listed in `genie_recreate`; `--allow-destroy` is still needed.
Remove the entry once the migration is deployed.

After a gated deploy the ledger gains one entry per changed agent. The first guarded deploy after upgrading has no
ledger yet, so every agent needs a rehearsal once. The ledger holds SQL and instructions, never credentials; restrict
its folder like the marker's.

### Roll back an agent

`bundle genie-rollback` restores an earlier body from the ledger through the Genie API:

```bash
bricksmith --profile <profile> --target prod bundle genie-rollback --project . --space sales            # preview
bricksmith --profile <profile> --target prod bundle genie-rollback --project . --space sales --apply
```

The preview lists the recorded bodies, oldest first, marking the current one and the one to restore: the previous
entry, or the latest earlier entry deployed at `--to <revision>` (a prefix works). With `--apply` the origin check runs,
the space is found by the current title (exactly one, else pass `--space-id`), its body and title are replaced, and a
`rollback` entry is added to the ledger. A body whose warehouse is a bundle variable needs `--warehouse-id`. The bundle
still declares the newer body, so revert the declaration too: the next deploy brings the declared body back through the
gate. Gating on Agent mode benchmarks is unproven while the public evaluation API grades chat mode only.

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
  `.bricksmith/genie/<space>/`; the template ignores `.bricksmith/`, so add it with `git add -f` if the team should
  share the baseline). The platform's assessment of each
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

When an agent already in production misbehaves, start from the [Genie agent runbooks](genie-runbooks.md): `bundle genie-doctor` checks its health in one pass and each incident has a numbered runbook.

## Track usage and feedback

`GenieUsageTable` is a table base that loads Genie usage into project tables. Each concrete task sets `usage` to one
kind, and the kind fixes the table's schema, merge keys and primary key. Declaring `schema`, `keys` or `primary_key`
yourself is refused. Each run merges the rows it collects, so history builds up across runs. A run with nothing new
writes nothing.

| `usage` | One row per | Source |
|---|---|---|
| `messages` | message: space, conversation, created time, status, `failed`, rating, `has_sql` | the Genie API, the recent conversations of each space |
| `feedback` | rating of a message (`source = rating`) or triage row (`source = triage`: class, decision, spec, reviewer, corrected SQL, instruction line) | the Genie API and the portal's triage log |
| `benchmarks` | question of each stored benchmark run: verdict, run time, assessment, reasons, generated SQL, `manual`, `mode`, `revision`, `target` and `regression` | the runs `bundle genie-test --benchmark`, `genie-rehearse` or a scheduled `usage_run_benchmarks` task store |
| `cost` | warehouse, day and SKU: usage quantity and list cost | `system.billing.usage` joined with `system.billing.list_prices` |
| `agent_cost` | day, agent, warehouse and identity: the agent's SQL list cost, never above the warehouse line | `system.query.history` (estimate) or `system.billing.attributed_cost` (attributed), within `system.billing.usage` |
| `model_cost` | day, surface, identity type and SKU: Genie model usage, free or billed | `system.billing.usage` (origin product `GENIE…`) joined with `system.billing.list_prices` |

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

## Attribute cost per agent

A Genie agent costs in two places. The SQL it runs is billed by its warehouse, and the model usage is billed under a
`GENIE` origin product without the agent's id. Two more usage kinds split them:

```python
class GenieAgentCost(GenieUsageTable):
    usage = "agent_cost"
    usage_warehouses = ("<warehouse-id>",)
    usage_sql_cost = "estimate"  # or "attributed"
    usage_latency_days = 2  # the last 2 days are written complete = false
    usage_by_identity = False  # True writes the run-as user or service principal itself


class GenieModelCost(GenieUsageTable):
    usage = "model_cost"
```

**SQL cost per agent.** With `usage_sql_cost = "estimate"` (the default) each agent gets the share of its warehouse's
daily list cost that its queries' total duration takes among *all* the queries on that warehouse that day, read from
`system.query.history` through `query_source.genie_space_id`. It is an estimate: every row says `method = estimate`.
With `"attributed"` the rows come from `system.billing.attributed_cost`, a beta table, and carry no identity split.
Either way the agents' total on a warehouse and day never exceeds that warehouse's line (`warehouse_list_cost`), and
attributed rows that would exceed it are scaled down and marked `capped`. Never add the agent rows to the warehouse
line: they are a share of it.

**Model usage.** `model_cost` groups the Genie model usage by `surface` (`usage_metadata.genie.surface`, such as
`GENIE_AGENTS`), identity type and SKU. The billing rows carry no agent id, so this part is reported per surface, never
per agent. A SKU with no list price in force, or a zero one, is `free` and its `list_cost` is null; free allowances and
promotions are read from the tables, never assumed. Service principals are billed like users, so the identity type is
what separates an app calling the API from people asking questions.

**Identity type.** An identity shaped like an application id is a `service_principal`, one with `@` a `user`, anything
else `unknown`. The identity itself stays empty unless `usage_by_identity = True`, so no personal identifier lands in
the table by default.

**Latency.** Billing rows arrive hours late. The last `usage_latency_days` days are written `complete = false`, and the
next run rewrites them, since each run merges by day.

### Budgets and alerts

`bricksmith.monitor.genie_cost` measures one month of `agent_cost` rows (and `messages` rows, for answered messages)
against declared monthly budgets:

| Metric | Value |
|---|---|
| `genie_sql_cost` | the agent's SQL list cost so far this month |
| `genie_answered` | messages that did not fail |
| `genie_cost_per_answer` | SQL list cost / answered messages (`unavailable` with none) |
| `genie_budget_used` | SQL list cost / the agent's monthly budget |

```python
from bricksmith.monitor.genie_cost import GenieBudget, monitor_genie_cost

budgets = (GenieBudget("<space-id>", monthly=500.0, thresholds=(0.8, 1.0)),)
report = monitor_genie_cost(agent_cost_rows, messages_rows, budgets, month="2026-12")
```

Each agent fires at most one `genie_budget` alert per run: the highest threshold its spend crossed, `critical` at or
above the whole budget and `warning` below it. Its `subject` names the agent, the month and the threshold, so a
notifier sends each crossing once. Days still inside the latency window are counted (a partial day can only
under-report spend) and the measurement's `complete_through` names the last complete day. `report.daily` holds the
per-day rows: SQL cost, answered messages and cost per answer.

```bash
bricksmith --json monitor genie-cost --agent-cost agent_cost.jsonl --messages messages.jsonl \
  --budgets genie-budgets.json --month 2026-12 --fail-on-alert   # exit 4 when a budget alert fires
```

`--budgets` is a JSON list of `{"agent": "<space-id>", "monthly": 500, "thresholds": [0.8, 1.0]}`; `--month` defaults
to the current UTC month. Without `--budgets`, the budgets come from `[genie.budgets.<agent>]` in `bricksmith.toml`
(`monthly`, `thresholds`); `bundle genie-doctor` and the `genie` routine read the same table by declared agent key. With
`--from-tables --warehouse <id>` in place of `--agent-cost` and `--messages`, the rows come from the declared usage
tables ([Genie agent runbooks](genie-runbooks.md#read-the-rows-from-the-usage-tables)).

### Check the Genie warehouses

Tags on a warehouse reach every billing row it produces, and a budget policy groups its spend. Declare what Genie
warehouses must carry in [`[bundle.genie_warehouses]`](bundles-and-jobs.md#genie-spaces), then check them before a
deploy:

```bash
bricksmith --profile <profile> bundle genie-warehouses --project .
```

The command reads each distinct warehouse of the target's declared spaces once. A missing or different tag, or a
different budget policy, fails it (exit 4). A warehouse that cannot be read, a policy the warehouse does not report and
a warehouse id that is still a bundle variable are reported as `unknown`: never a pass, never a failure. The check only
reads; it never tags a warehouse or attaches a policy.

**Message text stays out by default.** The question, the answer, the generated SQL (it can quote values a user typed),
the triage note, the triage question excerpt, the corrected SQL and the proposed instruction line are written as null. Benchmark rows are not message text: their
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

## Turn triaged feedback into proposed changes

The portal's Genie screen triages a wrong or unanswered message into a class and a decision. A triage can also carry
the fix: the **corrected SQL** that answers the question and one **instruction line** for the agent. Both are stored in
the triage log and, through a `feedback` usage table, in a table everyone reads.

`bundle genie-propose` turns the latest `fix` triage of each message into proposed changes to the declaration. It is
offline: it reads the declaration and the triage rows, and never calls the workspace.

```bash
bricksmith bundle genie-propose sales --space-id <space-id>                 # preview, writes nothing
bricksmith bundle genie-propose sales --space-id <space-id> --apply         # write genie/sales.py
bricksmith bundle genie-propose sales --space-id <space-id> --feedback feedback.jsonl \
    --messages messages.jsonl --max-age-days 7                              # shared table rows, backlog age
```

| Triage | Proposal |
|---|---|
| corrected SQL with a question | a new `Benchmark(question, sql)` |
| corrected SQL, class `source-field`, `grain-measure`, `filter-value` or `join` | also an `ExampleSql(question, sql)` |
| instruction line | a line appended to `instructions` |
| class `out-of-scope`, `missing-data` or `ground-truth`, or no SQL and no line | skipped, with the reason |

The triage comes from `--triage FILE` (the log, default `[portal.genie] triage_path`) or `--feedback FILE` (rows of the
`feedback` usage table, `.csv` or `.jsonl`). `--space-id` names the deployed agent the rows refer to; `sales` is the
declared key. A question already benchmarked, an example already declared and a line already present are skipped, so
running the command again proposes nothing new.

**`--apply` edits the file where the agent is declared.** It inserts the new items into the `benchmarks=`,
`examples=` and `instructions=` tuples of the `GenieSpaceSpec(...)` call (adding a missing keyword and import), and
keeps the rest of the file, comments included. Before writing, it imports the edited text and refuses unless it
declares exactly the agent plus the proposals; a field that is not a tuple literal is refused too, and you add the
printed Python by hand. Review the diff, run your formatter, and run `bundle genie-check` before deploying.

**Thumbs-down backlog.** With `--messages` (rows of the `messages` usage table) the command also reports the negative
ratings nobody triaged for that agent: how many, and the oldest age in days. `--max-age-days` is the service level:
the command exits 4 when an untriaged thumbs-down is older, so a scheduled job can alert on it. `--from-tables` reads
the `messages` and `feedback` usage tables instead of `--messages` and `--feedback`; the tables hold no message text, so
pass `--triage FILE` when the proposals need the question and the corrected SQL. The `genie` routine runs this age check
for every agent ([one pass](genie-runbooks.md#one-pass-over-every-agent)).

**Lines of the log that cannot be read.** When the command reads the triage log, the JSON holds `unread_lines`, and the
text output starts with the number when it is not zero. A triage on an unread line counts as absent: a proposal may be
missing, or be one that such a line replaced, and the count of thumbs-down not triaged can be too high. The number of
unread lines sets no exit code by itself, but with `--max-age-days` a thumbs-down older than the limit whose triage is
only on unread lines makes the command exit 4. The `feedback` usage table is built without those lines, with a warning
in the task's log.

## Monitor answer quality and drift

`bricksmith.monitor.genie` turns the `messages` and `benchmarks` rows into one measurement per agent and metric, then
evaluates alert rules over them. It is pure Python over rows (no Spark, no SDK), so the same call runs in a job over
the tables and on a laptop over exported rows.

| Metric | Value | Rows |
|---|---|---|
| `genie_pass_rate` | passes / graded questions (`pass` + `fail`; `review` is left out) in the latest run | `benchmarks` |
| `genie_pass_rate_drop` | the previous run's pass rate minus the latest's; positive is worse | `benchmarks` |
| `genie_new_bad` | `regression` rows in the latest run | `benchmarks` |
| `genie_sql_shape_changed` | questions whose generated SQL changed shape since the previous run | `benchmarks` |
| `genie_failure_rate` | failed messages / messages in the window | `messages` |
| `genie_negative_rate` | negative ratings / rated messages | `messages` |
| `genie_unanswered_rate` | messages that did not fail and returned no SQL / messages that did not fail | `messages` |

The agent is `space` on benchmark rows and `space_id` on message rows. A metric that needs a previous run is
`unavailable` after the first one. The SQL shape ignores string and number literals, spacing and case, so a changed
filter value is not a change and a changed table, join or aggregate is. Each measurement's `count` is its
denominator, so `min_count` on a rule keeps thin windows quiet.

**Thresholds.** `default_rules()` alerts on a pass-rate drop above 0.1, any new BAD question, any SQL shape change (at
`info`) and failure, negative or unanswered rates above 0.2 over at least 10 messages. Declare your own
[`AlertRule`](monitoring.md#alert-rules) values to change them. Each breach becomes one `bricksmith.ops.AlertEvent`
of kind `genie_quality` whose message and `details` name the agent, the revision and the target of its latest
benchmark run; deliver it with `AlertNotifier` like any other monitor alert.

```python
from bricksmith.monitor.genie import monitor_genie
from bricksmith.ops import AlertNotifier

report = monitor_genie(messages_rows, benchmark_rows, window_start="2026-12-01", window_end="2026-12-08")
for alert in report.alerts:
    AlertNotifier([my_adapter]).notify(alert)
```

**Command line.** `bricksmith monitor genie` reads `.jsonl` or `.csv` rows exported from the tables:

```bash
bricksmith --json monitor genie --messages messages.jsonl --benchmarks benchmarks.jsonl \
  --rules genie-rules.json --window-start 2026-12-01 --window-end 2026-12-08 --fail-on-alert   # exit 4 on alert
bricksmith monitor genie --benchmarks benchmarks.jsonl --project . --changed-table main.sales.orders
```

`--from-tables --warehouse <id>` replaces `--messages` and `--benchmarks` with the declared usage tables.

`--rules` is a JSON list of `AlertRule` fields (`name`, `metric`, `op`, `threshold`, `severity`, `min_count`, ...);
without it the defaults apply.

**Re-benchmark after a source change.** When a source table's schema or contents change outside the code (a
`--changed-table`), the command lists under `rebenchmark` the declared agents whose sources read it, matched by full
name or by table name. In Python, `bricksmith.affected.spaces_reading(root, tables)` returns the same keys. A change
to the task code that writes the table is already caught by `bricksmith tasks affected --only genie_spaces`.

Agent-mode answers have no grading API, so the benchmark metrics describe chat mode only.
