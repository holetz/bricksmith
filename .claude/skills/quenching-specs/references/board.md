---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*)
---

# /quenching-specs board — open the project portal

**Input**: `$ARGUMENTS` — optional `--read-only` and `--port N`.

A launcher. The portal server, its token and its security rules live in `cq portal serve`; do not restate them. There is one interface over the project of the current directory: the panels Início, Tarefas (board, épicos, Decidir), Portfólio (with the Gantt), Configuração and Deploy. `cq specs serve` is an alias of the same server.

## Workflow

### 1. Open the portal in the browser
Resolve `cq` per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the exit code. Run `.agents/quenching/bin/cq portal serve --json --open $ARGUMENTS` with
`run_in_background: true`, then read its first output line. The command opens the browser on the URL with its one-time code.
**Done when:** the first line is the JSON with `url`, or a refusal with its `code` is reported.

### 2. Report
Print the `url` as given and whether the portal is read-write or
read-only and why; say that Ctrl-C or stopping the background task ends it. Say that execution stays in the host
(`/quenching-specs execute <id>`).
**Done when:** the URL and its mode are shown.
