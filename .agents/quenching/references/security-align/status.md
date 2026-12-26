---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*)
---

# /quenching-align status security — read the security pillar

**Input**: `$ARGUMENTS` (an optional target repository root; omit to use the current repository).

The read-only status/audit view of the security pillar. It reports live evidence. Resolve `cq` per
[tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Set `TARGET_ROOT` to `$ARGUMENTS`, or `.` when omitted, and run:

```text
security_read(verb="audit", root="$TARGET_ROOT")
```

Branch on the JSON and exit code: `0` is a report with no question `refused`; `2` with `questions`
is the full report, some `refused`; `2` without it is a refusal: preserve it and the affected path
exactly. A payload with `questions` is the complete read model.

## Workflow

### 1. Read the status payload

Re-read the payload using the `security_read(verb="audit")` call above. Branch on its exit code and
preserve its measured, refused or not-measured state.

**Done when:** the payload is captured, or the refusal is preserved with its reason.

### 2. Report the questions

Report one compact table:

| Question | State | Evidence |
| --- | --- | --- |
| `workflow-permissions` | `present`/`unbounded`/`missing`/`refused` | workflow paths, workflow/job declaration counts, `writeAll` (where `write-all` is granted, which makes the state `unbounded`) and `writeScopes` (scopes granted `write`, evidence only) |
| `secret-ignore-coverage` | `present`/`missing`/`refused` | ignore path and recognized secret classes, never secret values |
| `advisory-dependency-configuration` | `present`/`missing`/`refused` | recognized advisory configuration paths |
| `access-ownership` | `present`/`missing` | recognized ownership declaration paths, never owner values |
| `agent-grants` | `present`/`missing`/`not-measured`/`refused` | `.claude/settings.json` and `.mcp.json`, each finding's code and value; a finding with `severity: warning` (`interpreter-shell-allow`) is shown and does not make the state `missing` |
| `ci-enforcement` | `present`/`relaxed` | `shared.ci.enforce` and any user or local layer that declares it (ignored); `relaxed` means a merge can rest on the local gate alone |

Then report the payload's `controls` block — each catalog control id, its requirement ids with `present`, `missing`, `not-measured`, `refused` or `retired`, and the evidence paths. `present` is candidate evidence, never conformance; the block never changes `ok` or the exit code.

Preserve every question key, state, evidence path and detail returned by the route. Distinguish a
missing declaration from a source that was not measurable or was refused. Preserve the payload's
`readOnly` and `writePolicy` values: the pillar read workflow permissions, ignore patterns,
advisory configuration, ownership declarations and committed agent configuration, and exposed no secret or owner value.

**Done when:** every returned question has a state and evidence row, and no secret or owner value
has entered the report.

### 3. Hand back control

State that this command wrote nothing. Security has no align, doctor, bands file or
conductor row, and the target owner decides any action.

**Done when:** the report states its read-only boundary and observed exit code.

## Invariants

- The payload's `present`, `missing`, `not-measured` and `refused` states stay distinct.
- No secret or access-owner value is copied into the report.
