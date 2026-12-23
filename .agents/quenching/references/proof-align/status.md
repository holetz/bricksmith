---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*)
---

# /quenching-align status proof — read the verification surface

**Input**: `$ARGUMENTS` (an optional target repository root; omit to use the current repository).

The common front contract is in
[front-align/mold.md](.agents/quenching/references/front-align/mold.md), and the proof
disposition map is in
[proof-align/bands.md](.agents/quenching/references/proof-align/bands.md). This
read-only view reports the declared proof root, layers
with reach, budgets and test counts, fixture-library health, measured roots and floors, CI
definitions and invocation evidence, and findings grouped by the disposition bands. It reports an
absent floor or artifact as absent and states that the target suite was not run.

The payload is produced by `proof_read(verb="status")`; the finding and disposition rules live in
[proof-align/bands.md](.agents/quenching/references/proof-align/bands.md),
[proof-align/gate-contract.md](.agents/quenching/references/proof-align/gate-contract.md),
and [proof-align/layer-contract.md](.agents/quenching/references/proof-align/layer-contract.md).
Resolve `cq` per
[tool-resolution.md](.agents/quenching/references/align/tool-resolution.md) and branch
on exit code and JSON: `0` is a clean report, `1` carries findings, and `2` is a refusal.

## Workflow

### 1. Read the status payload

Set `TARGET_ROOT` to the supplied argument, or to `.` when the argument is omitted, and run:

```text
proof_read(verb="status", root="$TARGET_ROOT")
```

On exit `2`, report the refusal and every missing or invalid declaration exactly as returned. On exit `0` or `1`, the payload is the complete read model.

**Done when:** the status payload is captured, or a refusal has been reported, and nothing has
been written.

### 2. Classify and report the front

Report one compact table:

| Band | Evidence |
| --- | --- |
| Configuration | target root, declared proof root, layer declarations and any refusal state |
| Layers | every declared layer's reach, budget, required state and collected test count; an empty layer reads as empty |
| Fixtures | fixture-library count and health, loose copies, and conftest ownership |
| Measurement | measured roots, their floor and last achieved value when the payload has one; absent or stale artifacts remain explicit |
| CI and order | each discovered provider and invocation, whether it runs the gate, and whether order is randomized |
| Mechanical | `pf-unmarked` and any future generated-proof finding, reported by code |
| Structural | `pf-stop-first`, `pf-loose-fixture`, `pf-fat-conftest`, `pf-no-floor`, and applicable `pf-order-unproven` findings |
| Judgement | `pf-unlayered`, `pf-empty-layer`, `pf-unmeasured-surface`, `pf-no-ci`, `pf-untested-entrypoint`, and non-structural order findings |
| Catalog controls | the `controls` block — each catalog control id, its requirement ids with `present`, `missing`, `not-measured`, `refused` or `retired`, and the evidence paths. `present` is candidate evidence, never conformance; the block never changes `ok` or the exit code |

Preserve each finding code, path, severity, evidence and disposition. If no layers are declared,
say so and report the unlayered modules without inferring a taxonomy. If `ops` is absent, include
the explicit not-applicable note for `pf-untested-entrypoint`; if the suite was not run, say that
in the report even when the static surface is conformant. A floor or last-achieved value is reported when the payload or an existing artifact supplies it.

**Done when:** every returned field has an authoritative row or an explicit missing state, every
finding keeps its code and band, and the report distinguishes static evidence from run evidence.

### 3. Hand back control

State that this command wrote nothing and that the suite was not run. For a structural finding,
name `/quenching-align proof` as the command that can converge it. For a judgement finding,
retain its evidence and name the target owner's closing command from `bands.md`. For a missing layer, name `/quenching-components layer-new`; for a missing CI gate,
name the target owner's reviewed CI change.

**Done when:** the report ends with the appropriate owner for each finding.

## Invariants

- An absent floor, artifact, layer, CI definition, or optional operations front stays explicit.
- Findings come from `bands.md` and retain their severity and code.
- The target suite stays unrun, and status says so.
- Status names `/quenching-align proof` for bounded repair and `/quenching-components layer-new` for
  layer creation.
