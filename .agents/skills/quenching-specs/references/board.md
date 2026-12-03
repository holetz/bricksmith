---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*)
---

# /quenching-specs board — open the spec portal

**Input**: `$ARGUMENTS` — optional `--read-only` and `--port N`, used only by the browser fallback.

A launcher. The app, the portal server, its token and its security rules live in `.agents/quenching/bin/cq app open`
and `cq portal serve`; do not restate them. There is one interface (board, ranking, Decidir, epics, Gantt, sessions,
chat, Módulos, Docs and Configuração), and the project switcher (Ctrl+K) changes the project inside it.

## Workflow

### 1. Open the desktop app
Resolve `cq` per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the exit code. Run `.agents/quenching/bin/cq app open --project <repository root> --json`
(the root is the working directory's repository; the app registers it and starts the service itself).
On exit 0, say the app opened on that project and stop here. On exit 2 with `code: app-not-installed`, go to step 2.
Any other refusal is reported with its `code`.
**Done when:** the app opened, or the refusal is `app-not-installed`.

### 2. Fall back to the browser
Run `.agents/quenching/bin/cq portal serve --json --open $ARGUMENTS` with `run_in_background: true`, then read its first output
line. The command opens the browser on the URL with its one-time code.
**Done when:** the first line is the JSON with `url`, or a refusal with its `code` is reported.

### 3. Report
Say which door opened (app or browser). For the browser, print the `url` as given and whether the portal is read-write or
read-only and why; say that Ctrl-C or stopping the background task ends it. Say that execution stays in the host
(`/quenching-specs execute <id>`).
**Done when:** the door and, for the browser, the URL and its mode are shown.
