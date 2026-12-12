---
type: how-to
title: "Bundles and jobs"
description: "How to define Databricks bundle resources and jobs in Python."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-07T19:00:00-03:00"
audience: both
authority: current
---

# Bundles and jobs

bricksmith defines bundle resources in Python; nothing is generated to YAML. The project's
`databricks.yml` keeps the bundle, variables and targets, and points at the loader:

```yaml
bundle:
  name: my_project
python:
  venv_path: .venv
  resources:
    - "bricksmith.dab:load_resources"
targets:
  dev:
    mode: development
```

The Databricks CLI and `databricks-bundles` (extra `bundle`) must be installed together at the same
version. Resources not covered by Python (for example Beta kinds) stay hand-written in YAML; list them in
`preserved` so validation can warn about key collisions. bricksmith never reads, changes or deletes them.

## Declare resources and jobs

Resources and jobs live in `bricksmith.toml`; job tasks other than bricksmith runs are [workflow tasks](#workflow-tasks):

```toml
[bundle]
wheel = "dist/bricksmith-*.whl"      # the dependency of every bricksmith task (serverless environment)
environment_version = "3"
manage_schemas = true                # schemas of discovered scopes are bundle resources
manage_catalogs = false              # catalogs are only referenced unless you opt in
preserved = ["jobs.legacy_export"]

[bundle.schemas."main.sales"]
owner = "analysts"                   # becomes an ALL_PRIVILEGES grant
targets = ["prod"]                   # omit to deploy to every target

[bundle.volumes.landing]
schema = "main.sales"

[jobs.nightly]
select = ["main.sales.*"]            # task ids or patterns; exclude = [...] drops tasks
schedule = "0 0 2 * * ?"             # Quartz cron; or trigger_tables = ["main.sales.raw_orders"]
timezone = "UTC"
max_concurrent_runs = 1
timeout_seconds = 3600
notify_failure = ["ops@example.com"]
run_as_service_principal = "<application-id>"
```

Each selected bricksmith task runs through `bricksmith-run` with the project path of the deployed bundle files. A task that fails (or is blocked) ends `bricksmith-run` with exit code 5 and fails that job task, so the job run ends failed and orchestration and alerts see it. A monitor check that errors under the default `gate.on_error: warn` is recorded as an `error` outcome and does not fail the task; set `on_error: fail` to fail it. Redeploy the bundle after upgrading so the job installs a wheel with this behavior.
Order inside the job mirrors the dependency graph.

## Budget policies

A job may name a serverless budget policy, rendered as the job's `budget_policy_id`:

```toml
[jobs.nightly]
select = ["main.sales.*"]
run_as_service_principal = "<application-id>"
budget_policy = "<policy-id>"
```

`bricksmith bundle plan` reads the policy's access list and fails the plan (validation exit) when the job's run-as
identity, or the deploying identity when the job has no `run_as_*`, has no `CAN_USE` or `CAN_MANAGE` on it. The message
names the job, the identity and the policy; grant the permission and plan again, instead of finding out at deploy.
When the workspace cannot answer (the policy is unreadable, or access is granted through a group the check does not
resolve) the plan prints a warning and the `budget_policies` field of `--json` carries `unknown`: that is not a pass.
Projects that declare no `budget_policy` make no extra call. The check only reads; it never creates a policy.

## Classic job clusters

Jobs run on serverless compute unless a job names a classic cluster ([decision 0032](../decisions/0032-per-job-classic-compute.md)).
Declare clusters in `[bundle.clusters.<name>]` and select one per job; `[bundle] compute` still accepts only
`serverless`:

```toml
[bundle.clusters.heavy]
spark_version = "15.4.x-scala2.12"   # required
node_type_id = "n2-standard-8"       # required
min_workers = 2                      # an autoscale range, or num_workers = 4, or single_node = true
max_workers = 8
data_security_mode = "SINGLE_USER"   # the default
policy_id = "<cluster-policy-id>"    # optional
spark_conf = { "spark.sql.shuffle.partitions" = "400" }
custom_tags = { team = "analytics" }

[jobs.nightly]
select = ["main.sales.*"]
cluster = "heavy"                    # omit for serverless
```

A job on a cluster renders `job_clusters` and gives every code-running task (bricksmith, notebook, script, wheel, JAR,
`SparkSubmit`, dbt) its `job_cluster_key` and `libraries`, instead of the serverless `environments` entry. The wheel and
task `libraries` become `whl`, `jar` or `pypi` libraries by suffix (`.whl`, `.jar`, anything else is a pip requirement).
`single_node = true` sets `num_workers` to 0 and adds the single-node profile, master and tag unless you set them.
`spot_executors = "aws"`, `"azure"` or `"gcp"` keeps the driver on demand and puts every executor on spot capacity
with an on-demand fallback: it renders that cloud's attributes (`aws_attributes`, `azure_attributes` or
`gcp_attributes`) with `first_on_demand = 1` and the cloud's spot-with-fallback availability. It needs executors, so a
`single_node` cluster refuses it; a cluster without it renders no attributes key, exactly as before. A multi-node
[worker class](running.md#a-multi-node-class-for-tasks-that-do-not-fit-one-node) is sized from such a cluster.
`SparkSubmit` tasks and `SparkJar` tasks on any `environment_version` are allowed on a cluster. An unknown cluster name is
`unknown_cluster`; a malformed cluster fails when the project file is read. One cluster per job; existing cluster ids,
pools and per-task compute are not supported.

Free Edition has serverless only, so cluster jobs are checked offline against the bundle schema; a live run on a classic
cluster is **unproven** until someone runs it on a workspace that has one.

## Genie spaces

A Genie space is declared in Python and rendered as a `genie_spaces` resource through `[bundle] genie_spaces`; see
[Genie spaces as code](genie-spaces.md).

The warehouses those spaces run on are not bundle resources, but the project may declare what each of them must carry
for cost reporting, in `[bundle.genie_warehouses]`:

```toml
[bundle.genie_warehouses]
budget_policy = "<policy-id>"     # optional
[bundle.genie_warehouses.tags]    # optional; declare tags, budget_policy or both
cost_center = "<value>"
```

`bricksmith bundle genie-warehouses` reads each warehouse and reports what differs; it never changes one. See
[Check the Genie warehouses](genie-spaces.md#check-the-genie-warehouses).

## Workflow tasks

Databricks job tasks that are not bricksmith runs are task classes too, in the same tree and graph, selected like
any other task. A workflow task writes nothing; it waits for other tasks through `after`, which names task ids or
task names in the same schema. A local `bricksmith run` plans it as skipped: it runs only in a deployed job.

```python
# catalogs/main/sales/workflow.py
from bricksmith.tasks import Condition, Notebook, PythonScript, RunJob


class Gate(Condition):
    left = "{{job.parameters.rows}}"
    op = "GREATER_THAN"
    right = "0"
    after = "agg"  # main.sales.agg


class Export(PythonScript):
    path = "src/export.py"
    parameters = ["--format", "csv"]
    after = "gate:true"  # only on the condition's true branch


class Report(Notebook):
    path = "src/report.py"
    base_parameters = {"label": "nightly"}
    after = "export"
    max_retries = 1


class Publish(RunJob):
    job = "publish"  # another job's key in [jobs]
    after = "gate:true"
```

| Base | Attributes |
|---|---|
| `Notebook` | `path`, `base_parameters` |
| `PythonScript` | `path`, `parameters` |
| `PythonWheel` | `package_name`, `entry_point`, `parameters`, `libraries` |
| `SparkJar` | `main_class_name`, `parameters`, `libraries` |
| `SparkSubmit` | `parameters` (only on a job that [selects a cluster](#classic-job-clusters)) |
| `Sql` | `warehouse_id` and exactly one of `query_id`, `file` or `alert_id`; `parameters` |
| `Dbt` | `commands`, `project_directory`, `profiles_directory`, `catalog`, `schema`, `warehouse_id` |
| `Pipeline` | `pipeline_id`, `full_refresh` |
| `Condition` | `left`, `op` (default `EQUAL_TO`), `right`; dependents wait for `"<id>:true"` or `"<id>:false"` |
| `ForEach` | `iterate` (a workflow class of the same module), `inputs` (a literal list or a task value reference), `concurrency` |
| `RunJob` | `job` |
| `Dashboard` | `dashboard_id`, `warehouse_id` |
| `PowerBi` | `connection_resource_name`, `power_bi_model`, `tables`, `warehouse_id`, `refresh_after_update` |
| `CleanRoomNotebook` | `clean_room_name`, `notebook_name`, `notebook_base_parameters` |

`PythonWheel` and `SparkJar` run in the job's serverless environment, whose only dependency is the bricksmith wheel.
`libraries` adds your own to it: a `PythonWheel` entry (wheel or volume path, or a pip requirement) joins the
environment `dependencies`, a `SparkJar` entry (jar or volume path) joins `java_dependencies`. Entries of every task of a
job are merged in order without duplicates. A job with a `SparkJar` task needs `environment_version = "4"` or later in
`[bundle]`, else the build reports `unsupported_option`. `SparkSubmit` has no serverless form, so the build reports
`unsupported_serverless_task`; use `SparkJar`, or run the job on a [classic cluster](#classic-job-clusters).

Every workflow task also takes `timeout_seconds` and `max_retries`. Script and notebook paths are relative to the
bundle root; notebook paths keep their extension (`src/report.py`, `src/report.ipynb`). The job task key derives
from the task id (`main_sales_gate`). A `ForEach`'s inner class runs inside it and is not a job task of its own.
`[[jobs.<key>.steps]]` tables are no longer read: `bricksmith.toml` fails with a pointer to these classes.

## Splitting work across jobs

A job cannot silently lose a producer. If `main.sales.clean` is selected without `main.sales.raw`, validation
fails with `missing_producer`. When the producer lives in another job, say how readiness is guaranteed on
the consuming job:

```toml
[jobs.publish.contracts]
"main.sales.raw" = "run_job:ingest"   # publish starts ingest first (run-job task, wired for you)
"main.ref.codes" = "trigger"          # publish's trigger_tables includes codes' output table
"main.sales.fx"  = "external"         # produced outside bricksmith; acknowledged
```

`trigger_tables` are logical table names, like task `outputs`: the build resolves each to the physical name the
table has on the target in force ([Physical names per target](#physical-names-per-target)), so one value works on
every target. A table no task produces is emitted as written.

## Deployment units

A project is one bundle by default. A larger project can split into **deployment units**, each a bundle root with its
own state, so one plan, one approval and one failure covers one unit instead of everything
([decision 0033](../decisions/0033-deployment-units.md)). Units are opt-in: without a `[units]` table nothing changes.

```toml
[units.ingest]
select = ["main.raw.*"]               # task ids or patterns; every task belongs to exactly one unit
                                      # root defaults to units/ingest

[units.serve]
root = "deploy/serve"                 # the unit's bundle root, relative to the project root
select = ["main.sales.*"]
owns = { "jobs.nightly" = "starts beside its caller" }   # override: address -> justification
```

Ownership is decided, never guessed:

- a **job** goes to the unit that holds most of its selected tasks;
- a managed **schema** follows the tasks of its scope, a managed **volume** its schema, and a managed **catalog** the
  tasks of its schemas;
- a **Genie space**, a `preserved` hand-written entry or a schema with no task has no basis and needs `owns`;
- an `owns` entry wins over the rule and must carry a justification.

A task no unit selects (`unowned_task`) or two units select (`unit_overlap`), a tie (`ambiguous_owner`), a resource
with no basis (`unowned_resource`) and an override of an unknown address (`unknown_override`) fail validation.
Referenced (unmanaged) catalogs, schemas and volumes deploy nothing and are visible to every unit.

```bash
bricksmith bundle units                         # each unit, its root and what it owns, with the reason
bricksmith bundle resources --unit ingest       # only that unit's resources
bricksmith --profile <profile> --target dev bundle plan --unit ingest --save ingest.json
bricksmith --profile <profile> --target dev bundle apply ingest.json --apply
```

`bundle plan --unit` runs the Databricks CLI in the unit's root and fails (exit 4) if the plan lists a resource
another unit owns; in a project with units, `bundle plan` without `--unit` is refused. The saved plan records its
unit, and `bundle apply` deploys from that root. The unit is always a parameter; the project root, with its one
`bricksmith.toml`, stays the place commands run from.

Each unit root holds the same minimal, static `databricks.yml` as a single-bundle project, written once by hand or by
the template and never generated:

```yaml
bundle:
  name: my_project_ingest
python:
  venv_path: ../../.venv
  resources:
    - "bricksmith.dab:load_resources"
targets:
  dev:
    mode: development
```

`load_resources` finds the project's `bricksmith.toml` above the unit root and adds only that unit's resources; run
from the project root of a project with units, it refuses. Moving a resource from one unit to another recreates it:
the plan's destroy policy blocks that until you review it.

### Contracts between units

A unit deploys whole resources, so an edge crosses units only between jobs of different units: a task that reads a
producer running in another unit's job. Such an edge needs one of the [cross-job contracts](#splitting-work-across-jobs),
or validation fails with `cross_unit_edge` ([decision 0034](../decisions/0034-cross-unit-contracts.md)):

```toml
[jobs.report.contracts]
"main.raw.*"     = "run_job:load"   # start the other unit's job by name
"main.ref.codes" = "trigger"        # wait for a table the other unit writes
"main.sales.fx"  = "external"       # an input this unit acknowledges and does not produce
```

Inside one bundle `external` still cannot cover a bricksmith job; across units it is the acknowledged input.

A started job of another unit is resolved **by name at deploy time**: `bricksmith bundle plan --unit` and
`bundle apply` look the job up in the workspace of the selected profile and hand its id to the resource loader. No
id is written to a project file, and the unit root's `databricks.yml` stays the static file above. A copy that a
development-mode target deployed for you (`[dev <you>] <name>`) wins over the exact name; no match fails with the
unit to deploy first, and two jobs with the same name fail until the name is unique. A raw `databricks bundle deploy`
of a unit that starts another unit's job refuses, pointing to `bricksmith bundle plan --unit`.

Deploy order follows `run_job` contracts: a unit deploys after the units whose jobs it starts. `trigger` and
`external` are met at run time and impose no order, and units that start each other's jobs fail with `unit_cycle`.
`bricksmith bundle units` shows each unit's `after` units, every contract between units and the deploy order:

```text
unit ingest  root=units/ingest
  jobs.load  (1 of 1 tasks)
unit serve  root=units/serve  after=ingest
  jobs.report  (1 of 1 tasks)
contract run_job: jobs.report (serve) -> jobs.load (ingest)
deploy order: ingest, serve
```

### Versioned code artifact

Without more, a unit root's `databricks.yml` must sync the project root (`sync: paths: ["../.."]`) so its bricksmith
tasks find `bricksmith.toml` and the task folders: every unit then carries a copy of all the code, a change in shared
code reaches every unit, and two units deployed at different times run different code. A unit can instead **pin a
version of the project's code artifact** ([decision 0035](../decisions/0035-unit-code-artifact.md)):

```toml
[bundle.artifact]
package = "my_project"   # the import package carrying bricksmith.toml and the task folders
source  = "/Volumes/ops/release/wheels/my_project-{version}-py3-none-any.whl"   # or "my_project=={version}"

[units.ingest]
select  = ["main.raw.*"]
version = "1.4.0"

[units.serve]
select  = ["main.sales.*"]
version = "1.3.2"
```

In the unit's slice (`bundle resources --unit`, `bundle plan --unit`, `load_resources` in the unit root) every job
depends on the pinned artifact instead of `[bundle] wheel`, and every bricksmith task runs with
`--project package:my_project`: `bricksmith-run` finds the installed package without importing it and uses its
directory as the project root. A unit redeploys new code only when its `version` moves. `bundle units` shows each
pin (`version=1.4.0`, and `version`/`artifact` in `--json`).

- `[bundle.artifact]` needs `[units]`, `source` must hold `{version}`, and a `version` needs `[bundle.artifact]`.
- With the artifact declared, a unit whose jobs run bricksmith tasks and that pins no version fails with
  `unpinned_unit`; `[bundle] wheel` becomes optional.
- bricksmith builds no wheel. Build and publish it with the project's own build backend, shipping `bricksmith.toml`
  and the task folders inside the package, for example with hatchling:

```toml
[tool.hatch.build.targets.wheel.force-include]
"bricksmith.toml" = "my_project/bricksmith.toml"
"catalogs" = "my_project/catalogs"
```

The pin and the `package:<name>` reference deploy on the free workspace, but running a job from a wheel in a volume
on its serverless compute is **unproven**: the run was refused at library installation
([evidence](../project/evidence/units-free.md)). The artifact carries bricksmith tasks only. Notebook, script and other workflow tasks that point at workspace files
still need those files synced into the unit's bundle. To see which units a branch reaches, run
`bricksmith tasks affected --base origin/main --units` ([select what a diff affects](affected.md#name-the-deployment-units-a-diff-reaches)).

### Stable resource paths

A Genie space or a dashboard cannot move to another folder without being recreated, so its folder must not follow
anything a unit changes. Declare it once, literally, in `[paths]`; it never derives from a unit's name or root
([decision 0036](../decisions/0036-stable-resource-paths.md)):

```toml
[paths]
"genie_spaces.sales" = "/Workspace/Shared/genie/sales"
"dashboards.usage"   = "/Workspace/Shared/dashboards"
```

- A declared folder becomes the space's `parent_path`. A space that declares a different `parent_path` fails with
  `path_conflict`; a `[paths]` entry for a space the project does not declare fails with `unknown_path`.
- A path must be absolute and hold no `${bundle.…}` or `${workspace.…}` reference. With units declared, a space whose
  own `parent_path` holds one fails with `unstable_path`: it would move with the bundle, and so with a unit.
- Renaming a unit or moving its `root` changes no folder, so nothing is recreated.
- Project code that builds a dashboard reads its folder with `bricksmith.dab.paths.folder(project, "dashboards.usage")`
  and passes it as `parent_path` (an empty string when none is declared).
- `bundle plan` names a recreation of such a resource (`recreate: genie_spaces.sales (…)`, and `recreations` in
  `--json`), and hints at adoption for a create.

To **adopt** a space that already exists in the workspace instead of creating a duplicate:

```bash
bricksmith bundle adopt --unit serve            # preview: which remote space each declared space binds to
bricksmith bundle adopt --unit serve --apply    # run `databricks bundle deployment bind` for each match
```

A space binds to the id declared in `[adopt]` (`"genie_spaces.sales" = "<space id>"`), else to the one remote space
with the exact same title. Two remote spaces with one title are never guessed: the command stops (exit 4) until `[adopt]`
names the id. A space with no match is left for the deploy to create. Adoption keeps the folder the space already has;
moving an existing remote folder is out of scope. Binding a Genie space needs a Databricks CLI whose
`bundle deployment bind` supports `genie_spaces`: that is **unproven** until it runs on a workspace.

### Moving resources between units

Splitting a unit, or moving tasks to another unit, changes which unit owns a job, a schema or a space. Deploying that
as is would delete the resource from the source unit and create it again in the destination. Move the deployment
state instead, with the Databricks CLI's own unbind and bind
([decision 0037](../decisions/0037-unit-migration.md), amended by [decision 0039](../decisions/0039-migration-resolves-jobs-and-spaces-first.md)):

```bash
git checkout <deployed revision>
bricksmith bundle units --json > before.json             # the ownership that is deployed now
git checkout <new revision>
bricksmith bundle units migrate --from before.json       # preview: moves, ordered steps, recreations
bricksmith bundle units migrate --from before.json --apply
```

- A **move** is an address whose unit changed. An address only in the working tree is created by its unit's next
  deploy; one only in `before.json` is deleted by its unit's next deploy (and `bundle plan` still guards that).
- The preview lists each move, the ordered steps and `recreations: N`. A move is a recreation when it cannot be
  unbound and bound: a hand-written `preserved` entry, or a source unit that is no longer declared. With any
  recreation the command exits 4 and `--apply` refuses.
- Steps run in order: every **unbind** in the source unit's root (`databricks bundle deployment unbind`), then every
  **bind** in the destination's root, following the deploy order. While unbinding, bricksmith sets
  `BRICKSMITH_UNIT_KEEP` so the source unit still declares what it releases; the remote resource is untouched.
- A job binds by its deployed name, a Genie space by its `[adopt]` id or exact title, a schema, volume or catalog by
  its full name. `--apply` resolves every job name and Genie title before the first unbind: a missing or ambiguous
  one stops it with nothing run (exit 4). A catalog, schema, volume or declared Genie id is taken as-is and is not
  proven deployed beforehand.
- A refused step stops the run; the report shows each step as `unbound`, `bound`, `failed (exit N): …` or
  `not run`. Rerun `--apply`, or bind what is left by hand with `bundle adopt`.
- Do **not** deploy the source unit before migrating: its deploy would delete what moves. Afterwards, deploy each
  affected unit in the printed order (`bundle plan --unit U --save F`, then `bundle apply F`).
- A `before.json` without units is refused: for a project that deployed as one bundle, use `--from-project` (below). Whether the CLI
  binds catalogs and Genie spaces is **unproven** until it runs on a workspace. Moving a job by unbind and bind is
  proven on the free workspace ([evidence](../project/evidence/units-free.md)): the job keeps its remote id. `unbind`
  takes no `--auto-approve`; `bind` does.

#### A project that has no units yet

A project adopting units for the first time has no `bundle units --json` to save. Declare the units in
`bricksmith.toml` (and give each its bundle root file), then take the project-root bundle as the source:

```bash
bricksmith bundle units migrate --from-project           # preview: every deployed resource moves out of the root
bricksmith bundle units migrate --from-project --apply
```

- The working tree stands for what the root bundle deployed: each address the target deploys moves from the
  project-root bundle (`(project)`, root `.`) to the unit that owns it now. A job or Genie space (by title) the root
  never deployed fails to resolve before the first unbind (exit 4). A catalog, schema, volume or declared Genie id is
  not proven: one the root never deployed is refused by the CLI at its own step, after earlier unbinds, so check the
  preview against what the root deployed; the report shows `failed` and `not run`, and a rerun finishes the rest.
- Every **unbind** runs in the project root, where `BRICKSMITH_UNIT_KEEP` makes the loader declare exactly the
  addresses being released (outside a migration the project root of a project with units still refuses); then each
  **bind** runs in its unit. `--from` and `--from-project` are exclusive and one is required; the preview is the
  default and `--apply` is the only way anything is called.
- The project-root bundle is retired: never deploy it again. Deploy each unit in the printed order.

## Declare the monitoring app

The monitoring workspace app (`bricksmith app`) is a Databricks App declared from Python too. Add
`bricksmith.app.bundle:load_resources` under `python: resources:` and set the variables `warehouse_id`,
`monitoring_scope` (`catalog.schema` of the monitoring tables) and `app_allow_host` (the host the platform proxy
forwards) per target. For more control call `monitoring_app(...)` from a resource function of your own:

```python
from bricksmith.app.bundle import monitoring_app


def load(bundle):
    return monitoring_app(
        warehouse_id="${var.warehouse_id}",
        scope="main.monitoring",
        allow_hosts=["my-app.example.com"],
        job_key="stability_run",  # the reprocess job: a job of this bundle, or job_id="123"
        role_groups=["operator=ops"],  # workspace group to role, see the app's authorization
    )
```

The app runs `bricksmith app --on-behalf-of`, binds the SQL warehouse with `CAN_USE` and the job with
`CAN_MANAGE_RUN`, and declares the `sql` user API scope so the platform forwards each caller's token (add
`postgres` through `scopes=` for a Lakebase accelerator). Needs `databricks-bundles` 1.28 or later.

The platform proxy forwards `Host: localhost:<DATABRICKS_APP_PORT>` (8000), not the public host, so list both as
`allow_hosts`: `["localhost:8000", "<public host>"]` (the public host is the `Origin` a browser sends). The platform
supports only the `apps`, `files`, `genie` and `sql` user scopes: reads and writes go through the warehouse with the
caller's token, and the reprocess run is started by the app's own identity through the `CAN_MANAGE_RUN` binding, after
the role check.

### Install the app with `uv`

Python 3.12 is required, and the Databricks Apps runtime defaults to 3.11 with `pip` when the app has a
`requirements.txt`. Give the app's source directory a `pyproject.toml` and a `uv.lock` and no `requirements.txt`:
the platform then runs `uv sync` and `requires-python` picks the interpreter.

```toml
# app/pyproject.toml
[project]
name = "my-monitoring-app"
version = "0.0.0"
requires-python = ">=3.12,<3.13"
dependencies = ["bricksmith[app]", "databricks-sdk"]

[tool.uv]
package = false

[tool.uv.sources]
bricksmith = { path = "./bricksmith-<version>-py3-none-any.whl" }  # or a pinned index release
```

Run `uv lock` in that directory before `databricks bundle deploy`. A wheel built from source changes hash on every
build, so lock after each build; with a released version from an index the lock is committed.

## Physical names per target

One project deploys to several targets with different physical names; task ids never change. Declare a
`[targets.<name>]` table in `bricksmith.toml` for each target whose names differ:

```toml
[mappings.catalogs]          # every target
core = "core"

[targets.dev]
catalog_prefix = "dev_"      # prepended to every physical catalog
schema_prefix = "{user}_"    # {user}, {branch}, {workitem} and {variant} come from BRICKSMITH_<NAME>
read_fallback = ["shared", "prod"]

[targets.dev.mappings.schemas]
sales = "sales_sandbox"

[targets.shared.mappings.catalogs]
core = "core_shared"

[targets.prod]
```

The target is the one in force: `--target` or `BRICKSMITH_TARGET`. A name is resolved in this order: an
explicit context mapping wins as written; otherwise the target's mapping, then `[mappings]`, then the logical
name, with the target's prefix in front. Placeholder values are lowercased and every character outside
`[a-z0-9_]` becomes `_`, so `BRICKSMITH_BRANCH=feature/ABC-1` gives `feature_abc_1`. `{workitem}` and `{variant}`
(`BRICKSMITH_WORKITEM`, `BRICKSMITH_VARIANT`) let a chain such as `read_fallback = ["variant", "prod"]` name each level
per work item and variant; the plan prints which level every input is read from. A missing value fails
with a configuration error. A target with no `[targets]` table, or no target at all, keeps the
`[mappings]` names. `bricksmith bundle resources --target dev`, `bricksmith tasks graph --target dev` and
`bricksmith run plan --target dev` all use the same names.

`read_fallback` is opt-in and lists other declared targets in the order to read from. It affects only plans for
that target; see [read fallback](running.md#reading-what-this-target-has-not-built).

## Inspect before deploying

```bash
bricksmith bundle validate            # exit 4 on errors, offline
bricksmith bundle resources           # readable plan of schemas, volumes, jobs and task dependencies
bricksmith --json bundle resources --target prod > snapshot.json
```

The snapshot is sorted and stable, so it can be committed and diffed. Unsupported task kinds, bundle-wide compute other
than serverless, a schedule combined with a trigger and similar mistakes fail here with a stable code, and
`load_resources` refuses to return resources for an invalid project.

## Review a deploy before applying it

`bundle validate` and `bundle resources` are offline. `bundle plan` asks the Databricks CLI what a deploy would do to
the remote workspace, without changing it, and prints one line per resource that changes (`+` create, `~` update,
`-` delete, `-/+` recreate) with a count per action:

```bash
bricksmith --profile <profile> --target prod bundle plan --save plan.json
```

Only resource keys and actions are printed, never the resource state. A plan that deletes or recreates a resource
exits 4; `--on-destroy warn` prints a warning and exits 0, and `--on-destroy allow` is silent. Profile and target come
from the global options, with no fallback to `DEFAULT`. The CLI must be one that supports `bundle plan -o json`.

`--save` writes the plan with the profile, target and a signature of the remote state it was computed against. The
file holds workspace paths, so it is created owner-only (`0600`); keep it out of version control.

```bash
bricksmith --profile <profile> --target prod bundle apply plan.json            # preview: re-plans and checks, deploys nothing
bricksmith --profile <profile> --target prod bundle apply plan.json --apply    # deploys exactly the reviewed plan
```

`bundle apply` plans again and refuses (exit 4, `stale_plan`) when any resource's action or remote state differs from
the saved plan, when the profile or target differs from the one saved, or when the saved plan deletes or recreates a
resource and `--allow-destroy` is missing. With `--apply` it runs `databricks bundle deploy --plan` on the saved
file, so the CLI applies the plan you reviewed rather than a fresh one.

## Protect a target

A target can be declared protected, so that a write or deploy reaches it only from the principals you name:

```toml
[targets.prod]
protected = true
origins = ["svc-pipeline"]   # the workspace identity (user name or service-principal id) allowed to write or deploy
```

`origins` is required on a protected target and refused on any other. The origin is the principal the context
authenticates as, read from the workspace (`sdk` extra); nothing the caller states about itself counts, and a person
and an agent are checked alike. Matching is exact and ignores case.

- A real run (`bricksmith run apply`, `run_plan`) whose target is protected starts only from a declared origin;
  `bundle apply --apply` and the Genie preflight deploy do the same right before `databricks bundle deploy`. Plans,
  previews and dry runs look nobody up. A refusal exits 4 (`origin_not_authorized`) and lists the declared origins; an
  identity that cannot be read is refused too (exit 3), never allowed.
- A protected target is never a default: it fails as `BRICKSMITH_TARGET` in a loaded dotenv or as a project default
  (exit 3), and cannot be the `[sandbox]` target. Select it on purpose with `--target` or the process environment.
- This guards the library and its CLI. It does not replace workspace permissions, which still decide what a principal
  can do.

### Deploy guard

A protected target also declares the git branch its deploys come from, and optionally where the deployed revision is
recorded:

```toml
[targets.prod]
protected = true
origins = ["svc-pipeline"]
branch = "main"                        # required to deploy; refused on an unprotected target
marker = "/Shared/.bricksmith/prod"    # optional; default /Shared/.bricksmith/deployed/<project-dir>-<target>.json
```

With `--apply`, `bundle apply` and the Genie preflight deploy refuse (exit 4, `deploy_guard_refused`) unless all four
hold, checked in this order, each with its own reason:

1. **Clean tree**: `git status` is empty, untracked files included (ignored files do not count). Keep a saved plan
   outside the tree or in `.gitignore`.
2. **Level head**: `HEAD` equals `origin/<branch>` after a fetch.
3. **Fresh plan**: the saved plan records the revision it was made at (`bundle plan --save` on a protected target does
   this) and it equals `HEAD`. A plan saved without a revision is refused. The Genie preflight plans and deploys in
   one step, so this holds by construction.
4. **No backward move**: when the remote marker names a revision, `HEAD` must be that revision or a descendant. A
   marker revision unknown to the checkout is refused, since a forward move cannot be proved.

After `databricks bundle deploy` succeeds the marker is rewritten with the new revision; if that write fails the
error says the deploy happened and the marker is stale. Previews never read git or the marker. Read the marker with
`bricksmith bundle status --target prod` (`--json` for the payload): it prints the revision, branch and time of the
last guarded deploy, or `no deploy recorded`.

A protected target that deploys Genie agents may also declare `genie_min_pass_rate` (a number from 0 to 1) and
`genie_recreate` (a list of agent keys); both are refused on an unprotected target. They drive the benchmark gate,
the ledger and rollback described in [Promote to a protected target](genie-spaces.md#promote-to-a-protected-target).

## Limit compute per target and origin

A target can declare which compute it allows, for everyone and per caller:

```toml
[targets.prod]
compute = ["serverless"]                                  # allowed for every caller
[targets.prod.origin_compute]
"svc-pipeline" = ["serverless", "job-cluster:*"]          # replaces the list above for this origin
```

Compute names are `serverless`, `cluster:<id>` (the context's compute) and `job-cluster:<key>` (a job's declared
[classic cluster](#classic-job-clusters)); an entry matches exactly or with `*`. Lists must not be empty. A target with
neither key has no policy, and an `origin_compute` list for one origin leaves other origins on `compute`.

- A real run (`bricksmith run apply`, `run_plan`) checks its context's compute; `bundle apply --apply` and the Genie
  preflight deploy check the compute of every job they deploy. Plans, previews and dry runs never refuse, so a
  violation shows before it blocks. A refusal exits 4 (`compute_not_allowed`) and names the compute, the origin when
  one applied and the allowed list.
- The origin is read from the workspace like [a protected target's](#protect-a-target), and only when the target
  declares `origin_compute`; an identity that cannot be read is refused (exit 3), never allowed.
- The check lives in the library, so it holds for every caller (a person, an agent, any harness); a hook is only a
  faster message. Workspace cluster policies stay a workspace concern.
