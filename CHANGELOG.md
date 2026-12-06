# Changelog

Every release records its functional and security changes here, newest first. Entries use the
release version as a level-two heading (`## 0.1.0`); security fixes link their advisory.

## Unreleased

Nothing has been released yet. See the [roadmap](docs/vision/roadmap.md) for the delivery waves.

- SQL objects take part in the task graph. Discovery reads the literal SQL of `View`, `MaterializedView`, `SqlFunction` and
  the literal `source` of a `MetricView` without running it: a table the SQL reads that another task produces and the task does
  not declare is `sql_undeclared_read` (an error; the graph still orders the tasks), and a literal spelling of a name that the
  catalog and schema mappings change is `sql_hardcoded_physical` (a warning). `{{ref:<name>}}` in SQL text names a task output
  or single-output task, adds the data edge and is replaced at run time with the physical name of the current target
  (`sql_unknown_ref` for an unknown name). See [Views, functions and metric views](docs/how-to/writes.md#views-functions-and-metric-views).
- Data-modeling standards in `docs/standards/data-modeling/`: choosing a grain and keys, which table base fits which
  update pattern, stating and checking join cardinality, and collapsing a source to the target grain with the latest
  row and a tie-breaker instead of `max`. A synthetic test shows `max` keeping a stale row where latest-by-timestamp
  keeps the current one.
- `bricksmith ops diagnose --run-id N` diagnoses a failed Databricks job run (or one task run) from its id with the
  explicit profile: it reads each failed task's output, strips terminal colour codes, rewrites workspace paths to
  repo-relative ones, redacts secrets and prints the end of each traceback (`--json` for machines). The portal's Jobs
  screen shows the same summary through a Diagnose button on each failed run (read-only, bundle runs only). The
  report-based `--report-in ... --task` form is unchanged. See [Operations](docs/how-to/operations.md).
- Dashboards as code for any project. `bricksmith.dashboards` declares an AI/BI dashboard in Python (datasets whose SQL uses
  `{{logical}}` table placeholders, filter, counter, table, chart and text widgets, pages on a grid) and `render` resolves the
  placeholders per deploy target, derives stable widget ids and fails with a `ValidationError` when a widget reads a column
  its dataset does not select, a dataset or placeholder is unknown, ids repeat or the layout overlaps.
  `dashboards.bundle.dashboard_resources` returns the bundle resource. The stability dashboard is re-expressed on it with
  unchanged output (golden files). A Free Edition deploy created the dashboard, a second deploy changed nothing and the
  destroy removed it. See [Dashboards as code](docs/how-to/dashboards-as-code.md).

- Physical names per deploy target: `bricksmith.toml` gains `[targets.<name>]` tables with per-target
  `mappings.catalogs`/`mappings.schemas` overlays and `catalog_prefix`/`schema_prefix` (with `{user}` and `{branch}`
  from `BRICKSMITH_USER`/`BRICKSMITH_BRANCH`). The target in force (`--target`) selects them in the graph, plans and
  bundle resources; task ids never change. A target may opt in to `read_fallback = ["shared", "prod"]`: `run plan` binds
  each read whose producer does not run to the first level whose table exists (Unity Catalog `tables.exists`, behind
  the `TableInspector` protocol), shows the level on the read binding and records it in the plan, so a reviewed plan
  applies without probing again. Writes never fall back. See [Bundles and jobs](docs/how-to/bundles-and-jobs.md) and
  [Running](docs/how-to/running.md).
- A Genie space is declared in Python (`GenieSpaceSpec` in the files listed by `[bundle] genie_spaces`) and rendered as a
  `genie_spaces` bundle resource: table sources by task id resolve to the physical names of the project mappings, and the
  serialized body is canonical (sorted arrays, content-derived ids), so rendering twice is byte-identical. Declarations
  that break the documented API limits fail `bricksmith bundle validate`. A Free Edition deploy created the space, a second
  deploy changed nothing and the destroy removed it. See [Genie spaces as code](docs/how-to/genie-spaces.md).
- Period backfill controls. A `SliceTable` can declare `period_start`, and a plan for a period that ends before it is
  refused (`period_before_start`). `--skip-present` (with `--force` to override) on `run plan`, `run apply` and the
  deployed entrypoint plans a period whose slice already has rows as `skip`, reading the table and writing nothing.
  `--batch N` groups a `--period first..last` range into `ceil(periods / N)` plans, each period running oldest first.
  `bricksmith run gaps --period FIRST..LAST` lists the periods with no rows. See [Planning, running and replaying tasks](docs/how-to/running.md#backfill-controls).
- Model scoring runs on the Spark executors: given a Spark DataFrame, `predict_task` scores batch-wise with `mapInPandas` (the
  pinned version is loaded once on the driver, the output is lazy) and `evaluate_task` computes accuracy, AUC, KS, log loss,
  positive rate and an optional score-band table with Spark aggregations, equal to the row-based result within 1e-9. Neither
  collects the population to the driver; lists of rows keep the driver path. See [Models](docs/how-to/models.md).
- `bricksmith schema guard --base <ref>` fails (exit 4) when a table task removes a column or makes a narrowing or
  incompatible type change since a git ref without declaring it (`renames`, `destructive`, `narrowing`, `incompatible`).
  It builds both declared snapshots statically, with no workspace access. See [Schema evolution](docs/how-to/schema-evolution.md).

- A static copier template for new projects lives in `template/`: five neutral questions (project name, logical catalog and
  schema, shared or dedicated scopes, optional Claude Code guidance), a pinned `bricksmith` dependency, synthetic tasks and a
  registry seed. It runs nothing on render or update (no hooks, tasks or CI) and never renders `.env`. A real copier run rendered
  all four answer combinations twice and updated an edited project; installing the pinned release wheel and deploying a rendered
  project are not yet proven. See [Project template](docs/how-to/template.md).
- Security: the OpenAI-compatible client no longer follows HTTP redirects. urllib re-issued a 301/302/303 answer to the
  `Location` host with the `Authorization: Bearer` header, so a redirecting endpoint received the key. Every HTTP call
  under `bricksmith.ai` (the client and `bricksmith ai proxy`) now sends through one non-following opener; a 3xx answer
  fails with `AIProviderError` naming the status.
- The portal no longer waits for its slowest panel: summaries are computed concurrently, cached per user (fresh for 30 s,
  then served while a new one is computed) and warmed when `bricksmith portal serve` starts. `/api/panels` waits at most
  0.25 s and `/api/summary` 1.5 s for a summary they do not hold; a panel still computing shows `unknown` with *the
  summary is still loading* (`"pending": true`) and the shell re-reads the list until it lands. On Free Edition the cold
  home screen went from 16.9 s to 1.4 s and warm reads answer in milliseconds. `ReadCache` keeps serving a stale entry
  to every read while its one refresh runs, and gains `peek`. See [Project portal](docs/how-to/portal.md).
- The desktop tray honors the portal's notifications setting: `/api/summary` now carries `notifications`, and with
  `[portal] notifications = false` the tray raises no desktop notification (an older portal without the field still
  notifies). The one-hour mute from the menu is unchanged.
- The portal is proven live on Free Edition: the opt-in remote test `tests/remote/test_portal.py` serves `bricksmith portal
  serve` over a temporary project and a disposable schema and job, opens every panel in Chromium and records states, timings
  and screenshots; what the workspace cannot run (Power BI, Genie conversations, populated monitoring tables) stays marked
  unproven. See the [portal evidence](docs/project/evidence/portal-free.md).
- The portal gains a **Support** section: Help (a searchable guide of every screen with its source and CLI command, plus
  the keyboard shortcuts), Settings (the profile, warehouse, enabled panels, refresh, notifications and default AI provider
  and model of `bricksmith.toml`, previewed as a diff and saved atomically after the same validation the portal and the AI
  client apply, keeping comments and other tables; role approver) and a States gallery of the shared states. `[portal]`
  gains `notifications`. The shell adds a skip link, focus on the content and a screen-reader announcement on every route
  change, a focus-trapping palette that returns focus, and the `/` and `?` shortcuts; an in-repo accessibility check
  (names, labels, landmarks, headings, ids, WCAG AA contrast) runs over every built-in screen in both themes. See
  [Project portal](docs/how-to/portal.md).
- `bricksmith.quality.dimensions` and the portal's Quality panel (Engineering): a project declares in
  `[portal.quality]` a closed list of quality dimensions, the evidence that serves each (check, freshness, readiness,
  lineage, retention or document) and optional per-dataset deadlines; the library evaluates each evidence as proven,
  failing, stale or missing from a JSON outcomes ledger, and the screen shows the dimension grid, evidence with its
  source, the gaps and a "turn gap into spec" action. See the [portal guide](docs/how-to/portal.md).
- The desktop tray app is now built and released from CI: the `desktop-release` workflow builds the AppImage and `.deb` on
  Linux and a per-user NSIS installer and a portable zip on Windows when a `desktop-v<version>` tag is pushed, checks the tag
  against `tauri.conf.json`, and attaches the files with `SHA256SUMS` to the release. Builds are unsigned; a signed update
  manifest is optional behind the `DESKTOP_UPDATER` repository variable and a signing key secret. `just desktop-build` builds
  locally. See [Desktop tray app](docs/how-to/desktop.md).
- `bricksmith.ai` (extra `ai`): one chat provider interface over the Databricks AI Gateway or a serving endpoint (token
  from an explicit profile, refreshed per request), a Claude subscription through the logged-in Claude Code CLI run
  headless with no API key, and any OpenAI-compatible endpoint; providers come from `[ai]` in `bricksmith.toml` and
  `bricksmith ai providers|ask|check` stream answers with usage. `bricksmith ai proxy` serves a loopback-only
  OpenAI-compatible endpoint that injects a fresh workspace token per request, and `bricksmith ai configure opencode`
  points OpenCode at it. See [LLM providers](docs/how-to/ai.md) and decision 0030.
- `bricksmith portal` serves the project portal (`portal` extra): one no-build shell over panels, plain-Python objects
  registered as built-ins or through the `bricksmith.portal.panels` entry points, each with a summary state, an inbox
  and named reads; a panel that fails becomes `unknown` with its reason. Locally it listens on loopback behind a
  one-use link and a strict cookie (or a bearer token); `serve --json` prints one handshake line for a desktop parent;
  `--on-behalf-of` runs it as a Databricks App. `portal panels` prints every summary without a server, and the
  `[portal]` table of `bricksmith.toml` sets the profile, warehouse, panels and refresh.
- The portal gains the **Stability** and **Model monitoring** panels: the monitoring app's own pages (overview, series,
  alerts, runs, marks, parameters and replay) over its routes, now mountable as `register_routes` and served by the
  portal at `/api/monitoring` with the same roles, append-only writes and `--read-only` refusal. Each summary counts
  critical and attention entities and its inbox lists critical alerts and limit proposals awaiting approval;
  `[portal.monitoring]` in `bricksmith.toml` names the scope, prefixes, settings table and job. A panel may now mount an
  ASGI application (`Panel.mount`) and keep a `[portal.<name>]` table.
- The portal gains a **Genie** panel (AI section): the workspace's Genie spaces with their description and sources, recent
  conversations and messages with user feedback and failures, and a triage that puts a wrong or unanswered message in one
  of nine classes (source-field, grain-measure, filter-value, join, business-logic, ground-truth,
  conflicting-instructions, missing-data, out-of-scope) with a `fix`, `backlog` or `discard` decision. Triage rows are
  appended to a local log and never rewritten; `fix` captures a spec through the work source, and "suggest class" asks a
  `bricksmith.ai` provider only when clicked. `[portal.genie]` sets the log path, provider and conversation limit.
- The portal gains a **Costs** panel (Engineering section): DBU spend and list-price money of the project's jobs from
  `system.billing.usage` joined to `system.billing.list_prices`, `system.lakeflow.jobs` and `job_run_timeline` through
  a SQL warehouse (named parameters only, scoped to the bundle's job ids), with spend per day and per job, the failed
  runs and what they wasted, a monthly budget with forecast and burn-down, and the warehouse cost of the portal's own
  reads. `[ops.budgets]` gains the optional `max_monthly_dbus` and `max_monthly_cost`; the summary is `attention` while
  the month is over budget or forecast to be. `SystemTablesUsageProvider` is a `UsageProvider` over the same reads. See
  [Costs in the portal](docs/how-to/costs.md).
- The portal gains a **Portfolio** panel (Work section) with two read-only views: every open epic as a row with a progress
  bar per wave, its stage mix, the members at risk and its dates, and a **Gantt** over the schedule's own start, target
  and end dates with dependency edges, the critical path, a today line, week and month zoom and the specs without dates
  listed apart. Dates are read, never invented.
- The portal gains a **Models** panel (Data section): the Unity Catalog registered models of the scopes in
  `[portal.models]` with their aliases, version counts, latest version and model-monitoring state, and a model view with
  each version's state, aliases and the review events and alias history `bricksmith model` records as tags. It is
  read-only over the registry; **Open review** captures a spec through the quenching launcher and changes nothing else.
- The portal gains an **assistant drawer** on every screen: a streamed chat (Server-Sent Events) over the `[ai]`
  providers with the provider and model always visible and chosen in its settings, the screen's context attached only
  when you send (and switchable off), read-only tools over the portal's own reads, per-answer and per-conversation
  token usage with a budget and timeout (`[portal.assistant]`), and conversations kept in the user's state directory,
  never in the repository, and clearable. Nothing reaches a provider until you press Send.
- The portal's built-in **Tasks** panel steers the spec store: a board of open specs by stage in rank order (filters by
  epic, tag and text; drag or arrow moves behind a confirm, rank only, a stale board refused with 409), a spec view with
  its sections as safe markdown, tasks, discoveries, decisions, branch and pull request, the epics with their waves and
  `after` edges drawn, and a decide view for approvals and decisions. Capture, note, rank and approve go through the
  store's CLI verbs and are hidden under `--read-only`. Panels can now declare writes (`Panel.writes()`, served at
  `POST /api/panels/<id>/<name>`).
- The portal gains the **Jobs** and **Runs** panels. Jobs lists the bundle's Databricks jobs (from `databricks.yml`,
  one explicit profile) with their recent runs, schedules and the next run computed from the Quartz expression, and the
  failures of the last 24 hours; Run now and Repair are operator writes behind a confirmation that shows the exact
  `databricks jobs` command, hidden under `--read-only`. Runs reads the local run history with no workspace: progress,
  stuck tasks, a plan-versus-actual timeline with the critical path, and a task table filtered by state and text.
  `bricksmith.ops.runlog` adds `RunLogSink` (an event sink appending to `.bricksmith/runlog/events.jsonl`, with an
  optional Delta mirror) and `read_runs`; `bricksmith.ops.trace` defines the neutral execution trace any executor can
  write to `.bricksmith/traces/`. See [Jobs and runs in the portal](docs/how-to/jobs-and-runs.md).
- `bricksmith.portal.work` reads and acts on a project's quenching spec store through its `management/v1` contract:
  a `WorkSource` protocol (specs, epics with waves and `after` edges, schedule, what waits for a person, activity,
  capture, approve, rank and note), a `QuenchingCliSource` that runs the project's own launcher with `--json` under a
  timeout and output cap and keeps the CLI's refusal codes (a stale write is a conflict), and a read-only
  `GitStoreSource` fallback over the store branch whose stages are marked as derived. A rank write changes only the
  priority level, never the stage.
- The monitoring app's Series tab no longer opens empty when the first column has no point for the first metric: a
  filter you have not picked defaults to a metric, segment and version that have points.
- Parallel stability and model monitoring tasks that share a scope no longer replace dashboard views each other reads: a
  run leaves a view that already carries the current definition (view property `bricksmith.definition`) untouched, and
  retries a view or serving statement that meets a view mid-replacement.
- Windows checkouts: `.gitattributes` keeps the monitoring app's static assets byte for byte as committed (a wheel
  built with `core.autocrlf` no longer ships vendored libraries that fail their manifest), and a project's `lib`-like
  folder without `__init__.py` is no longer hidden at run time by an installed directory of the same name (pywin32's
  `win32/lib`). An existing checkout picks up the attributes once those files are checked out again.
- `bricksmith-run` returns normally when the run succeeds: raising `SystemExit(0)` made a Databricks job task report
  every successful run as failed. A non-zero code still ends the process with that code. The model monitor's serving
  alerts table no longer carries `run_id` twice (its own and the serving stamp's), which made its creation fail.
- The browser harness has a live mode (skipped unless `BRICKSMITH_LIVE_PROFILE`, `BRICKSMITH_LIVE_WAREHOUSE` and
  `BRICKSMITH_LIVE_SCOPE` are set) that starts the real app with the explicit Free Edition profile and drives it in
  Chromium, writing screenshots and timings to `$BRICKSMITH_SHOTS`.
- The monitoring app's Settings tab is a guided editor: a form per settings kind (limit thresholds as number inputs, a
  rule's metric and column, persistence counts, owner and criticality, notify on or off) that starts from the value in
  effect, with the raw JSON one toggle away and the parser's refusal shown next to the field. A preview reads as the
  value in effect against the proposed one, a diff, the direction (a relax says it needs an approver), the colors changed
  and the alerts opened and closed, and draws the series chart with the proposed limits and a ring around the points
  whose light would change. Proposals waiting for approval are cards with approve and reject, the history a timeline.
  No route, settings rule or approval rule changes.
- The monitoring app's Alerts tab is a triage tool: sort by any column, filter by severity, state, column, metric,
  segment and pending, search the messages and group by column, metric or segment; select by click, shift-click range
  or "select all matching"; decide from a sticky action bar bounded by the policy window, in confirmed batches of at
  most 200; keyboard shortcuts (`j`/`k`, `x`, `i`/`s`/`c`/`a`, `/`, `?`); and a side panel with the alert's decision
  timeline and its series. A decision shows as pending at once, rolls back on an error, shows the newer row on a `409`,
  and refreshes only the alerts, actions and status. No route or decision kind changes.
- The monitoring app's Series tab draws rich ECharts views from the series it already reads: axes by period, points
  coloured by light, the green and red limits as dashed lines, the trend band, labelled mark pins, tooltips, zoom with a
  range slider and a legend that toggles each element. Searchable multi-selects compare several segments, metrics or
  model versions; a heatmap shows the light of each column or segment in each period and a click opens that series; a
  period comparison shows two periods across segments with the difference; and a click on a point opens the Alerts tab
  narrowed to that series and period. Every chart exports a PNG and a CSV and has a table view. No server read changed.
- The monitoring app's page is rebuilt as Preact components with an Apache ECharts chart, vendored as pinned files (no
  JavaScript build step, nothing loaded from another origin): status cards over a sortable overview, a tabbed detail
  whose state lives in the URL hash, parallel loading with skeletons, a periodic refresh, light and dark themes, readable
  labels and local dates. Every write the page offered still posts the same body. `scripts/vendor_app_assets.py` refreshes
  and checks the vendored libraries against `static/vendor/manifest.json`, and `playwright` joins the dev dependencies for
  the offline browser tests.
- The monitoring app answers with fewer warehouse round trips, with the same payloads. `monitoring_app(serving=True)`
  and `app_command(serving=True)` pass `--serving` without a Lakebase instance, so `status` and `alerts` read the small
  serving tables; the alerts overlay reads each entity's latest finished run with one grouped statement
  (`latest_finished` on both monitors' operations) instead of up to 1,000 runs; each monitor's data-version probe is
  one statement instead of two or three; and the read cache coalesces concurrent probes and misses of the same key
  (single flight), so the page's parallel reads of one entity pay one probe and one computation each.
- A `Table` declares `foreign_keys`: a constraint name mapped to `{"columns", "references", "ref_columns"}`, where
  `references` names another task's output. The referenced output becomes a read, so its table is produced first; the
  plan resolves it to the environment's physical table and `ref_columns` default to its `primary_key`. A referenced
  table without that primary key is an `invalid_foreign_key` graph error. A new table is created with its foreign keys,
  and schema evolution adds a missing declared foreign key or replaces a changed one (read from `information_schema`);
  undeclared live foreign keys are left alone.
- `PythonWheel` and `SparkJar` tasks take a `libraries` attribute that adds your own wheel, pip requirement or jar to the
  job's serverless environment (`dependencies` and `java_dependencies`), so a task no longer fails at run time for a
  missing library. `SparkSubmit` cannot run on serverless compute, so the bundle build now refuses it with
  `unsupported_serverless_task`, and a `SparkJar` task needs `environment_version` 4 or later (`unsupported_option`).
- Governance applies the `masks` and `row_filter` a `Table` declares instead of reporting them as unavailable. A value is a
  function or `function(col, col)`; the planner renders `ALTER COLUMN ... SET MASK` (with `USING COLUMNS`) and
  `SET ROW FILTER ... ON (...)`, compares them with the function read from `information_schema.column_masks` and
  `row_filters`, and replaces a different one. Undeclared masks and filters stay external and are never dropped; views,
  schemas and catalogs keep the control `unavailable`.
- A failed or blocked task now fails its Databricks job task: `bricksmith-run` ends the process with the run's exit code
  (`SystemExit`), because a `python_wheel_task` ignores a returned value and the run used to end SUCCESS. A monitor
  check that errors under the default `gate.on_error: warn` still does not fail the task; use `on_error: fail`. Redeploy
  the bundle to pick up the new entry point.
- Static discovery follows `super().build(ctx)` and `super().run(ctx)` to the next project class in the linearization,
  so literal reads inherited from a parent task class are inferred and need not be redeclared with `reads`.
- A `SliceTable` with `period` now refuses, at declaration, a `period_column` that is not declared as `date` in `schema`
  (a `string` or `timestamp` column made the `REPLACE WHERE` slice fail late or replace the wrong rows).
- Class-based monitor tasks can turn on the serving tables and the Lakebase sync: `StabilityMonitor` accepts
  `stability_serving` and `stability_serving_sync`, and `ModelMonitor` accepts `monitoring_serving` and
  `monitoring_serving_sync`. The model monitor also gains a `views` option (`monitoring_views` on a class) that creates
  its dashboard views after the run, like `stability_views`, so the monitoring app's overview no longer fails with
  `TABLE_OR_VIEW_NOT_FOUND` on a missing view until someone runs the printed DDL by hand.
- Log and error redaction masks a URL password that starts with digits and holds an unencoded `#`, `?` or `/`
  (`postgres://app:2024#Winter@db/app`): `scheme://user:digits…@host` is a credential whenever an `@` follows in the
  token. A port URL with an address in its path (`http://host:8080/u/bob@x.com`) is now masked too, a deliberate
  fail-closed trade-off; `/@handle` paths and `host:port` with no `@` stay unchanged.
- `bricksmith.tasks` no longer exports `make_declaration` or the mutable `BUILTIN_BASES` registry; they remain importable from `bricksmith.tasks.declaration` and `bricksmith.tasks.base` for internal use. The public surface is the task bases, `TaskDeclaration`, `TaskReads`, `READ_METHODS` and `variant_key`.
- Two monitored tasks of one job no longer fail when they race to create a shared monitoring table: a write that finds
  the table already created (`TABLE_OR_VIEW_ALREADY_EXISTS`, `DELTA_TABLE_ALREADY_EXISTS`) is retried and lands as a
  merge, in both the stability and the model monitoring hooks.
- A `MetricView` can take its source from another task's output: `source_output = "orders"` (and a join entry
  `{"name", "output", "on"}`) adds the dependency without repeating it in `reads` and resolves to the physical name of
  the run's environment, so catalog and schema mappings apply. A literal `source` is unchanged.
- The monitoring workspace app has its own how-to page, [Monitoring workspace app](docs/how-to/monitoring-app.md): local
  and Databricks App runs, the `uv` install route, identity and roles, deciding and writing back, parameters as data,
  caching, serving tables and the optional Lakebase accelerator. Two decisions record the choices: storage tiers and
  caching ([0026](docs/decisions/0026-monitoring-storage-tiers-and-caching.md)) and app authorization with the Lakebase
  route as an extension of 0002 ([0027](docs/decisions/0027-monitoring-app-authorization-and-lakebase-route.md)). The
  app section moved out of the data stability page.
- The monitoring app can read its serving tables from Lakebase (the `postgres` extra): `bricksmith app --serving
  --lakebase-instance` (Provisioned) or `--lakebase-endpoint` (Autoscaling) answers status, alerts, incidents and the
  series index from snapshot-synced copies, as the caller, with a credential minted per pooled connection; any Lakebase
  failure is answered by the warehouse and counted at `/api/lakebase`. Delta stays the system of record: every write
  goes through the warehouse and starts the snapshot sync (`--lakebase-sync`, at most once per 30 s), and a run with
  `serving_sync` starts it once the serving tables are written. `bricksmith.app.bundle.lakebase_resources` declares a
  Provisioned instance, its database catalog and the synced tables; `monitoring_app(lakebase_instance=...)` binds the
  app to the database.
- The monitoring app can cache its reads (`bricksmith app` turns it on; `--no-cache`, `--cache-size`,
  `--cache-probe-seconds`, `--cache-stale-seconds`): an in-memory LRU keyed by user, monitor, read and query, versioned
  by a cheap probe of the latest finished run and the latest decision (`version()` on both operations), served
  stale-while-revalidate, with `ETag` / `304`, `x-cache` and hit-rate counters at `/api/cache`. A decision or a mark
  drops exactly the reads it can change; one user never receives another's cached rows.
- Monitoring parameters can be kept as data: `settings: {table: catalog.schema.name}` on either monitor reads limit
  rules, model limits, persistence, ownership and notification changes from one append-only table, validated with the
  run's parsers when written. A change that provably tightens applies at once; any other waits for an approver who is
  not its author. `bricksmith app --settings-table` previews a change over the stored results, proposes, approves and
  rejects from a settings panel. See [decision 0025](docs/decisions/0025-monitoring-parameters-as-data.md).
- Both monitors can write a versioned serving layer at the end of each run (`serving: true`): four small tables per
  monitor — latest status, open alerts with their latest action, a series index and incidents — replaced from the
  existing views, so counts match them, each row carrying `serving_version`, `run_id` and `served_at`. The operations
  read them with `serving=True` (`bricksmith app --serving`) and gain `incidents` and `series_index`.
- The deployed monitoring app is proven on Free Edition. Runs inside a Databricks runtime with no profile or host now use
  the ambient Spark session and authentication; the text run summary prints a failed task's error; the app starts the
  reprocess run with its own identity (the platform has no `jobs` user scope) and logs the traceback of an unexpected
  error. The how-to documents the `uv` install route (`pyproject.toml` + `uv.lock`, Python 3.12) and the allowed hosts.
- The monitoring workspace app: `bricksmith app` (the `app` extra: FastAPI, uvicorn, the SDK) serves one page over the
  stability and model monitoring operations (overview, series with trend band and marks, alert queue, run history,
  actions, marks and reprocess) behind the host, JSON-only and origin guards as middleware. It replaces the stdlib
  `bricksmith console`.
- The monitoring app writes decisions back: *ignore* is a time-boxed `risk_accepted` (default 7 days, at most 90, set
  per project with `--ignore-days` and `--ignore-max-days`), *snooze* a short one (up to 3 days) labelled in its
  reason, *close* keeps the typed resolutions; several alerts take one decision at once; a repeated write is one row
  and a write over a decision the user did not see is refused `409` with the newer row; the alert queue shows
  decisions no run has folded yet as pending; model monitoring gains a replay preview and a rerun of the project job.
- Model monitoring has workspace operations: `ModelOperations` reads status, series, alerts, actions and runs over a SQL
  warehouse, appends alert actions as the rows `model-monitoring act` builds, and replays alerts from stored rows, behind
  one `Operations` protocol the stability operations also satisfy.
- The monitoring app is declared from Python bundle resources: `bricksmith.app.bundle` (`monitoring_app`,
  `load_resources`) emits a Databricks App running `bricksmith app --on-behalf-of`, bound to a SQL warehouse (`CAN_USE`)
  and optionally the reprocess job (`CAN_MANAGE_RUN`), with the `sql` user API scope. The `bundle` extra now needs
  `databricks-bundles` 1.28 or later.
- The portal gains the **Agent sessions** panel (work): Claude Code sessions (transcripts and live state under
  `~/.claude`) and OpenCode sessions (its local SQLite database, read-only) of the project's checkout and git
  worktrees, matched by working directory, with title, branch and spec, state, last activity, subagents, tokens and
  cost when known, a link to OpenCode web and a copyable resume command. Unreadable sources are skipped and counted;
  `[portal.sessions]` sets `claude_home`, `opencode_db`, `opencode_url` and `active_seconds`.
- Tasks are classes: subclass a bricksmith base (`Task`, the `Table` strategies, `View`, `MaterializedView`,
  `MetricView`, `SqlFunction`, `FeatureTable`, `ModelDataset`, `Train`, `Evaluate`, `Predict`, the monitor mixins
  and the Databricks workflow task types) and declare it with literal class attributes. The `@task` decorator and
  the `metadata` mapping are removed, and `[[jobs.*.steps]]` in `bricksmith.toml` is replaced by workflow tasks
  ([decision 0024](docs/decisions/0024-class-based-tasks.md)).
- Tables declare their layout (`partition_by` or `cluster_by`), description, keys, checks, properties and
  governance, and `SliceTable` processes periods (`period`, `lag`, `--period`, `--today`).
- A stability or model monitor whose declared settings table does not exist yet runs with its declared config
  instead of failing the check: a missing table reads as no rows, the same rule the app's reader uses, while any other
  read failure (permission, malformed table) still refuses naming the table.
- The portal gains a **BI** panel (Data section): the AI/BI (Lakeview) dashboards the project declares in `[portal.bi]`
  with owner, last update and the freshness of their source tables (`fresh`, `stale`, `unknown`), and an optional
  `SemanticModelRefresh` provider protocol with a Power BI REST implementation (`[portal.bi.semantic]`; the service
  principal's secret from an environment variable or a secret scope) showing refresh history and a **Refresh now**
  write for the operator role, where an already-running refresh (409) is a warning. A stale source or a failed refresh
  puts the panel in `attention` and in the inbox. See [BI screen](docs/how-to/portal-bi.md).
- `desktop/` adds an optional Tauri 2 tray app for Linux and Windows, derived from quenching-desktop (MIT, notice kept
  in `desktop/NOTICE`). It runs one project's `bricksmith portal serve --json` as a supervised child (launcher from
  `BRICKSMITH_CLI` or `PATH`, a per-run `BRICKSMITH_PORTAL_TOKEN`, restart with backoff, the child dies with the app),
  shows the portal in its window, and reads `/api/summary` every 60 s to show all clear, attention, critical (with the
  waiting count), running or offline in the tray, each with its own shape. A compact summary window, a menu (open
  portal, go to screen, refresh, mute notifications for an hour, start at login, about, quit) and one deduplicated
  desktop notification per new critical item complete it. `desktop/contract.json` pins the child contract for both the
  cargo tests and a Python test over the real command. See [desktop/README.md](desktop/README.md).
- The portal opens on a **Home** screen: a card per enabled panel (state word, waiting count, source), the latest failed
  and stuck runs, and **My queue**, one list of every panel's inbox sorted by severity then age, with filters by panel
  and role. An inbox item may now declare a `role` and a primary `action`; the Tasks panel offers Approve and the Jobs
  panel Repair straight from the queue, under the same roles and `--read-only` refusal as their own screens.
- The portal is documented end to end: a **Desktop app** how-to, an **Adopt the portal in an existing project** guide
  (configure `bricksmith.toml`, choose an AI provider, register project panels through the `bricksmith.portal.panels`
  entry point group, feed the execution trace, map the quenching setup and migrate step by step) and decision 0031 for
  the desktop shell. The README capability table and the roadmap now list the portal.
