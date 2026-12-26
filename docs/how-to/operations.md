---
type: how-to
title: "Operations: events, reports, readiness, alerts, budgets and code backup"
description: "How to record run events and use reports, readiness checks, alerts, budgets and workspace code backup."
resource: "src/bricksmith/ops/**"
timestamp: "2026-10-16T00:32:19-03:00"
audience: both
authority: current
---

# Operations: events, reports, readiness, alerts, budgets and code backup

```python
from bricksmith.ops import JsonLinesSink

report = run_plan(plan, project_root=".", execution=ctx, table_io=io, events=JsonLinesSink(sys.stderr))
```

One JSON line per event carries run id, plan fingerprint, task, targets, attempt, timings, state and an error
with a class: `task_failure`, `missing_input`, `configuration`, `platform` or `statistical_alert`. Secrets and
row contents are redacted before they reach any event, report or alert. A quoted assignment such as
`password="two words"` is masked whole, including any whitespace inside the quotes; an unterminated quote masks the
rest of the text.

Two rules apply, and the one for names is wider than the one for text.

**By name.** The value of a field or job parameter is hidden when its name holds `pass`, `pwd`, `secret`, `token`,
`credential`, `auth`, `cookie` or `dsn`, names a connection string or a SAS, or names an API, private, access, account,
encryption or signing key, in snake, kebab or camel case, or with a space between the two words, singular or plural.
`primary_key`, `key_columns`, `partition_key` and `connection_strategy` stay visible.

**Inside a text**, the value after `=` or `:` is masked when the name before it says password (`password`, `passwd`,
`pwd`, `passphrase`), secret, token, credential, authorization, SAS, connection string (`connection_string`,
`conn_str`) or an API, private, access, account, encryption or signing key, dotted storage keys such as
`fs.azure.account.key.<account>.<host>` included. The plurals (`access_keys`) and the two-word spellings (`access
key`, `connection string`) count too, so prose such as `access key: missing` loses the word after the colon. A
connection string is masked up to the end of its quotes or of its line, and on the next line when its name ends the
line and that line starts with a setting closed by `;`. Its short name `str` counts with capitals
glued after it (`CONNSTRPROD`), by name too, except where they spell a form of strategy, stream, structure,
strength, stress or strict (`CONNECTION_STRATEGY`) and the name holds no other secret word: `CONN_STRICT_TOKEN`
stays masked up to the end of the line. Also masked: bearer and basic tokens, Databricks tokens, JSON web tokens, the password in a URL, the token of a URL that has no colon before the `@` (`https://<token>@host`; a
name of up to four lowercase letters, such as `git`, and the container of an `abfss://` or `wasbs://` path stay),
the `sig=` of a shared access URL and `Row(...)` contents. Two spaces between the words of a name (`access  key`) and
an index (`access_keys[0]=`) count too, as does a key given to a flag with a space (`--access-keys <value>`), unless what follows is a `<placeholder>`, a `$VARIABLE` or one word of
letters with no capital after the first (`to`, `Required`; `--api-key KEY` is masked). After `;` or `#` in an address, the value of a secret name (`cookie`, `dsn` and names that end in `auth` included, not
`AuthMech` or `authType`) and of `sig` is masked.

A secret value goes on past `;`, `,` and `&` while no other setting starts there, so `MY_TOKEN=ab;cd` is hidden whole
and `a=1;token=x;b=2` and the query of an address keep what follows. On an environment line (`NAME=value`, capitals, at
the start of the line) it also goes on past spaces.

A last pass takes more away from the text that these rules have masked:

- the word, or the quoted text, after a flag whose name ends in a secret word (`--password <value>`, `-storepass
  <value>`; `auth`, `cookie` and `dsn` count here too). The limits are those of `--access-keys`: one ordinary word, a
  `<placeholder>`, a `$VARIABLE` and another flag stay, and so does what follows `--no-password`. A usage text such as
  `--token TOKEN` loses the word in capitals;
- the block of a private key, of any kind, from its begin line to its end line, or to the end of the text when the end
  line is missing. A certificate and a public key stay;
- the value of `authKey`, its plural, and both with `_`, `-`, `.` or one space between the words, in any case;
- the rest of an unquoted value past a `"` or a `)` that a letter or a digit follows directly (`password=ab"cd`);
- a value in `()` or `{}`, up to its closing mark, on a later line too; with no closing mark, up to the end of the line
  and the lines indented deeper. A call is no bracket: `password=get(url, 30)` keeps its `, 30)`;
- an unquoted value that goes on after a backslash at the end of the line;
- the value of `cookie`, and the pairs after `Cookie:`, unless it is one ordinary word (`cookie: none`).

**Not masked:**

- DSN and bare `auth` assignments inside a text, outside the address case above, and the plural `cookies=`;
- a secret under a harmless name in no known shape, such as a bare word in the path of an address;
- what follows a space in a value that is not on an environment line (`password: two words`); quote the value;
- the rest of an unquoted value past a `'` (`password=ab'cd`, `token=get('cd')`), or past a `"` or a `)` that another
  mark follows;
- a value that goes on after a space and a backslash, or in quotes on the line after the backslash;
- `authKey` with an index (`authKeys[0]=<value>`) or with two spaces between the words;
- after a flag: one ordinary word (`--password hunter`), a value that starts with `-` or `<`, a value in brackets, one
  that goes on after a backslash, a flag whose name goes on after the secret word (`--token-file <value>`), and a list
  of arguments (`['--token', '<value>']`);
- a cookie that is one ordinary word, holds a `,` or is written over several lines;
- the lines of a private key whose begin line is not in the text;
- a token in an address that holds `;`, `,`, `?` or `#` before the `@`: nothing tells it from an ordinary address.

## Reports and diagnosis

```bash
bricksmith run apply --plan plan.json --report report.json
bricksmith ops report --report-in report.json --plan plan.json          # add --json for machines
bricksmith ops diagnose --report-in report.json --plan plan.json --task main.sales.mart
```

A diagnosis names the cause, the upstream chain, the root causes, writes that may be partial and the review-first
`bricksmith run replay` command. Cost is shown as `unavailable` with a reason unless a usage provider reports it.

### Diagnose a Databricks run from its id

```bash
bricksmith --profile <profile> ops diagnose --run-id 1234567890          # a job run or a task run id; --json for machines
```

The run is read from the workspace with the explicit profile (never a fallback one; needs `bricksmith[sdk]`). Each
failed task is listed with its message and the last lines of its traceback, with terminal colour codes stripped,
workspace paths such as `/Workspace/Users/<name>/.bundle/<bundle>/<target>/files/src/pkg/job.py` rewritten to
`src/pkg/job.py`, and secrets redacted. Exit 0 when the run is readable (a run that did not fail prints
`nothing to diagnose`). A job run in the failed state none of whose tasks failed, such as a failure outside the tasks,
prints `no failed task found` and exits 4, so a CI script can tell it from a clean run; a run id the profile cannot
read is also a validation error. Nothing in the workspace changes. The
portal's Jobs screen shows the same summary from the **Diagnose** button of a failed run.

## Readiness

```toml
[[ops.inputs]]
table = "main.sales.raw_orders"
max_age_seconds = 86400
min_rows = 1
required_columns = ["order_id"]
max_null_fraction = { order_id = 0.0 }
```

`bricksmith ops readiness` evaluates them against the selected environment (exit 4 when not ready), or use
`--table NAME --max-age S --min-rows N`. Library: `evaluate_readiness(specs, inspector, now)` with any inspector.

### Watching readiness on a schedule

`ops readiness` answers once. To follow a period as its inputs arrive, schedule `bricksmith ops watch` (a job with a
cron trigger, or any scheduler: each call is one evaluation):

```toml
[ops.watcher]
mode = "notify"                                  # the default; "start" is the only way a run opens by itself
command = "bricksmith run apply --period {period}"   # printed in the notice; {period} and {slice} are filled in

[[ops.inputs]]
table = "main.sales.raw_orders_{period}"         # {period} and {slice} may appear in a table name
slice = "north"                                  # optional: the input belongs to this slice only
min_rows = 1
```

```bash
bricksmith ops watch --table main.ops.readiness_state --period 2026-11 --slice north --slice south
bricksmith ops watch-history --table main.ops.readiness_state --period 2026-11
```

Each period (and slice) is a scope whose state is `ready`, `waiting` (an input is missing, stale or incomplete) or
`unavailable` (metadata could not be read). The state table (`delta.appendOnly`, refused when an existing table lacks
it) gets one row per **transition**, with the time, the previous state and the findings as evidence; an evaluation that
finds the same state records and notifies nothing. Each transition is notified once, through the log adapter by default
(replace `notifier_factory` in `bricksmith.ops.watch_cli`, or pass an `AlertNotifier` to `watch_once`). The first
observation in `waiting` is recorded without a notice. `ops watch` exits 0 whatever the state.

In `notify` mode nothing starts: the notice and the output carry the command a person runs. `mode = "start"` runs that
command, as an argument list and without a shell, once on a transition to `ready`; a failed start exits 4 and is never
retried by the watcher. Library: `watch_once(scope, inputs, inspector, store, config=..., notifier=..., starter=...)`
with a `MemoryStateStore` or a `DeltaStateStore`.

## Input guard

`bricksmith run apply` and the deployed entrypoint inspect each task's declared data inputs (`ctx.read`
bindings) just before it runs. An input must exist and hold at least one row; when the plan shows that its
producing task writes one period slice, the row must belong to that slice (`column = period end`). A task with
a missing or empty input ends `blocked` with the reason `missing input: <table>: <why>`, error class
`missing_input` (`platform` when the table could not be inspected), no attempts and no writes; its dependents are
blocked as usual. `bricksmith ops diagnose` names the input. External reads and `read_state` are not checked.

```python
class Mart(OverwriteTable):
    reads = ("orders", "rates")
    optional_inputs = ("rates",)  # never checked
    # require_inputs = False  # or exempt the whole task
```

`--no-input-check` skips the guard for one run. In the library, `run_plan(..., input_inspector=...)` takes any
object with `inspect(physical, *, column=None, value=None) -> InputState` (`bricksmith.runner.inputs`); without
it nothing is inspected. The CLI uses `SparkInputInspector`, which asks `tableExists` and one `SELECT 1 ... LIMIT 1`
and never reads row contents. It runs only with the default Spark table I/O. This is separate from
[readiness](#readiness), which also checks age, row minimums and null fractions on demand.

## Alerts

```python
notifier = AlertNotifier(
    [FileAdapter("alerts.jsonl")],
    JsonFileAlertStore("alerts-state.json"),
    dedup_window_seconds=3600,
    max_payload_bytes=4096,
    max_attempts=3,
)
notify_report(report, notifier)  # delivery failures are recorded in notifier.records; the report is untouched
```

Adapters are opt-in and generic (`LogAdapter`, `FileAdapter`, `WebhookAdapter`, `ChatCardAdapter`); write your own
with `name` and `deliver(payload)`. Monitoring emits `AlertEvent`s to the same notifier.

### Chat cards

`ChatCardAdapter` posts each alert to a chat webhook as a structured card. The URL is always a secret reference,
resolved on the first delivery. A literal URL is refused, and errors name only the reference:

```python
from bricksmith.io import workspace_resolver
from bricksmith.ops import AlertNotifier, ChatCardAdapter

chat = ChatCardAdapter("secret:alerts/chat-webhook", workspace_resolver(clients.secrets()), max_bytes=4096)
notifier = AlertNotifier([chat])
```

`format_card(payload, max_bytes=...)` builds the card: `type`, `version`, `title` (`[SEVERITY] kind: subject`),
`summary`, `severity`, `key`, `truncated` and `sections` (`Alert`, `Run`, `Details`), each with `facts` as
`name`/`value` pairs. Its JSON never exceeds `max_bytes` (at least 256). When the card is too large, it drops detail
facts first, then the run section, then alert facts, then shortens the summary and the title, and sets `truncated`.
The card is vendor-neutral; pass `formatter=` to map it to the dialect your chat tool expects.

## Budgets and the dry-run

```toml
[ops.budgets]
max_concurrency = 4
max_scan_bytes = 10_000_000_000
max_maintenance_ops = 2
max_monthly_dbus = 1200      # optional; read by the portal's Costs screen
max_monthly_cost = 350.0     # optional, list-price currency; read by the portal's Costs screen

[ops.estimates."main.sales.order_totals"]
scan_bytes = 2_000_000_000
```

`bricksmith ops explain --task ...` lists expensive operations and budget violations before anything runs (exit 4
on violation). Sizes are only what you declare; tasks without one are listed as unchecked. The two monthly spend
keys are not run limits: the [Costs screen](costs.md) compares them with the billing system tables.

## Calibrate compute from past runs

```bash
bricksmith ops calibrate                                  # reads .bricksmith/runlog/events.jsonl
bricksmith ops calibrate --log events.jsonl --plan plan.json --runs 10 --json
```

Runs started with `--spark-metrics` keep per-task Spark metrics in the run log. `ops calibrate` takes, per task, the
median over its measured runs and proposes a **profile** and a scheduling **weight** (the `ops = {"weight": N}` of
[Scheduling order and weights](running.md)): `heavy` (weight 4) when the task spills to memory or disk or its median
CPU reaches `--cpu-heavy` seconds (default 900), `light` (weight 1) below `--cpu-light` seconds (default 60) with
little shuffle, else `standard` (weight 2). It also flags a task whose newest 3 runs are `slower` or `faster` than the
earlier ones by more than `--drift-ratio` (default 1.5). With `--plan` each row shows the weight the task declares
today. A task without measured runs is `insufficient`, with the reason (serverless compute exposes no metrics).

The output is a proposal to review: the command never edits a file, a plan or a job.

## Back up workspace code to a volume

```toml
[ops.backup]
folders = ["/Workspace/Shared/analytics", "/Workspace/Users/someone@example.com/notebooks"]
volume = "main.ops.code_backups"
prefix = "nightly"            # optional path before the date folder
extensions = [".py", ".sql"]  # optional; replaces the default allow-list
max_file_bytes = 5_242_880    # optional; larger files are skipped
include_git_folders = false   # Databricks Git folders already live in a remote
```

```bash
bricksmith --profile <profile> ops backup-code                  # preview: what each archive would hold
bricksmith --profile <profile> ops backup-code --apply          # write the archives
bricksmith --profile <profile> ops backup-code --folder /Workspace/Shared/x --volume c.s.v --apply
```

Each folder is walked recursively and written as one archive, `<volume>/[<prefix>/]<YYYY-MM-DD>/<folder>.tgz`
(the UTC date; `--date` reruns a day). `<folder>` is the folder's last path segment, so two folders with the same
last segment are refused. Only code is kept: files whose extension is on the allow-list (`.py .sql .scala .r .ipynb
.json .yaml .yml .toml .md .txt .sh .cfg .ini` by default, case-insensitive) and notebooks, exported as source with
their language extension (`.py`, `.sql`, `.scala`, `.r`). Hidden files and folders (`.git` included), Databricks Git
folders (unless `--include-git-folders`), files over the size cap and other object types are skipped, and the report
names each skip with its reason. Every folder is listed before anything is written, so a missing folder writes
nothing. Flags override `[ops.backup]`; an explicit profile is required.

The command is preview by default, so a job task runs it with `--apply`, for example a Python wheel task with the
`bricksmith` entry point and the parameters `["--profile", "...", "ops", "backup-code", "--apply"]`, or calls the
library from a task:

```python
from bricksmith.io import files_api_client
from bricksmith.ops import BackupConfig, SdkWorkspaceSource, run_backup

config = BackupConfig(folders=("/Workspace/Shared/analytics",), volume="main.ops.code_backups")
report = run_backup(SdkWorkspaceSource(clients.workspace()), files_api_client(clients), config)
```
