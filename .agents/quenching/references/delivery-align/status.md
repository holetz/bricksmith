---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*)
---

# /quenching-align status delivery — read the delivery front

The read-only view of a target repository's delivery surface: the
applicability signal, provider-equivalent workflow artifacts, triggers, jobs, stages, setup and
runtime evidence, release reachability and findings.

The delivery finding map is in
[delivery-align/bands.md](.agents/quenching/references/delivery-align/bands.md); the common
front floor is in [front-align/mold.md](.agents/quenching/references/front-align/mold.md).
Resolve `cq` per
[tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Set `TARGET_ROOT` to `$ARGUMENTS`, or `.` when omitted, and run:

```text
delivery_read(verb="status", root="$TARGET_ROOT")
```

Branch on the exit code and the JSON: `status` exits `0` with the whole read model, findings
included (read `ok` and `findings`; only `doctor` exits `1` on findings), and `2` is a refusal. On
exit `2`, preserve the refusal and the affected configuration exactly. On exit `0`, the returned
payload is the complete read model.

## Workflow

### 1. Read the status payload

Re-read the status payload using the invocation above. Branch on its
exit code and preserve its applicability, refusal or findings.

**Done when:** the payload is captured, or the refusal is preserved with its reason.

### 2. Classify and report the front

Report one compact table:

| Band | Evidence |
| --- | --- |
| Applicability | target root, applicable/not-applicable state, signal, provider and artifacts |
| Workflow | path, provider, kind, parse state, triggers, jobs, stages and job provenance |
| Structural | `delivery-trigger-unreachable`, `delivery-stage-unreachable`, `delivery-checkout-missing`, `delivery-setup-missing`, `delivery-runtime-drift`, `delivery-release-unreachable` |
| Judgement | `delivery-provider-policy`, `delivery-environment-policy`, `delivery-publish-scope`, `delivery-permission-policy` |
| Counts | errors, warnings and overall `ok` state |
| Catalog controls | the `controls` block — each catalog control id, its requirement ids with `present`, `missing`, `not-measured`, `refused` or `retired`, and the evidence paths. `present` is candidate evidence, never conformance; the block never changes `ok` or the exit code |

Preserve every finding's code, band, severity, message and path. Distinguish no delivery signal
(`not-applicable`) from an applicable provider whose workflow shape was not measured. For an
actionable mechanical or structural finding, name `/quenching-align delivery`; for a judgement
finding, retain the evidence and name the target owner's closing decision from `delivery-align/bands.md`.

**Done when:** every returned field has an evidence row, every finding keeps its code and band,
and no missing state is presented as healthy.

### 3. Hand back control

State that this command wrote nothing and ran no workflow, test suite, release or deployment.

**Done when:** the report states its read-only boundary and observed exit code.

## Invariants

- Findings retain the delivery route's stable code, band, severity and evidence.
- A missing or unsupported workflow shape stays explicit in the report.
