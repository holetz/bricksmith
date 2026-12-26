---
type: how-to
title: "Monitoring workspace app"
description: "How to run the monitoring workspace app locally or as a Databricks App, decide on alerts, change parameters, cache reads and add the optional Lakebase accelerator."
resource: "src/bricksmith/app/**"
timestamp: "2026-12-24T12:00:00-03:00"
audience: both
authority: current
---

# Monitoring workspace app

`bricksmith app` serves the monitoring workspace: one web app over [data stability](stability.md) and
[model monitoring](model-monitoring.md). It shows an overview of datasets and models with their status, a detail page
with the series chart, its trend band and marks, the alert queue with its actions, the run history and, for datasets,
the marks in force, mark and unmark and a reprocess button. A team acts on what it sees (ignore, snooze or close an
alert, mark a period, change a parameter, re-judge) and the decision is written to the tables the next run honors.

The app owns no query and no store of its own. Delta tables stay the system of record; every write is an append-only
row built by the same functions as the matching CLI verb, so the run stays the only judge
([decision 0026](../decisions/0026-monitoring-storage-tiers-and-caching.md) and
[decision 0027](../decisions/0027-monitoring-app-authorization-and-lakebase-route.md) explain the choices). It needs the
`app` extra (`pip install 'bricksmith[app]'`: FastAPI, uvicorn and the SDK); the root import stays light.

## The page

The page is a set of Preact components (with `htm`) and an Apache ECharts chart, vendored as pinned files under
`src/bricksmith/app/static/vendor/` so the wheel needs no JavaScript build step and the page loads nothing from another
origin ([decision 0028](../decisions/0028-vendored-no-build-interface-libraries.md)). The top bar switches
between the monitors, each with its own overview (`#/stability`, `#/model`):

- **Stability** opens with six key figures (datasets monitored, critical, attention, periods behind schedule, time to first
  decision and last run) and a filter card. The **Alerts** tab counts the open alerts, and the filter lists the datasets that
  are up to date. The filter has the state, and the domain, criticality and owner when the runs record them. **Catalog**
  walks from the catalog to the schema, the table and its columns, each with the worst light below it; picking one shows its
  readings, the last periods and its open alerts at the side. **List** is the same datasets as a sortable table, and both
  export as CSV.
- **Model monitoring** has one button per model version, then its figures, the metric families, a table with the value,
  light, judged periods in a row outside green and rule of each metric, and the open alerts of that version with their count.

Each overview has two tabs. **Overview** is the page above, and **Alerts** (`#/stability/~alerts`, `#/model/~alerts`) is
the queue of every dataset or model in one list. See [Triage the queue](#triage-the-queue).

**Open dataset** (or **Open the model**) leads to the detail. Its head carries the state, criticality, domain and gate as
tags and the actions; its tabs (Series, Alerts, Runs, and Marks, Settings or Replay where they apply) live in the URL
hash, so a link opens the same view and the back button works. The
blocks of a detail load in parallel behind skeletons, the page refreshes every 60 seconds (`/?refresh=<seconds>` changes
it) and pauses while the tab is hidden, a read cut by the network is asked once more, timestamps show in your browser's time zone with the ISO value as the tooltip,
and the theme follows your system with a toggle.

Colours, sizes and corners come from the project's design tokens: `static/tokens.css` is a copy of
`.design/build/tokens.css`, and `app.css` names only those values. The chart series are a palette of their own there
(`chart` and `chart-dark`), chosen to stay apart for colour-blind readers. The project portal reads the same two files, so a screen looks the same in both.
A light is always a word on a colour: **Critical**, **Attention** and **Up to date**.

### How a reading is shown

- **Numbers.** An integer is exact. Any other value has 4 significant digits, or as many more as it takes to tell it apart
  from the limits beside it; the full value is in the tooltip when the text is shorter. A missing value is a dash, never 0,
  and has no bar.
- **One scale.** A model's metric judged by a `relative` or `control` [limit](model-monitoring.md#limit-kinds) is shown on the
  scale of that limit, with the measured value beside it. When no judged value was stored, the page shows the measured value
  and says which scale the limits are on, so the two are not compared. In the charts of a detail this holds for a whole
  series: one line never mixes two scales. The limits are left out when they judge another scale than the line, and the trend
  band, which belongs to the measured value, is left out of a line of judged values.
- **Light in words.** Only a green light reads "inside green"; a point with no rule or no data says so. Periods with
  neither are skipped when the page counts judged periods in a row outside green.
- **Time.** A timestamp shows in your time zone; a calendar date, such as the day a setting takes effect, never moves.
- **Refresh.** A refresh reads the picked entity too and keeps the row on screen, even when the order changes.
- **A read that failed.** The error stands where the content would be, and a count or state that depends on it says "not
  read". When only a refresh failed, the earlier rows stay under "Could not be read again", but the state and the gate at
  the head of a detail say "not read". A message such as "No open alert" shows only after a read that worked. The rules
  are those of [Read outcomes](../standards/design/read-outcomes.md).
- **A long series.** A read returns at most 5,000 points, the newest whole periods. When older ones were left out the page
  names the first period it has, and a count that reaches it says "at least". A single period with more points than that
  keeps its worst ones, and the page says so. The API answers `{"series": [...], "cut": {"since", "partial"}}`, with `cut`
  null for a whole series.
- **A long history of marks.** A read brings at most 5,000 rows of marks, the newest ones. When older ones were left out,
  the page says since when marks were read, and their count says "at least", because an older mark may still be in force.
  The API answers `{"marks": [...], "cut": {"since", "partial"}}`, where `since` is the time the oldest one was written.
- **A long history of decisions.** A read brings at most 5,000 decisions, the newest ones, and the timeline of an alert says
  since when they were read. The state of each alert and the check for a newer decision use the latest decision of every
  alert, whatever the length of the history.
- **Your own operations.** An operations object you pass to the app needs `read_series(name, **filters)`, which returns a
  `bricksmith.monitor.operations.SeriesRead`. Without it the series route answers `501`, and the preview of a change says
  that the series could not be read instead of counting no change. `read_marks(name)` is optional and returns the same
  type: with only `marks`, the answer has no `cut`, so nothing says whether the list is whole.

### Response time and periods behind schedule

Two figures of the overview come from a read of their own, one statement each per refresh. Each card has one short line.
**What these figures count**, under the cards, opens the rest: the window, what is left out and why, and the datasets that are
behind.

**Time to first decision** (both monitors) is the median wait, in whole days, from the run that first saw an alert to the
first decision on it. It counts the alerts first decided on in the last 90 days and says how many they are. The figure covers
every dataset or model of the monitor.

**Periods behind schedule** (stability) adds up the periods that were late or missing in the last run of each dataset that
declares a [cadence](stability.md#cadence-late-periods-and-gaps). The text under the cards names the first eight datasets.
Each run looks back `max_periods` periods (36 by default), so a longer gap counts only up to there: with `max_periods: 3`, a
monthly dataset that misses nine periods counts 3. A dataset whose monitor stopped running keeps the count of its last run.
Model monitoring has no such figure, because its declaration has no cadence.

| What was read | Time to first decision | Periods behind schedule |
| --- | --- | --- |
| Enough to count | the median and the number of alerts | the count and the number of datasets |
| Nothing | a dash and "none decided in 90 days" | a dash and "no dataset has run" |
| A part | a dash and "it needs 5" below five alerts; the text under the cards counts the alerts with no known first date | "at least"; the text under the cards counts the datasets known only after their next run and the ones that declare no cadence |
| Tables from before this release | a dash until the next run keeps the first date | a dash until the next run of each dataset |
| The read failed | "not read", and why under the cards | "not read", and why under the cards |

After a refresh that fails, neither figure keeps the number it had. The API gives them at `GET /api/<monitor>/response` and
`GET /api/stability/behind`. An operations object of your own may lack `response` or `behind`: that figure then says that
it could not be read.

### The charts

The Series tab draws everything from the series the page already reads; it adds no query. Three views share one set of
filters (a column, and boxes that open a searchable list of metrics, segments and, for a model, versions). A filter you have
not picked defaults to a value that has points under the filters before it (the first column, then the first metric and
segment, then the latest version), so the tab opens on a drawn series:

- **Series:** a time axis by period, the value line with each point coloured by its light (a pin labels each mark), the
  green and red limits as dashed lines and the trend band as a shaded area. A tooltip shows the period, value, limits,
  light, mark and the decision taken; the slider and the mouse wheel zoom; the legend toggles each element. Ticking
  several segments, metrics or versions draws one line each, so you can compare them.
- **Heat map:** the light of each column (or, for one column, each segment) in each period for the chosen metric; a cell
  holds the worst light of the points it covers, and a click on it opens that series.
- **Compare periods:** two periods side by side for the chosen column and metric across segments, with the difference.

A click on a point of the series chart opens the Alerts tab narrowed to the alerts of that series and period (a chip
says so, and "Show all alerts" clears it). Beside the chart, a card sums up the latest period (its alerts and the metric by segment) and
another lists the marks in force; below, a table gives every column (or version) in that period with its values, trend
and alert. Every chart can be viewed as a table with the same data, and exported as a
PNG picture or as a CSV file of the table. Colours come from the page's theme, so both themes apply; a chart is a
summary for the eye and the table view is its accessible twin.

Refresh a vendored library with `uv run python scripts/vendor_app_assets.py --bump <package>=<version>`; the browser
tests (`uv run pytest tests/unit/app/browser`, which need `uv run playwright install --only-shell chromium`, run by `scripts/setup.sh`) drive the page offline over
in-memory fake operations of both monitors.

## Run it locally

```bash
bricksmith --profile free app --warehouse <id> --scope main.monitoring --job <job id> --author <name>
bricksmith --profile free app --warehouse <id> --scope main.monitoring --monitor stability --author <name>
```

It binds `127.0.0.1:8765` (`--host`, `--port`), serves both monitors unless `--monitor` names one, and reads the
tables with the prefixes `stability_` and `model_monitoring_` (`--stability-prefix`, `--model-prefix`). The profile is
the one explicit context of the run (see [context and command line](context-and-cli.md)). It answers only requests
whose `Host` is the local address. A change is accepted only as `POST` with `Content-Type: application/json` and a
body of at most 64 KiB, and a browser `Origin` from another site is refused, so a page elsewhere cannot mark a period.
A local run has no proxy, so `--author <name>` signs its writes; without one a write is refused until an author is
named.

## Run it as a Databricks App

Start it with `--on-behalf-of --allow-host <host the proxy forwards>`: it listens on `DATABRICKS_APP_PORT`, reads the
caller's token from `x-forwarded-access-token` on every request and builds the workspace client from it, so Unity
Catalog grants on the monitoring tables decide who can read, mark or act. A statement the warehouse refuses for missing
privileges is answered `403`, *access denied by the workspace grants*. Any other statement that fails is answered in fixed
words (*the statement failed*, *a table it reads was not found*), never with the warehouse's text, which can quote the
statement; run `bricksmith stability status` to read it. An unexpected failure is `internal error`, and the
app's log names the errors with their file, line and function, without their text. The platform supports only the `apps`, `files`, `genie` and `sql` user API scopes (`postgres`
too for the Lakebase accelerator), so the token reads and writes through the warehouse.

Declare the app, its warehouse and its job from Python bundle resources
([Declare the monitoring app](bundles-and-jobs.md#declare-the-monitoring-app)). The platform proxy forwards
`Host: localhost:<DATABRICKS_APP_PORT>` (8000), not the public host, so `--allow-host` lists `localhost:8000` and the
public host, which is the `Origin` a browser sends.

### Install it with `uv`

The Databricks Apps runtime defaults to Python 3.11 with `pip` when the app has a `requirements.txt`, and bricksmith
requires Python 3.12. Give the app's source directory a `pyproject.toml` and a `uv.lock` and **no** `requirements.txt`:
the platform then runs `uv sync` and `requires-python` picks the interpreter. The example `pyproject.toml` and the
locking rule (lock after each build of a wheel) are in
[Install the app with `uv`](bundles-and-jobs.md#install-the-app-with-uv). The deployed app was proven live on the free
environment this way (see [evidence](../project/evidence/monitoring-app-free.md)).

## Identity and roles

The identity of a request is the forwarded `x-forwarded-email` and nothing else. The author of a decision is never a
form field: an `author` sent in the body is ignored, and a deployed write without the header is refused `401`.

App roles sit on top of the grants. `--role-group <role>=<group>[,<group>]` (repeatable, only with `--on-behalf-of`)
maps workspace groups to `viewer` (reads), `operator` (every write: actions, marks, reprocess, rerun, proposing a
parameter change) and `approver` (approving or rejecting a parameter change). A caller earns the highest role of their
groups, read with their own token, and a caller below the needed role, or in no mapped group, gets `403` naming the
role. Without `--role-group` the role gate is off and the Unity Catalog grants are the only floor; they are never
bypassed either way. Every write and every refusal logs one line on the `bricksmith.app.audit` logger (user, role,
route, outcome).

The platform supports no `jobs` user scope. The token of the caller therefore cannot start a job, and the reprocess
(stability) and rerun (model) actions start the bound `--job` run with the **app's own identity**, which needs
`CAN_MANAGE_RUN` on that job, only after the caller's role check passed. The run's job parameter is `reprocess`, which
the generated job forwards to the runner as `--reprocess`.

## Deciding from the app

### Triage the queue

The Alerts tab is built to clear dozens of alerts in a sitting. The one of a detail holds the alerts of one dataset or
model. The one of the overview holds all of them, with the dataset or model of each alert as a column, a filter and a group.
Everything else is the same, and a decision on alerts of several datasets writes one signed row per alert:

- **Find**: sort by any column; filter by severity, state, column, metric, segment and pending; search the messages;
  group by column, metric or segment, with counts and collapsible groups.
- **Select**: tick alerts, shift-click a second one to select the range between them in the order on screen, or
  press "Select all N matching" to select exactly the filtered alerts. The sticky action bar at the bottom shows what
  the decision will apply to (the selection, else the focused alert), the action, the end date within the window the
  policy allows, the reason and one confirm.
- **Keyboard**: `j`/`k` move, `x` selects, `i` ignore, `s` snooze, `c` close, `a` analysis (each sets the action and
  moves to the reason, which is always required), `/` searches, `?` lists them. Shortcuts are off while you type in a
  field.
- **Side panel**: a click opens the alert in focus: its message, its series up to the alert's period with the limits, and
  the timeline of its decisions; `Esc` closes it.
- **Immediate feedback**: a decision shows as pending at once. If the server answers `409` the newer decision replaces
  it and a notice names it; on any other error the row returns to what it was and the message is shown. Only the
  alerts, the actions and the status are read again, not the whole detail. A selection of more than 200 alerts is sent
  in batches of at most 200, each confirmed before it goes.

The decision bar writes the same action rows as the `act` verbs; it adds no kind of row:

- **ignore** is a `risk_accepted` with an end date. The date is pre-filled with the project default (7 days) and may be
  moved up to the project maximum (90 days); a missing date, a date before today or one past the maximum is refused.
  Set the window per project with `--ignore-days` and `--ignore-max-days` (at most 90); a plain `risk_accepted` sent to
  the API obeys the same window.
- **snooze** is a short `risk_accepted`, ending at most 3 days from today, whose reason starts with `snooze: `.
- **close** takes the typed resolution (`fixed`, `expected`, `new_normal`, `false_positive`) on stability alerts; model
  closures take none, as `model-monitoring act`.
- **analysis** records that someone is looking, with no date.

Select several alerts in the queue to apply one decision to all of them (`POST /api/<monitor>/actions`, at most 200
targets per request): every target is validated and version-checked before the first row is appended, so one bad target writes
nothing. Every row is still signed by the forwarded identity.

Writes are idempotent and refuse stale versions. Each alert in the queue carries `seen`, the id of its latest decision,
and the page sends it back: a decision equal to the latest one is not appended again (a retried click is one row), and
a decision over one the user did not see is refused `409` with the newer row, which the page then shows. Marks work the
same way per selector (period, segment, column, metric).

Two processes of the app over the same tables can both pass that check before either writes. So after its rows, a write reads
the decisions of each dataset or model it touched again, in one statement each. When it finds a decision that the check did
not see, the page says who else decided, what, and which decision counts now: the latest one, and in the same second the one
with the higher id, as in the next run. Both signed rows stay. The API answers it in `others`, one item per alert:
`{"name", "alert_id", "decisions": [...], "counts": {...}, "yours": true|false}`. When that second read fails, the decision
is still written and the answer has `others_unread` with the reason.

A decision over an earlier one also reads the history before its row, so that a decision already stored is not told as made
at the same time. When that read fails, the decision is written all the same and the answer has `others_unread`; of the
decisions of the same second as the one that was seen, those ranked before it are then not told.

Until the next run folds a decision, the queue shows it at once: decisions written after the latest finished run are
folded with the shared action rule on today's date and flagged `pending`. For model monitoring, the detail page offers a
replay preview (`GET /api/model/replay?name=<model>&as_of=<date>`: the alerts a run would rebuild from the stored
results, runs and decisions, writing nothing) and a rerun button that starts the `--job` run (`POST /api/model/rerun`),
which re-judges the models and folds the decisions; stability keeps its reprocess button.

## Changing parameters from the app

With `--settings-table catalog.schema.monitoring_settings` the detail page shows the
[parameters kept as data](stability.md#parameters-kept-as-data) of the open dataset or model: the values in effect, the
proposals waiting for approval and the history. An `operator` changes one parameter: **Preview**
(`POST /api/settings/preview`) shows the value in effect, whether the change tightens or relaxes, the diff, and a replay
of the stored results under both values (the colors that change and the alerts it would open or close; `owner` and
`notify` color nothing), writing nothing. **Propose** (`POST /api/settings/propose`) appends the row: `applied` when it
tightens, `proposed` when it relaxes. An `approver` who is not the author approves or rejects a proposal
(`POST /api/settings/approve`, `/reject`); the author approving their own proposal is refused `403`. Like decisions, a
change over a newer one than the preview saw, or the approval of a proposal a newer change superseded, is refused `409`.
The Settings tab is a guided editor. Pick a kind and a key: the form fields (limits as number inputs, a rule's metric
and column, persistence counts, owner and criticality, notify on or off) start from the value in effect, and the
**Advanced (JSON)** toggle shows and edits the same value as raw JSON. A field that was never
filled, or was emptied, is not sent. Typing the metric or the rule id keeps what was typed, and the other fields start
from the value in effect of that id; changing the kind clears the form. A refusal from the server's parser shows next to
the field it names. **Preview** reads as the value in effect against the proposed one, a diff, the direction (a relax
says it needs an approver), the colors changed (all are counted, the first 50 listed) and the alerts opened and closed as lists, and draws the series chart
with the proposed green and red limits as dotted lines and a ring around the points whose light would change. Proposals
waiting for approval come first, each with the value in effect beside the proposed one (what changes is in bold),
**Approve** and **Reject**; the server's refusal of the author (`403`) shows on the
card. The history is a timeline.
Reads need only `SELECT` on the table; `GET /api/settings?monitor=<monitor>&name=<entity>` returns the same lists.
The table only grows, so its length does not decide what is found: the value in effect is asked as the newest applied or
approved change of each parameter, a waiting proposal as one that no approval or rejection names, and an approval asks for
its proposal by id. The history lists the newest 200 changes, whatever their instant, and past them says from which date
(`history_cut` in `GET /api/settings`; `partial` when that instant has more). A `limits` change to `null` reads
*not judged* there. The first two reads keep a bound of 10,000 rows: that many parameters in effect of one entity, or
that many proposals waiting. Past it the tab and the preview say from which date the changes were read (`cut`, with
`effective_cut` and `pending_cut` for each list; `settings_cut` in the preview): an older change may still be in effect or
waiting. For a value with nothing in effect among them, the card of a proposal, the preview and the form then say that
nothing was found among the changes that were read, not that the default applies. The preview of a removal then says that
the difference is not known, and every preview says which alerts were replayed with the default persistence because none
was found (`persistence_found`). The project portal says when it left older proposals unread. A run of a monitor reads
the whole table.

A proposal keeps the keys of the value in effect that the form has no field for, such as a limit's `kind`, `center` and
`reference`; keys typed in **Advanced (JSON)** stay after going back to the fields. When the value in effect is not known,
the form says so before anything is sent, and the preview names the keys the change would drop if that value has them. With
the value known, the preview names the ones it does drop. A `null` for a metric's limits turns its judgment off: the
preview and the card of its proposal word it as *not judged*, and the preview says that the colors change although no
field differs.

Without `--settings-table` the panel is hidden and the routes answer `404`. See
[decision 0025](../decisions/0025-monitoring-parameters-as-data.md).

## Caching the reads

The app keeps the answers of its reads in memory, so a click answered a few seconds ago costs no warehouse time. The
cache is per user: the key is the forwarded email, the monitor, the read and its query, so a user never receives another
user's rows, and a user the grants refuse is refused whatever is cached. Each entry is stamped with a cheap data version
(`version()` of the operations: the latest finished run, or serving stamp with `--serving`, and the latest decision or
mark), probed at most every `--cache-probe-seconds` (default 5) for each user and monitor. When the version moves, the
old answer is served once for up to `--cache-stale-seconds` (default 60) while it refreshes (stale-while-revalidate); an
entry also expires after five minutes. A decision or a mark drops exactly the cached reads it can change (the entity's
alerts and actions, or marks and series, the monitor's status and the overview), for every user, so the page shows the
write at once. Reads that arrive together are coalesced: parallel requests for one user, monitor and read share one
version probe (one statement) and one computation, and a failure reaches all of them. A read that was on its way when a
write or a **Read again** dropped its key answers only those who already waited: it is not kept, and a later read asks
the source again. The cache holds at most `--cache-size` reads (default 512, least recently used first), and `--no-cache`
turns it off.

A cached read carries an `ETag` (`304` for a matching `If-None-Match`) and `x-cache: hit|stale|miss`; `GET /api/cache`
reports hits, stale hits, misses, evictions and the hit rate. The cache lives in the app process and a restart empties
it; it never replaces the warehouse's own result cache underneath. A read with a new id in the header `x-read-again` drops
that user's cached reads first, once per id: the project portal sends it for **Read again**, on any of its screens, and
the app's own **Refresh** button does not.

## Serving tables

Both monitors can end each run by replacing four small tables (`serving: true` in the declaration, or
`stability_serving` / `monitoring_serving` on a class): status, open
alerts, a series index and incidents. They are described for each monitor in
[the stability serving tables](stability.md#the-serving-tables) and
[the model monitoring ones](model-monitoring.md#the-serving-tables). `--serving` makes the app read `status` and
`alerts` from them, and add `incidents` and `series_index`, instead of the views over the full history; the version
probe then reads their latest stamp.

`--serving` needs no Lakebase: on a small warehouse it is the cheapest way to cut the round trips of opening a dataset.
In a bundle, `monitoring_app(serving=True)` (or `app_command(serving=True)`) passes it alone; a `lakebase_instance`
turns it on as before. Use it once the monitors declare `serving: true`.

## The Lakebase read accelerator

Optionally, the serving tables are copied to Lakebase Postgres and the app reads them from there. It is off unless an
option names a credential source, it never writes to Lakebase, and any read it cannot answer is answered from the
warehouse (counted at `GET /api/lakebase`). Needs the `postgres` extra and `--serving`.

1. **Declare the sync.** Declare `serving: true` and `serving_sync: [catalog.schema.<prefix>serving_status, ...]` (the
   names of the synced tables, a list of `catalog.schema.table`) on the monitor (on a class: `stability_serving`, `stability_serving_sync`, `monitoring_serving` and
   `monitoring_serving_sync`). After the serving tables are written
   the run starts a snapshot update of each, through the workspace client of the run's own context (the one selected
   explicitly, never one resolved from the environment or `DEFAULT`); a failed trigger, or a client that cannot be
   built, is added to the run's message and never fails the run.
   Snapshot mode needs no Change Data Feed.
2. **Create the store.** With a Lakebase **Provisioned** database, declare the resources from Python:
   `lakebase_resources(scope=..., catalog=..., schema=...)` from `bricksmith.app.bundle` returns the database
   instance, its database catalog and one snapshot-mode synced table per serving table (`create_instance=False` reuses
   an instance); `monitoring_app(lakebase_instance=...)` binds it to the app (`CAN_CONNECT_AND_CREATE`), adds the
   `postgres` user scope and turns on `--serving` and the accelerator. A **Lakebase Autoscaling** project is
   referenced, never created by the bundle, because its resources have no Python classes (see
   [decision 0027](../decisions/0027-monitoring-app-authorization-and-lakebase-route.md)): create it outside the
   bundle and pass `--lakebase-endpoint projects/<p>/branches/<b>/endpoints/<e>`.
3. **Start the app with the source.** `--lakebase-instance <name>` or `--lakebase-endpoint <path>`, plus
   `--lakebase-host`, `--lakebase-port`, `--lakebase-database` and `--lakebase-schema` (defaults: `PGHOST`, `PGPORT`,
   `PGDATABASE`, which a Databricks App's database resource sets, and the scope's schema), and `--lakebase-sync
   <catalog.schema.table>` (repeatable) for the tables the app syncs after each write. The options are refused without a
   credential source.

The credential is an OAuth token used as the Postgres password, valid one hour. The app keeps one pool per Postgres user
(the caller's own name) whose connection class mints a fresh credential on each connect, and a connection lives 45
minutes, so none outlives its password. Reads run as the caller. Only single-table `SELECT` statements over the synced
serving tables are sent. Every decision or mark written through the app starts the snapshot sync in the background, at
most once per 30 seconds; the pending overlay covers the gap until the copy catches up.

Two platform behaviors to expect: snapshot synced tables leave `status.last_sync_time` unset, so check the data and not
the timestamp; and a synced table that joins an existing pipeline stays `OFFLINE` until that pipeline's next update.
Free Edition provides one Lakebase Autoscaling project, where the accelerator was proven live; the Provisioned bundle
resources are proven offline only.

## Limits

- One app process decides on one dataset or model at a time, so of two people who decide on the same alert the second gets
  `409`. Two processes over the same tables can both write: the window is the check plus the write, however many seconds the
  warehouse takes for them. Then both rows stay, the fold takes the latest, and at least the person whose write ended
  later is told. The other one may see it only in the queue.
- A write of several decisions that stops midway answers how many rows were written; read the queue again before you
  retry.
- The page was not driven in a browser by the live proof; it called the API.
- A period range in one mark is not offered; mark each selector.
- Lakebase serves `status`, `alerts`, `incidents` and `series_index` only; series, actions, runs and marks come from the
  warehouse.
- Free Edition allows at most three apps and stops each one 24 hours after it starts.
