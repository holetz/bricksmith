---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*), AskUserQuestion, Write, Edit
---

# /quenching-align ops — converge the operations surface

**Input**: `$ARGUMENTS` (an optional target repository root; omit to use the current repository).

The operations front's convergence pass: it reads the target's declared
operations root and canonical router, applies deterministic mechanical and bounded structural
repairs, and leaves production-risk decisions with the target owner. The disposition rules live in
[ops-align/bands.md](.agents/quenching/references/ops-align/bands.md); the target tree and
router contract live in [ops-align/target-structure.md](.agents/quenching/references/ops-align/target-structure.md)
and [ops-align/entrypoint-contract.md](.agents/quenching/references/ops-align/entrypoint-contract.md).
The common front contract lives in
[front-align/mold.md](.agents/quenching/references/front-align/mold.md).

Set `TARGET_ROOT` to the supplied argument, or to `.` when the argument is omitted, and pass that
same root to every `ops_*` call as `root`.

Resolve `cq` per
[tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Use the resolved path literally and branch on exit code and JSON:
`0` is clean, `1` reports findings, and `2` is a refusal.

## Workflow

### 1. Probe before the inventory

Resolve the tool, then run the verifier before reading the operations tree:

```text
ops_read(verb="doctor", root="$TARGET_ROOT")
```

When it exits `0` with no findings, report "ops conformant, nothing to align" and stop. Do not run `ops inventory`, ask for
confirmation, or write anything. When it exits `2` with
`op-config-missing`, report the missing `opsRoot` and/or `router` exactly as returned and stop.
The probe rule is the operations application of [sweep-doctrine.md](.agents/quenching/references/align/sweep-doctrine.md)
§1. Probe before the inventory.

**Done when:** the clean case or a configuration refusal has stopped without an inventory, or a
non-clean verifier result has authorized the inventory stage below.

### 2. Read one inventory and the shared contracts

Only after exit `1`, read the verifier's JSON and run the single inventory pass:

```text
ops_read(verb="inventory", root="$TARGET_ROOT")
```

Read `ops-align/bands.md`, `ops-align/entrypoint-contract.md`, `ops-align/lifecycle.md`, and
`ops-align/target-structure.md` as the contracts for classifying the returned entry points and
findings. The verifier payload is the finding source and the inventory payload the entry
point source.

**Done when:** the declared root, router, entry points, lifecycle states, and finding evidence are
in hand.

### 3. Classify the findings

Build one plan grouped by the three bands in `bands.md`:

| Band | Finding codes | Disposition |
| --- | --- | --- |
| Mechanical | `op-undocumented`, `op-registry-stale` | regenerate the registry under the run's authorization |
| Structural | `op-adhoc-root`, `op-untyped-exit`, `op-no-router` | make one bounded edit per affected entry point, then re-probe |
| Judgement | `op-unarmed-write`, `op-disabled-check`, `op-orphan`, `op-registry-malformed`, `op-unreadable-script` | report evidence and the command that closes each |

`op-config-missing` stays a refusal from step 1, and a judgement finding stays judgement.

**Done when:** every finding has one band, affected paths, evidence, and either a bounded closure
or a named human-owned closing command.

### 4. Present one plan and gate once

Show the complete plan: registry regeneration, each structural edit, each judgement finding and
its closing command, the files touched, and the closing verifier. Ask once for authorization of
the routine batch. A code-coupled target edit or an irreversible action remains an individual
confirmation item under the shared sweep contract; the batch confirmation never absorbs either.

If the plan is rejected, write nothing and stop.

**Done when:** the complete plan has one approval, or rejection has ended the run with no writes.

### 5. Apply only the first two bands

Under the authorization, apply the mechanical closures and the bounded structural repairs. Use
`ops_write(verb="registry", write=true)` only for a mechanical registry finding, and edit only the declared
operations root or registry path for a structural finding. Never arm a write-capable entry point, archive an entry point, re-enable a disabled check, or select a router the target did not declare.

After the edits, run the same probe again:

```text
ops_read(verb="doctor", root="$TARGET_ROOT")
```

If the probe still reports findings, distinguish remaining judgement residue from failed
mechanical or structural convergence; an empty pass is not looped.

**Done when:** authorized mechanical and structural changes are applied, no judgement command has
run, and the closing probe has been executed.

### 6. Report the cycle

Report the target root, router, entry-point count, applied changes, the closing probe result, and
every judgement finding with its evidence and exact command that closes it. State explicitly when
the target was already conformant, configuration refused the run, or residue remains. This report is the run's account.

**Done when:** the report distinguishes applied closures from reported residue and names the next
human-owned action for every judgement finding.

## Invariants

- `op-config-missing` stops the run, and the root, router and inventory come from the target's declaration.
- The closing verifier is the same `ops_read(verb="doctor")` program as the probe.
