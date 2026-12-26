# Proof front gate contract

<!-- rules -->

A proof align reads this file to decide measured scope, coverage floors,
failure collection, order evidence, CI parity, run cost and conditional operations-entry-point proof.

## The six gate rules

### 1. Measured surface and floor

The gate declares every source root it measures and associates each coverage floor with that root.
Coverage belongs to its own source root.

`pf-unmeasured-surface` is raised when the suite claims coverage without naming the source root, or
when a tracked product surface is outside the declared measurement without an explicit reason.
`pf-no-floor` is raised when a measured root has no floor or ratchet record.

The floor is a coverage ratchet: a successful gate may raise it to the measured value, and the
contract sets no universal percentage.

### 2. All declared layers run

The gate collects every layer declared by the target and reports a declared layer that has no
collected tests. Conditional layers are omitted with a not-applicable record.

`pf-empty-layer` belongs to the layer contract, and this gate consumes its result.

### 3. Continue past the first failure

The default proof run collects all declared failures needed to repair the suite in one pass. A
first-failure mode may exist as a developer convenience, but it is not the repository gate unless
the target records why it is equivalent to full evidence.

`pf-stop-first` is raised when the authoritative gate uses `--maxfail=1`, an equivalent stop-first
setting, or a wrapper that discards failures after the first one.

### 4. Prove order independence

The suite runs with randomized or otherwise declared test ordering and records the result. The
order check is repeatable and its seed or equivalent is observable in CI output.

`pf-order-unproven` is raised when no order experiment is declared, when the runner's order is
fixed without an independence check, or when the check cannot report its seed/equivalent.

### 5. Carry the gate into CI and the active interface

CI invokes the same proof command and preserves the measured roots, layers, floor and order
settings. When the repository declares an operations front, every active entry point that is part
of the presented interface has a test or a recorded not-applicable reason.

`pf-no-ci` is raised when the proof gate has no CI invocation or when CI invokes a materially
different contract. `pf-untested-entrypoint` is conditional: it is raised only when an operations
front is declared and an active entry point has neither a test nor an explicit not-applicable
record. Without an operations front, the code does not apply.

### 6. The gate is cheap without being narrower

A run costs what it writes and what it runs. The gate declares where its temporary files live, how
many workers it takes, the git configuration it inherits, and the scope of each tier: a task runs a
targeted proof — the file or directory it touched; a close runs the diff's selection inside the
whole gate; and CI and the release run everything. A narrower local scope is the same gate run on less, and the merge still waits for the full CI run.

Those four facts are a declaration because this front grades structure:
`proof.cost` in `.agents/quenching.json` names the temp root (`isolated` or `system`), the worker
count (`auto` or a positive integer) and the `task`, `close` and `ci` commands. A malformed
declaration is a `pf-config-invalid` refusal.

`pf-cost-undeclared` is raised when a target that declares layers leaves the contract whole or in
part undeclared; the message names the missing keys. `pf-temp-shared` is raised when the declared
temp root is `system`, `pf-scope-wide` when the close scope is the CI scope, and `pf-task-wide` when
the task scope is the close scope. All four are judgement: moving a temp root, choosing a scope,
narrowing a task and bounding workers are changes to the target's own runner.

## Finding codes

The gate contract defines these codes:

| Code | Meaning | Severity | Band |
| --- | --- | --- | --- |
| `pf-unmeasured-surface` | A claimed product surface is outside the declared measurement without a reason. | `error` | judgement |
| `pf-no-floor` | A measured source root has no coverage floor or ratchet record. | `error` | structural |
| `pf-stop-first` | The authoritative gate stops after the first failure. | `error` | structural |
| `pf-order-unproven` | Test order independence has not been exercised with observable evidence. | `error` | structural* |
| `pf-no-ci` | CI does not invoke the same proof contract. | `error` | judgement |
| `pf-untested-entrypoint` | An active operations entry point lacks test or not-applicable evidence. | `error` | judgement |
| `pf-cost-undeclared` | A target that declares layers leaves the cost contract whole or in part undeclared. | `error` | judgement |
| `pf-temp-shared` | The declared temp root is the machine's directory, so each run writes the disk. | `error` | judgement |
| `pf-scope-wide` | The close scope equals the CI scope, so every local run pays the whole suite. | `error` | judgement |
| `pf-task-wide` | The task scope equals the close scope, so every task pays the close's selection. | `error` | judgement |
| `pf-coverage-missing` | `proof_write(verb="ratchet")` found no coverage artifact; the target's gate has not produced one. | refusal (exit 2) | refusal |
| `pf-coverage-invalid` | The coverage artifact exists but cannot be read, or is a binary `.coverage` with branch data; `coverage json` is the way out there. | refusal (exit 2) | refusal |
| `pf-coverage-no-measured-root` | The coverage artifact measures none of the declared measured roots. | refusal (exit 2) | refusal |
| `pf-floor-invalid` | The floor file is malformed, or a floor in it is not a finite number. | refusal (exit 2) | refusal |
| `pf-readme-invalid` | The proof README cannot be read as UTF-8 or holds two generated zones; `readme` refuses it (exit 2) and the doctor reports it. | `error` | judgement |
| `pf-floor-regressed` | A measured root's coverage fell below its recorded floor. | `error` | judgement |
| `pf-floor-unmeasured` | A root has a recorded floor but the coverage artifact did not measure it. | `error` | judgement |

`pf-floor-regressed` and `pf-floor-unmeasured` go to the human: lowering a floor or dropping a root
is the owner's decision. The four refusals stop the ratchet before it compares anything;
the closing command is the target's own gate producing a valid artifact or the owner fixing the floor
file. Either blocking finding or any refusal leaves the floor file unwritten, so `--raise` raised nothing.

`pf-untested-entrypoint` applies where the operations-front declaration establishes it, and the
not-applicable record stays visible to the proof README and gate report.

The `pf-order-unproven` band is conditional: `bands.md` makes it structural only when an existing
gate can take a bounded, non-blocking order experiment; otherwise it is judgement and the align
reports the target-owned CI change that would close it. The same file resolves the no-layers-declared rule.

<!-- rationale -->

The gate rules keep a coverage number attached to the code and execution context that produced it.
CI and active-entry-point checks close the local-machine boundary and are conditional where the
target has no such interface. A gate nobody can afford to run stops being evidence, so what a run
writes, how many workers it takes and how wide each tier is are declared, rendered into the
generated README, and reported as judgement, because the runner belongs to the target.
