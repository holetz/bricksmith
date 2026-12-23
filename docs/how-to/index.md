# `how-to/` — task recipes

User guides that answer "how do I do X" with bricksmith, one capability per page (`type: how-to`).

## Pages

* [Adopt the portal in an existing project](portal-adoption.md) — How a Databricks project that already runs quenching adds the portal step by step: configure bricksmith.toml, choose an AI provider, register its own panels, feed the execution trace, map its quenching configuration and migrate gradually.
* [Select what a diff affects](affected.md) — How to map the files a branch changed to the tasks downstream of them, the Genie spaces, dashboards and docs that read those tasks, and the test files that cover them, and what makes the selection fall back to everything.
* [Agents](agents.md) — How to use the three read-only omnigent agent bundles, their minimal grants and their dry run.
* [Agent skills](agent-skills.md) — How to write router skills over the public CLI and check them with bricksmith agents lint: the skill and flow shapes, the rules AP001–AP012, the size budgets and the six skills the library ships.
* [Desktop tray app](desktop.md) — How to install the bricksmith desktop tray app for Linux and Windows without administrator rights, verify the download, build it locally, cut a release from CI, run it on a project and read the tray and its notifications.
* [LLM providers](ai.md) — How to talk to a language model through the Databricks AI Gateway, a Claude subscription or an OpenAI-compatible endpoint with bricksmith ai, and how to point OpenCode at the workspace through the local proxy.
* [Bundles and jobs](bundles-and-jobs.md) — How to define Databricks bundle resources and jobs in Python.
* [Offline catalog](catalog.md) — How to render an offline catalog of tables, models and lineage with bricksmith catalog render.
* [Context and command line](context-and-cli.md) — How the immutable execution context and the command line select one explicit Databricks environment.
* [Costs in the portal](costs.md) — How to read the portal's Costs screen: DBU spend and list-price money of the project's jobs from the billing system tables, the failed runs that wasted spend, the monthly budget with forecast, and the cost of the portal's own reads.
* [Dashboards as code](dashboards-as-code.md) — How to declare an AI/BI dashboard in Python for any project, resolve its table names per deploy target, have widget fields checked against dataset columns at render, and ship it as a bundle resource.
* [Project doctor](doctor.md) — How to check a machine and project for missing prerequisites, an editable install pointing at another tree, lock drift and unknown environment keys with bricksmith doctor, which diagnoses and never installs.
* [Sustainment routines](routines.md) — How to declare a routine and its cadence in bricksmith.toml, run it with bricksmith routine, read the run ledger and the overdue verdict, deliver findings as alerts, and write a routine of your own.
* [Versioned documents traceable to code](documents.md) — How to give a Markdown document a version, status, owner and sources, check its citations path@sha:lines against git, list the documents a diff affects and publish an issued version to a volume without ever overwriting it.
* [Self-contained HTML reports with a sensitive-column barrier](html-reports.md) — How to build tables and charts into one offline HTML file with bricksmith.reports, bind every column to the registry, and have a column classified sensitive refused unless a recorded, expiring decision releases it.
* [Isolated experiments](experiments.md) — How to try a change in an isolated experiment revision without touching baseline outputs.
* [External inputs, connectors and volume artifacts](external-io.md) — How to move small, bounded data between tasks and external inputs, SQL connectors and volume artifacts.
* [Project cost table and FinOps checks](finops.md) — How to declare a CostUsageTable that collects the workspace's billed usage at list price attributed to the project's jobs, warehouses or tags, and how to check it with the six FinOps rules, declare budgets, print the cost report and schedule the finops routine.
* [Feature selection](feature-selection.md) — How to choose model inputs with a reproducible funnel and keep a per-variable selection ledger.
* [Feature store](feature-store.md) — How to declare closing-based feature tables on tasks and build training and scoring sets by exact closing.
* [Genie agents from apps and agent tools](genie-api.md) — How to ask a Genie agent from an app or an agent tool with bricksmith.genie: Chat and Agent mode, follow-ups, streamed steps, the report's citations and the declared caller identity sent on every call.
* [Genie agent runbooks](genie-runbooks.md) — How to run a Genie agent in production: check its health with bundle genie-doctor, one numbered runbook per incident (wrong or slow answers, warehouse down or saturated, a broken or renamed source, a revoked grant, a bad deploy) and how to retire an agent with an export.
* [Genie spaces as code](genie-spaces.md) — How to declare a Genie space in Python, resolve its tables to physical names, render it as a deterministic bundle resource and read the limits it is checked against.
* [Governance](governance.md) — How to declare, plan and apply tags, grants and metadata for managed resources.
* [CI doctor](ci-doctor.md) — How to ask GitHub whether the checks of the pull-request gate are required on the protected branch with bricksmith ci doctor, and how to read its three verdicts.
* [Repository hygiene check](hygiene.md) — How to check a project repository for oversized files, notebooks with saved outputs, awkward paths, force-added ignored files and undeclared top-level folders with bricksmith hygiene check.
* [Panel check](panel-check.md) — How to run every applicable panel validator in one command with bricksmith panel check: consumption boundary, fidelity sheet, numbers contract and report-file validators in one JSON report, with a strict exit that never reads not verified as passed.
* [Report-file validators](report-files.md) — How to validate a finished JSON report file with bricksmith report-file: schema, unique references, fields that exist in a model and parity between two files, each answering passed, failed or not verified with the reason.
* [Jobs and runs in the portal](jobs-and-runs.md) — How to keep a durable run log, write a neutral execution trace from any executor, and read the portal's Jobs and Runs screens with the plan-versus-actual timeline.
* [MCP server](mcp-server.md) — How to register the bricksmith-mcp server in an agent harness and use its graph, lineage, catalog, evidence, run diagnosis, freshness, guarded query, profile, compare, export and Genie tools.
* [Model datasets](model-datasets.md) — How to build population, feature, label and training or prediction datasets as ordinary tasks.
* [Model development stages](model-development.md) — How to declare named samples, labels and an exclusion cascade, and build training and scoring ABTs and predictions from one spine.
* [Model evaluation and technical documentation](model-evaluation.md) — How to evaluate a model on every sample and closing and render its technical document from a run's persisted artifacts.
* [End-to-end model flow](model-flow.md) — How the model flow example takes synthetic monthly data through feature tables, development stages, selection, training, pinned scoring, model monitoring and the technical document on one runner.
* [Model monitoring on tasks](model-monitoring.md) — How to declare model monitoring on the task that writes predictions and read its dashboard-ready results.
* [Models: training, registry and lifecycle](models.md) — How to train, evaluate, register and promote models with ordinary tasks.
* [Monitoring workspace app](monitoring-app.md) — How to run the monitoring workspace app locally or as a Databricks App, decide on alerts, change parameters, cache reads and add the optional Lakebase accelerator.
* [Monitoring: references, drift, model quality and alerts](monitoring.md) — How to monitor references, drift, model quality and alerts from tables.
* [Operations: events, reports, readiness, alerts and budgets](operations.md) — How to record run events and use reports, readiness checks, alerts and budgets.
* [Platform knowledge](platform-knowledge.md) — How to keep a versioned, offline store of Databricks platform changes with bricksmith platform: declare the release feeds, sync new entries into JSON Lines records, render monthly digests, list, show and search the store, and what the sync refuses.
* [Project portal](portal.md) — How to serve the project portal locally or as a Databricks App, read its one-line desktop handshake, configure it from bricksmith.toml and add a panel of your own.
* [Portal screens: frame, page and shared components](portal-screens.md) — How to build a portal screen with the shared kit: the frame around it, navigation links and icons, the page layout, every component with its props, the states, the tokens and the one stylesheet per screen.
* [BI screen: dashboards and semantic models](portal-bi.md) — How to declare the AI/BI dashboards and semantic models of a project so the portal shows source-table freshness and refresh history, and trigger a model refresh.
* [Power BI publish, report artifacts and refresh tasks](powerbi-publish.md) — How to publish a Power BI report file with a service principal behind --apply, keep every published file as a versioned artifact with a manifest, sha256 and pointer file, and wait for a semantic model refresh inside a job task.
* [Comparing data and checking quality](quality.md) — How to compare data and check quality with offline plans and bounded samples.
* [Registry and naming checks](registry.md) — How to validate a column registry and naming rules offline.
* [Planning, running and replaying tasks](running.md) — How to plan, run and replay tasks from a readable execution plan.
* [Publishing a staged run](publishing.md) — How to publish the tables of a staged run to their consumed names as one group, together or not at all, with the previous versions recorded first and every swap undone when one fails.
* [Schema evolution and maintenance](schema-evolution.md) — How to declare a target table, plan its Delta migration and run maintenance.
* [Data stability](stability.md) — How to declare data-stability checks on tasks and read their dashboard-ready results.
* [Tasks and the dependency graph](tasks-and-graph.md) — How to declare tasks and how bricksmith builds their dependency graph.
* [Neutral project description](project-description.md) — How to export a bricksmith project as a versioned, engine-neutral JSON description of its tasks, outputs, edges, jobs, columns and durations, check a description another engine wrote, and what the version promises.
* [Project template](template.md) — How to start a bricksmith project from the static copier template and update it later without losing local edits.
* [Windowed feature engineering](features.md) — How to declare windowed features over a long table and compute them with the JVM kernel, native Spark, Arrow or the numpy reference.
* [Writing tables from tasks](writes.md) — How to declare how a task output is written to Spark and Delta tables.
