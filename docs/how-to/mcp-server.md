---
type: how-to
title: "MCP server"
description: "How to register the bricksmith-mcp server in an agent harness and use its graph, lineage, catalog, evidence, run diagnosis, freshness, guarded query, profile, compare, export and Genie tools."
resource: "src/bricksmith/mcp/**"
timestamp: "2026-12-12T15:30:00-03:00"
audience: both
authority: current
---

# MCP server

`bricksmith-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server over stdio. It lets an agent
harness ask about one bricksmith project (its task graph, table lineage and catalog) and, with a Databricks profile,
about the workspace (a failed run, a table's freshness, a read-only query, a Genie agent) without running the CLI or
holding a credential. Every tool is read-only and says so (`readOnlyHint`) except `table_export`, which adds a new file to a volume and only
when asked to (see [Export to a volume](#export-to-a-volume)); nothing the server does writes a table, a job or an
agent, and nothing replaces or deletes a file. `genie_ask` and `table_export` are marked not idempotent
(`idempotentHint: false`): asking adds a conversation to the caller's own Genie history, exporting adds a file.

```bash
pip install 'bricksmith[mcp]'        # the workspace tools need the Databricks SDK; the offline tools need nothing
bricksmith-mcp --project .           # speaks JSON-RPC on stdin/stdout; a harness starts it for you
```

`initialize` and `tools/list` answer offline, so registering the server needs no workspace, network or profile. The
workspace client is built on the first workspace tool call.

## Options

| Option | Meaning |
| --- | --- |
| `--project DIR` | project root holding `bricksmith.toml` (default `.`) |
| `--description FILE` | a [project description](project-description.md) read instead of discovering task modules; `graph_lookup`, `lineage_lookup` and `catalog_lookup` answer from it (read on every call, so edits are seen); the registry still comes from `--project` |
| `--env`, `--env-file`, `--profile`, `--target` | the explicit context of the workspace tools, resolved as by the CLI (see [Context and command line](context-and-cli.md)) |
| `--slice SELECTION` | the [execution slice](#the-execution-slice) of the table tools: values `a,b`, a set `@name` or `all` (default `$BRICKSMITH_SLICE`, else the target's default) |
| `--evidence-dir DIR` | directory of stored numbers evidence, read by `evidence_lookup` (relative to `--project`) |
| `--usage-log FILE` | append one JSON line per tool call to `FILE` (default: no log); see [The usage log](#the-usage-log) |
| `--warehouse ID` | SQL warehouse of `table_freshness` and `query` (default `$BRICKSMITH_WAREHOUSE_ID`) |
| `--genie-caller LABEL` | caller label the Genie tools send on every request as `caller/agent_tool label/<LABEL>` (default `bricksmith-mcp`; letters, digits, `.`, `-`, `_`); see [Genie agents from apps and agent tools](genie-api.md) |

The server stores no credential: it keeps the profile name and lets the Databricks SDK authenticate, exactly like the
CLI. Use a profile whose principal has read-only grants; the server never broadens them.

## Tools

| Tool | Needs | Answers |
| --- | --- | --- |
| `graph_lookup` | project | one task's node, upstream and downstream tasks and reads; without `task`, every task, the run order and the diagnostics |
| `lineage_lookup` | project | the tasks writing and reading a `table` (logical or physical name) and the tables upstream and downstream of it |
| `catalog_lookup` | project | one table's catalog entry (description, grain, registry columns with type and sensitivity, producers); without `table`, the table list with documentation status. The registry is the project's `[registry]` file, or `registry` relative to the project |
| `evidence_lookup` | `--evidence-dir` | the stored [numbers evidence](quality.md): each contract's latest result, or with `contract` its history newest first (`limit` 1..20, default 5) with the measures' statuses; a file whose fingerprint does not match its content is listed as invalid, never as a pass |
| `run_diagnosis` | profile | the [run diagnosis](operations.md) of a job or task `run_id`: state, failed tasks, traceback and log tails, secrets redacted |
| `table_freshness` | profile, warehouse | the last data-changing Delta history entry of a physical `table` (maintenance entries skipped) and its age; with `max_age_seconds`, the `ready`/`stale`/`unavailable` verdict |
| `query` | profile, warehouse | the rows of one read-only statement, at most `limit` (default 100, max 1000) |
| `table_profile` | profile, warehouse | rows of `table` inside the slice and, per column (all, or `columns`, at most 40): nulls, distinct, min and max (min and max and distinct are skipped for arrays, maps, structs and binaries) |
| `table_compare` | profile, warehouse | two tables inside the slice joined on `keys` (null-safe): row counts, keys on one side only, matched rows, and per column (all common, or `columns`, at most 20) how many matched rows differ, with up to 10 differing keys; keys should be unique per side |
| `table_export` | profile, warehouse, write access to the volume | previews, or with `apply` writes, the first `limit` rows (default 10 000, max 100 000) of `table` inside the slice as a new CSV file at `path` of `volume` |
| `routine_status` | project | the routines `bricksmith.toml` declares, each with its last run, last state and overdue flag from the routine ledger; `name` narrows it to one. No declared routine or no ledger answers `{"state": "unknown", "reason": ...}` |
| `platform_search` | project | the stored [platform records](platform-knowledge.md) newest first (at most 50), by `query` words and `since` date; with `impact` true, also the findings on the project's platform surface that nobody triaged. An empty store answers `unknown` |
| `cost_overview` | profile, warehouse, `[costs] table` | the list-price spend of the last `window_days` (1..366, default 30) of the project cost table, grouped `by` `attribution` (default), `sku` or `day`, read inside the slice with a fixed statement. A missing table, warehouse or usage answers `unknown` |
| `runs_recent` | profile, `bundle.name` in `databricks.yml` | the recent runs of the bundle's jobs, newest first, at most `limit` (1..50, default 50): run and job ids, job name, start, duration and result state; `job` and `state` filter. No parameters or logs: diagnose one run with `run_diagnosis` |
| `genie_ask` | profile | one question to a Genie `agent_id`: in `mode` `chat` (default), the answer text with the SQL and statement of each query; in `agent`, the report with its citations and steps. `conversation_id` follows up |
| `genie_agents` | profile | every Genie agent the principal can see: id, title and description |
| `genie_last_benchmark` | profile | the newest benchmark evaluation run of an `agent_id`: status, time, who ran it, and the counts of questions, done, correct and needing review; `run` is null when there is none |
| `genie_usage` | profile, CAN MANAGE on the agent | the conversations of every user of an `agent_id` in the last `days` (default 7, max 90), per day; the platform's refusal comes back as the error |

The offline tools read the project files statically (task modules are never imported) and re-read them on every call,
so edits are seen without restarting the server. A failing tool answers with an error result (`isError`) and the
server keeps running.

### The execution slice

A project that declares a [`[slice]`](running.md) reads and writes only the rows of the selected values. The server
honors it in every tool that reads the rows of a table: `table_profile`, `table_compare`, `table_export` and `cost_overview` read each
declared table through a filter on its slice column (found by the name given, or by the table's logical or physical
name in the project graph), and the answer carries the slice (`region=north,south`).
Names match in any case and any qualification: `orders`, `shop.orders` and `MAIN.shop.orders` all reach a table
declared as `main.shop.orders`, because the server cannot know the session's current catalog and schema; a name that
reaches declared tables with different slice columns is refused, never read whole. A table the slice does not declare
is read whole, exactly as a task run would. A project that declares a slice and gives no selection (no `--slice`, no
`BRICKSMITH_SLICE`, no default for the `--target`) fails these tools with the library's message; nothing is read
unfiltered, and `all` is the explicit everything.

`query` is free SQL and cannot be narrowed, so while the slice narrows the rows it refuses a statement that names a
table declared under `[slice.tables]` and points to the table tools. Two checks run and either one refuses: the
earlier check over the raw text (the table's spelling anywhere, such as `my-cat.shop.orders-x`, still refuses), and a
lexer that tells string literals, comments and quoted identifiers apart before any name is matched, so a comment marker
inside a literal (`SELECT '/*' AS x, t.* FROM main/**/.shop.orders t`) cannot hide a name. Together they only ever add
refusals. While the slice narrows:

- A name matches in any case and any qualification, with quotes, comments and whitespace around the dots ignored
  (`main . shop . orders`, `main./**/shop.orders` and `orders` all refuse). This is deliberately conservative: a table
  name inside a literal, a comment or a quoted identifier, or a column or alias spelled like the table's last part,
  also refuses.
- A relation named dynamically or by path is refused whatever it names: `IDENTIFIER(...)`, `table_changes(...)`,
  `cloud_files(...)`, every `read_*(...)` reader such as `read_files`, and a quoted path such as
  ``parquet.`/mnt/data` ``. A function matches by the last part of its name, whatever qualifies it, so
  `system.builtin.read_files(...)` refuses too. `EXECUTE` refuses as a keyword of the statement itself; the word inside
  a string literal or a comment (`WHERE status = 'execute'`) does not.
- A relation after `FROM`, `JOIN` or a comma of a `FROM` list must be a subquery, a function call or a plain
  `[catalog.][schema.]name`; anything else (a literal, a parameter, a name with more than three parts, an unbalanced
  parenthesis, unterminated text) is refused rather than guessed. A field read with the JSON path operator, such as
  `x:from`, is a field, not a `FROM`.

The limit: a text check cannot see what a view or a SQL function reads, so a view or function defined over a sliced
table is read whole through `query`. Keep such objects out of reach of the server's principal, or read the base table
with the table tools. The graph, lineage, catalog, evidence, run, freshness and Genie tools read no rows of a sliced
table and report no slice.

### Export to a volume

`table_export` is a preview unless `apply` is true: it returns the target path (`/Volumes/<catalog>/<schema>/<volume>/<path>`),
the row count, the size, whether the rows were cut at `limit` and whether the file already exists, and writes nothing.
With `apply` it uploads the CSV with `overwrite=False` after checking that the file does not exist, and refuses an
existing file with a message naming it; it never replaces, appends or deletes. `path` is relative, ends in `.csv` and
follows the [volume path rules](external-io.md). The principal needs write access to the volume; the server never
broadens it.

### The usage log

With `--usage-log FILE` each tool call appends one JSON line: `ts`, `tool`, the argument **names** (never their
values), `slice`, `ok` and `ms`. It records neither answers nor credentials. A log that cannot be written is reported
once on stderr and never changes an answer. Without the option no file is written.

### The query guard

`query` accepts exactly one statement that starts with `SELECT` or `WITH`, written in a fail-closed subset of SQL.
First it refuses any text that contains `--`, `/*`, `*/`, a backslash, `$$` or a control character other than tab,
CR and LF, anywhere, even inside a string literal. Remove comments, and write a backslash as `chr(92)`. Then, outside
string literals and quoted identifiers, it refuses a second statement and any write, DDL, permission, maintenance or
session keyword (`INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, `REVOKE`,
`COPY`, `OPTIMIZE`, `VACUUM`, `CALL`, `SET`, `USE`, `COMMENT`, and similar). A refused statement never reaches the
workspace. A column whose name is one of those words is written backquoted (`` `comment` ``). The accepted statement
runs as `SELECT * FROM (<query>) AS q LIMIT <n>` with a two-minute timeout.

The guard is a first layer, not the security boundary. The security boundary is the identity of the profile the server
runs as: use a principal that has only `USE CATALOG`, `USE SCHEMA` and `SELECT` on what it may read, and a warehouse
it can only read through. See [decision 0041](../decisions/0041-mcp-query-guard-fail-closed-subset.md).

## Register it in a harness

Each harness starts the command itself; give it the project root and, for the workspace tools, the context.

`bricksmith agents install --apply` writes these registrations, with the skill pack, for every harness below; see
[Agent skills](agent-skills.md#install-the-pack-in-a-harness). By hand:

Claude Code (project scope, written to `.mcp.json`):

```bash
claude mcp add --scope project bricksmith -- bricksmith-mcp --project . --env free --warehouse <warehouse-id>
```

OpenCode (`opencode.json`):

```json
{
  "mcp": {
    "bricksmith": {
      "type": "local",
      "command": ["bricksmith-mcp", "--project", ".", "--env", "free", "--warehouse", "<warehouse-id>"]
    }
  }
}
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.bricksmith]
command = "bricksmith-mcp"
args = ["--project", "/path/to/project", "--env", "free", "--warehouse", "<warehouse-id>"]
```

VS Code (`.vscode/mcp.json`):

```json
{
  "servers": {
    "bricksmith": {
      "type": "stdio",
      "command": "bricksmith-mcp",
      "args": ["--project", "${workspaceFolder}", "--env", "free", "--warehouse", "<warehouse-id>"]
    }
  }
}
```

When the project uses `uv`, the command can be `uv` with `["run", "--extra", "mcp", "bricksmith-mcp", ...]` so the
server runs in the project environment. Leave out `--env` and `--warehouse` to expose only the offline answers in
practice: the workspace tools are still listed and answer with a clear error until a profile and a warehouse are given.

## Limits

- Tools only, over stdio: no resources, prompts or HTTP transport. The server writes no file in the project, and no
  proposal files: the export writes only to a volume.
- The table tools run on the warehouse and are proven here with fakes; no live workspace proof is recorded for them.
- `table_compare` joins on the keys you give; duplicate keys inflate the matched count.
- `table_freshness` reads Delta history, so a view or a non-Delta table answers with the statement's error.
- `run_diagnosis` reads any run the profile can see; it does not narrow runs to the project's bundle.
