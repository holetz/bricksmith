---
type: how-to
title: "Read-only MCP server"
description: "How to register the read-only bricksmith-mcp server in an agent harness and use its graph, lineage, catalog, run diagnosis, freshness, guarded query and Genie tools."
resource: "src/bricksmith/mcp/**"
timestamp: "2026-12-07T19:50:00-03:00"
audience: both
authority: current
---

# Read-only MCP server

`bricksmith-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server over stdio. It lets an agent
harness ask about one bricksmith project (its task graph, table lineage and catalog) and, with a Databricks profile,
about the workspace (a failed run, a table's freshness, a read-only query, a Genie agent) without running the CLI or
holding a credential. Every tool is read-only and says so (`readOnlyHint`); nothing the server does writes a table, a
job, an agent or a file. `genie_ask` is the one tool marked not idempotent (`idempotentHint: false`): asking adds a
conversation to the caller's own Genie history.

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
| `run_diagnosis` | profile | the [run diagnosis](operations.md) of a job or task `run_id`: state, failed tasks, traceback and log tails, secrets redacted |
| `table_freshness` | profile, warehouse | the last data-changing Delta history entry of a physical `table` (maintenance entries skipped) and its age; with `max_age_seconds`, the `ready`/`stale`/`unavailable` verdict |
| `query` | profile, warehouse | the rows of one read-only statement, at most `limit` (default 100, max 1000) |
| `genie_ask` | profile | one question to a Genie `agent_id`: in `mode` `chat` (default), the answer text with the SQL and statement of each query; in `agent`, the report with its citations and steps. `conversation_id` follows up |
| `genie_agents` | profile | every Genie agent the principal can see: id, title and description |
| `genie_last_benchmark` | profile | the newest benchmark evaluation run of an `agent_id`: status, time, who ran it, and the counts of questions, done, correct and needing review; `run` is null when there is none |
| `genie_usage` | profile, CAN MANAGE on the agent | the conversations of every user of an `agent_id` in the last `days` (default 7, max 90), per day; the platform's refusal comes back as the error |

The offline tools read the project files statically (task modules are never imported) and re-read them on every call,
so edits are seen without restarting the server. A failing tool answers with an error result (`isError`) and the
server keeps running.

### The query guard

`query` accepts exactly one statement that starts with `SELECT` or `WITH`. Outside comments, string literals and
backquoted identifiers it refuses a second statement and any write, DDL, permission, maintenance or session keyword
(`INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, `REVOKE`, `COPY`, `OPTIMIZE`,
`VACUUM`, `CALL`, `SET`, `USE`, `COMMENT`, and similar). A refused statement never reaches the workspace. A column
whose name is one of those words is written backquoted (`` `comment` ``). The accepted statement runs as
`SELECT * FROM (<query>) AS q LIMIT <n>` with a two-minute timeout. The guard is the first layer; the profile's
read-only grants are the second.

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

- Tools only, over stdio: no resources, prompts or HTTP transport.
- `table_freshness` reads Delta history, so a view or a non-Delta table answers with the statement's error.
- `run_diagnosis` reads any run the profile can see; it does not narrow runs to the project's bundle.
