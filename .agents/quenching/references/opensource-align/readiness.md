---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*)
---

# /quenching-align status opensource — assess a repository before it goes public

**Input**: `$ARGUMENTS` (an optional target repository root, an optional `--evidence <path>` to
the owner's reviewed license, consent and provenance evidence, and an optional `--denylist <path>`
to the owner's sensitive terms, kept outside the target; omit the root to use the current
repository).

The read-only pre-publication assessment of the open source front, run
**before** `/quenching-align opensource` when the owner wants to open a private
repository. It reports blockers, warnings and the coverage it could not measure, and leaves
publication, artifacts, history and visibility alone. The
evidence contract, the finding classes and the disposition of each are in
[opensource-readiness/report.md](.agents/quenching/references/opensource-align/opensource-readiness/report.md).

Resolve `cq` per
[tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Set `TARGET_ROOT` to the supplied root, or to `.` when omitted, and run:

```text
opensource_read(verb="readiness", root="$TARGET_ROOT", evidence="<path>", denylist="<path>")   # evidence, denylist: optional
```

Branch on the exit code: `0` is a complete measured assessment with no finding, `1` carries
measured findings, and `2` means at least one category was not measured or was refused — any
finding already measured is still in the payload. Exit `0` describes the assessed scope only and approves no publication.

## Workflow

### 1. Read the readiness payload

Run the invocation above once. Preserve `scope`, `scanners`, `coverage`, `blockers`, `warnings`
and `truncated` as returned. The payload is free of values, and reading a named location back is how a secret reaches the
transcript, so scanners, named files and named commits stay unopened.

**Done when:** the payload and its exit code are captured.

### 2. Report blockers, warnings and coverage separately

Report three tables, in this order, per
[opensource-readiness/report.md](.agents/quenching/references/opensource-align/opensource-readiness/report.md)
§The report:

| Table | Rows |
| --- | --- |
| Blockers | every `blockers[]` row — class, code, location, commit, owner remediation |
| Warnings | every `warnings[]` row — class, code, location, owner remediation |
| Coverage | one row per class — state, code, scanner; then the history scope (`refs`, `shallow`, `historyComplete`) and the `untracked`/`ignored` counts that were not scanned |

A class that is `not-measured`, `partial` or `refused` stays so in the report and is named as the
reason the assessment is incomplete. A missing scanner is named with the
install the owner may choose.

**Done when:** every class has a coverage row and every finding keeps its code and remediation.

### 3. Hand back control

State that this command wrote nothing and that remediation and publication are the owner's: the
`remediation` of each row is a route for the owner. After the
owner clears the blockers, name `/quenching-align opensource` for the community
artifacts and this command again to reassess.

**Done when:** the report states its read-only boundary, the observed exit code and that no
result is a publication approval.

## Invariants

- Read only: no target write, fetch, ref change, scanner install or remote credential
  verification.
- Secret values, snippets, scanner messages, personal addresses, denylist terms and absolute paths stay out of the report.
