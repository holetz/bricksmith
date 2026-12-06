---
type: project
title: "Second capability review: pains, staging and the way back"
description: "Second generic capability review, adding requirements derived from observed limitations, a fit verdict per front and proposed epics."
resource: "src/bricksmith/**, template/**, plugins/**"
timestamp: "2026-12-06T15:30:00-03:00"
audience: both
authority: current
---

# Second capability review: pains, staging and the way back

- Date: 2026-12-06
- Method: read-only inspection of a private reference project's code, documentation, configuration
  and Git history. No reference application, test, job, notebook or deployment ran, and no workspace
  was queried.
- Predecessors: the [first review](capability-review.md) (2026-10-13) scoped the core library. An
  intermediate comparison on 2026-12-05 delivered 65 specifications of generic gaps (per-target
  names, deploy review, Genie spaces and dashboards as code, affected selection, a read-only MCP
  server and others). This review starts from that wider baseline.
- Result: the proposed epics below are captured on the specification store under the umbrella
  epic #354, together with the generic part of the reference project's periodic-run epic, which
  extends epic E.

## What this review adds

The earlier reviews asked what the reference has that bricksmith lacks. This one asks three
questions for every front:

1. **Ready capability.** What does the reference do that bricksmith does not do, or does worse?
2. **Pain.** Where does the reference hurt? A guardrail hook, a long manual procedure, a "never do
   X" instruction, an exception list or a repeated fix each marks something the tool should prevent
   by design. A pain counts only with evidence: a file, a commit, a specification or a document.
3. **The way back.** How would an existing project adopt the capability in phases, without
   replacing its own task engine?

The success test for the whole cycle is that a large production project of this kind **fits** in
bricksmith: the same problems are solved, with better capabilities, without being identical.

## Evidence and limits

**Observed** means the reference contains documentation, definitions or tests for a capability; it
does not establish that the capability works in a live workspace. **Partial** means the reference
itself documents a gap. **Proposed** is an independent improvement. **Pain-derived** is new in this
review: a requirement derived from a limitation, workaround or incident the reference records.

Private paths, line numbers, incident dates and the evidence map stay in ignored local notes. This
document contains independently written, generic requirements and no reference code, fixtures,
naming vocabulary, organization identifiers or data, under
[decision 0010](../decisions/0010-behavior-derived-independent-development.md).

Depth was uneven. Agent tooling, dashboards, multiple bundles and execution context were read most
closely. The reference's evidence folders for past specifications, the bodies of its queue and
watcher code, and most of its panel generators were not read. Where a bricksmith state below says
"partial", it comes from the how-to guides and function signatures, with spot checks, not from a
full reading of each module.

## Fit verdict

| Front | Does a project like the reference fit today? | What is missing |
|---|---|---|
| 1. Skills, agents, hooks and MCP servers | Not yet | A skill pack over the public CLI, multi-harness installation, guardrails in the CLI |
| 2. Building dashboards and reports | Not yet | Numbers contract, consumption boundary, fidelity sheet, report-file validators, one check command |
| 3. Multiple bundles in one repository | Not yet | Deployment units, cross-unit contracts, versioned code artifact, stable resource paths |
| 4. Generated YAML and manifest | Yes, superseded by design | Nothing in bricksmith; the cost is on the adopting side |
| 5. Targets and execution context | Yes, with adaptation | Execution slice in the context, per-task slice declaration, protected targets |
| 6. Compute and cost | Not yet | Load sheet, proof ladder, compute policy; the open decision on classic compute |
| 7. Periodic closing orchestration | Yes, with adaptation | Queue proof on a workspace, code-revision policy, readiness watcher, milestones |
| 8. Tests and deploy gate | Yes, with adaptation | CI recipes in the template, a check that the gate is enforced |
| 9. Column registry, naming and taxonomy | Yes, with adaptation | Name suggestion, overrides as declarations, column rename plan |
| 10. Catalog, lineage and documentation | Yes, with adaptation | Publication in CI, pointers from columns to code |
| 11. Knowledge and evidence | Yes, with adaptation | Analysis record with validation levels, test citations |
| 12. Models and monitoring (changes only) | Yes | Chained impact plan, "identical outside the slice" gate |
| 13. Genie spaces | Yes, with adaptation | Rehearsal space, stable benchmark identifiers, adoption of existing resources |
| 14. Developer experience | Not yet | A project doctor |
| 15. Specification and pull-request flow | Yes, with adaptation; part out of scope | Deploy guard, pull-request recipe |
| 16. Staging and validated publication | Not yet (the reference lacks it too) | The whole staged-publication flow |

**Overall: not yet, but close.** The data, model and monitoring core fits. Four things a project of
this size uses daily do not fit yet: several deployment units, load and compute control, the agent
layer and dashboard construction. A fifth, staged publication, is missing on both sides.

## Findings by front

Each front lists what was observed, the pain-derived requirements and the bricksmith state.

### 1. Skills, agents, hooks and MCP servers

- **Observed.** Skills are routers: a short entry file picks a flow, and each flow lives in its own
  file with a "done when" per step. Conductor skills order the work and delegate each rule to the
  skill that owns it. Two project subagents exist: one vets and runs heavy loads from an approved
  load sheet, one condenses a run diagnosis. Several MCP servers expose catalog, data, evidence,
  run and external-repository tools, with a size cap per answer, a usage log and a registration
  check.
- **Pain-derived.** Each of the four project hooks exists because something went wrong:

  | Hook guardrail | What the tool should do instead |
  |---|---|
  | Refuse disallowed compute for agent data work | A compute policy in the execution context, enforced by the launcher |
  | Refuse a branch switch in the shared checkout | A harness concern; the template only wires the rule |
  | Refuse reading whole large files | Small files and ranged machine-readable output; the hook is optional |
  | Refuse a column adjustment that bypasses the registry | Overrides are declarations checked by the registry (front 9) |

  Hook coverage differs between agent harnesses, project agents are kept in two manual copies and
  MCP registration uses four formats. Skills repeat rules and then drift from the standard and the
  tests. Some flows exceed 300 lines of mostly manual steps. The fixed context cost of the agent
  surface was measured and had to be cut.
- **Requirements.** A guardrail that matters lives in the CLI, so it holds for every harness and for
  people; a hook is only a faster message. A skill holds no rule: each step is a public CLI command
  with machine-readable output, and "done" is an exit code. The agent pack has a context budget
  checked by a test, and a load test proves each supported harness lists the expected skills.
- **bricksmith state.** A read-only MCP server with six tools and three read-only agent bundles
  exist. The template ships one short guidance file: no skills, hooks or subagents. The Claude Code
  plugin specification is waiting on two human decisions.

### 2. Building dashboards and reports

- **Observed.** A consumption-layer standard (one schema per panel, views first, materialize only
  when measured, a consumption view is a leaf). A contract test that a dashboard dataset reads only
  the consumption layer and that every reader holds read access to it. A seven-step numbers
  validation protocol. Report files generated from Python with file validators, a fidelity sheet
  linking each requested element to a built one, a composed preview and a versioned artifact.
  A self-contained HTML report builder with a sensitive-column barrier.
- **Pain-derived.**
  - Numbers validation is evidence written by hand: each panel has its own script and result file,
    and no contract links a published measure to a check query.
  - A panel passed every structural check and still showed the wrong visual, because nothing
    compared the result with what was asked.
  - Part of the validation runs only on one operating system; one case reported "approved" without
    validating anything.
  - The preview is slow and fragile under parallel use.
  - Design rules only warn.
  - Publishing still has manual steps and state outside the deploy.
  - Dashboards exist only in the production target, and an immutable folder property had to be
    pinned after an incident.
  - A renamed view kept reading the old table without an error.
- **Requirements.** A **numbers contract**: each published measure declares its check query at the
  source, a tolerance and the periods; the comparison pins both ends to table versions, stores
  versioned evidence and can gate publication. A **consumption boundary**: the project declares
  which scopes a dashboard, Genie space or semantic model may read, checked offline, including a
  ban on joins and aggregation in the dataset. A **fidelity sheet** for any panel kind. Every
  validator answers passed, failed or **not verified with the reason**, and "not verified" is never
  read as passed. One `panel check` command runs every applicable validator. Report-file
  **validation** (schema, unique references, fields exist in the model, parity between two files) is
  separate from report **generation**, which is tied to a house style and stays out.
- **bricksmith state.** Dashboards in Python with field checks, report publishing with versioned
  artifacts and a refresh task are covered. Everything in the requirements above is absent.

### 3. Multiple bundles in one repository

- **Observed.** The reference moved from one bundle to one bundle per catalog plus one for
  orchestration, each with its own state and pipeline. The reason was blast radius, not speed: one
  merge produced a plan with everything, one approval covered everything and one failure blocked
  everyone. Resources are assigned to a bundle by rule (a job goes where most of its tasks live),
  with "one owner per resource" under test. State moved by unbind and bind, with no resource
  recreated.
- **Pain-derived.**
  - Only resources were isolated, not code: the shared code tree is synchronized into every root,
    so a merge in shared code triggers every pipeline, and a window of mixed versions between roots
    was accepted as a risk.
  - Bundles cannot reference each other. Jobs were moved by hand to sit beside their caller, and a
    remote resource identifier ended up fixed in the generator.
  - Resources with an immutable folder stayed in the retired bundle's folder.
  - Protections and scripts tied to the single bundle broke one after another after the migration.
  - "The bundle root" became ambiguous for tools, editors and notebooks.
- **Requirements.** **Deployment units**, opt-in: a project declares units, each one a bundle root
  with its own state, and a unit's plan never lists another unit's resource. Ownership is
  deterministic, with a declared and justified override. An edge that crosses units needs a
  contract (start the other job, a table trigger, or an acknowledged external input), resolved by
  name at deploy time, and deploy order between units follows those contracts. Code travels as a
  **versioned artifact** each unit pins, and affected selection names the units a diff reaches, so
  a unit redeploys only when its resources or the code its tasks import change. Paths of resources
  with immutable identity are declared and stable, independent of the unit name. The project root
  stays unique; the unit is a parameter, never a working directory.
- **bricksmith state.** One bundle per project. Job contracts across jobs already exist and are the
  natural base for cross-unit contracts. Code already ships as a wheel.

### 4. Generated YAML and manifest

- **Observed.** One offline generator writes a task manifest, job and schema files and the bundle
  roots; a pull-request check regenerates and requires an empty diff.
- **Pain-derived.** Hundreds of generated files are committed and the manifest changes in most
  merges. A new task needs two generator passes. The manifest once carried the names of whichever
  target the machine had selected. Code under a helper folder is not scanned, which silently drops
  edges. A resource declared at the top level leaked between targets and duplicated production
  resources. The manifest hash changes with any task, which evicted queue workers mid-run.
- **bricksmith state.** Superseded by design: discovery is static, nothing generated is committed
  and names resolve per target in the plan
  ([decisions 0002](../decisions/0002-native-python-bundle-resources.md) and
  [0024](../decisions/0024-class-based-tasks.md)). Two requirements remain: prove that a read made
  in a helper module imported by a task is either in the graph or reported as not inferred, and fail
  validation when a development target can see a production resource.

### 5. Targets and execution context

- **Observed.** A frozen execution context per process. In development, reads resolve through a
  chain (a variant sandbox, then the work-item sandbox, then production) and writes always land on
  the first level. A **slice by business partition** runs development on a small subset by default:
  reads are filtered, writes are narrowed and the scope is recorded on the table. A single write
  lock refuses production unless explicitly requested, refuses it with a slice and refuses it when
  the request comes from an agent. Sandboxes expire according to the work item's phase.
- **Pain-derived.** The slice made development fast but grew an exception list (tasks that combine
  partitions, cases that read everything, model training that proves the plumbing and not the
  coefficients). An empty slice once meant "everything" and started a full run. "Production only
  from the pipeline" was a rule without a local lock: the branch guard was inert and production was
  the default target of a helper, and a manual guard failed twice. The read chain caches existence
  without invalidation.
- **Requirements.** An **execution slice** in the context: the project declares the dimension and
  the owning column per table; the default per target is small; an empty slice is an error and
  "everything" is an explicit value. Each task **declares** how it behaves under a slice
  (sliceable, combines partitions, not applicable), the plan shows it, and a result produced under
  a slice is marked not representative when the declaration says so. **Protected targets**: writes
  and deploys need an authorized origin declared in the project, no protected target is ever a
  default, and the refusal comes from the library for people and agents alike.
- **bricksmith state.** Per-target names with an ordered read fallback resolved in the plan,
  segment reruns with a partial-period ledger, and owner-tagged sandboxes with expiry exist. The
  slice as a context default, the per-task declaration and protected targets are absent.

### 6. Compute and cost

- **Observed.** A **load sheet** before any heavy run: per task, the periods asked, fresh and to
  build, one command, the compute, an estimate from the median of recent runs, a ceiling and a
  verdict (run, reduce, do not run). A period is fresh only if its last successful write covers the
  slice, used the current task code and no direct input was rewritten since. A launcher that
  previews, prints the cost and turns the ceiling into a timeout. A proof gate: plan proof, then a
  small-slice proof, then the load. Compute calibration from history. Cost attribution with an
  owner cascade.
- **Pain-derived.** About a third of the ad-hoc runs of one month failed or were cancelled, and many
  would have been caught by a small proof. The compute rule is enforced by a pattern-matching hook
  with five exceptions that fails open. A task looped for most of a day on the same out-of-memory
  error. Serverless scaled far beyond the gain. A budget policy had to be dropped because the
  run-as identity lacked permission on it and every deploy failed.
- **Requirements.** The load sheet is an output of `run plan`, with freshness that accounts for
  code revision and rewritten inputs, measured estimates and a verdict; `run apply` enforces the
  ceiling. A **proof ladder** is required before a paid load, or a waiver with a reason stored on
  the run. A compute policy per target and origin. Retry classifies the error: out of memory does
  not repeat on the same profile. A cost ceiling per run. The deploy plan checks that each job's
  run-as identity can use the declared budget policy.
- **bricksmith state.** Skipping periods that already hold rows, declared-size budgets, per-task
  Spark metrics, median durations for scheduling and a costs screen exist. The load sheet, the
  ladder, the policy and error-aware retry are absent. Compute is serverless only.

### 7. Periodic closing orchestration

- **Observed.** A watcher measures source readiness on a schedule, records state, notifies once per
  event and never starts a job. A person starts each stage and declares a milestone in an
  append-only table. Opening freezes the plan. Workers claim tasks under a lease; a task reclaimed
  repeatedly becomes suspect and runs alone once. A failure blocks dependents without stopping the
  queue, and the same call adopts the queue and reopens only failures. A source rewritten after
  closing yields a command for the rewritten partitions only. A deploy during the run is adopted
  when the frozen work still fits the new plan.
- **Pain-derived.** A reclaim race killed live workers and one run took most of a day. A merge
  during a closing evicted every new worker. Automatic start was tried and withdrawn because the
  blast radius was too large to run unattended. Some stages were never exercised. Task code is not
  pinned: tasks started after a deploy run the new code.
- **Requirements.** The queue records the **code revision** it opened with, and a worker on another
  revision follows a declared policy: refuse, adopt if compatible, or **pin** (run the artifact of
  the opening revision). A **readiness watcher** as a scheduled task with persisted state, one
  notice per transition and a start mode that defaults to "notify". A milestone ledger. Input
  fingerprints taken at opening, so a later rewrite lists the minimal rerun. Reopening only failed
  and blocked tasks, and a suspect state with an attempt budget.
- **bricksmith state.** A durable queue with leases and a frozen plan exists but is not yet proven
  on a workspace; failed is terminal and there is no revision policy. Readiness is evaluated on
  demand only. The generic core applies to any orchestrated periodic closing; sources, stages and
  calendars are project content.

### 8. Tests and deploy gate

- **Observed.** A pull-request validation in seven steps, an affected-tests selector that falls back
  to the whole suite, a nightly run with a coverage ratchet and a suite-time budget, a rename gate
  and a plan diff that highlights deletes and recreations.
- **Pain-derived.** The affected map is maintained by hand. The pull-request gate existed but was
  not enforced by the hosting provider. The documentation of what the deploy runs diverged from the
  pipeline file.
- **Requirements.** CI recipes in the template for pull request, nightly and deploy, and a
  `ci doctor` that asks the provider whether the gate is actually required. A missing baseline is
  "not verified", never "passed".
- **bricksmith state.** Affected selection is derived from the graph and imports, and the plan and
  rename guards exist. The template ships no CI; that is an open specification.

### 9. Column registry, naming and taxonomy

- **Observed.** A central registry, provenance stamps on descriptions (form reviewed, and checked
  against the code), a single classifier for column overrides read by a hook and a lint, an
  assisted naming flow, a taxonomy kept as data and a bulk rename translator with a clone rehearsal
  and a recorded restore version.
- **Pain-derived.** Without an enforced gate the naming debt returned within weeks. Hundreds of
  overrides needed a human decision each. The name analyzer produced hundreds of warnings for a
  handful of real findings, and names were rejected only after the code was written. Exception
  ceilings multiplied. A bulk change proposed a destination for over a thousand declarations before
  a person stopped it. A column rename is not a deploy and needs a maintenance window.
- **Requirements.** `registry suggest` answers before code exists: existing candidates by name and
  by description similarity, and the decision to reuse or create. An override is a **declaration in
  the registry** with reason, author and expiry. A bulk change is a plan approved per rule, with a
  sample and a count. A **column rename plan** orders the operations per table, rehearses on a
  clone, records the restore version and updates code and documentation. A rule enters a preset
  only with measured precision.
- **bricksmith state.** Registry, checks over the graph, an opt-in preset, a ratchet, dated
  exemptions, a rename guard and table relocation exist. Suggestion, override declarations,
  provenance and the column rename plan are absent.

### 10. Catalog, lineage and documentation

- **Observed.** A generated catalog with per-table pages, pointers from a column to the task, file
  and line that produce it, and an append-only memory of confirmed discoveries.
- **Pain-derived.** Regeneration needs a live cluster, takes over twenty minutes for the full
  refresh and is not part of CI, so the snapshot can lag the code. Storing it as file-by-file
  commits once stalled repository maintenance.
- **Requirements.** The project's own catalog is generated in CI on every merge, offline. Live
  metadata is a separate, incremental layer. Columns point to their code location.
- **bricksmith state.** The offline catalog and the HTML lineage diagram exist; pointers and a
  publication recipe do not.

### 11. Knowledge and evidence

- **Observed.** An analysis-dossier standard with a lifecycle and **four validation levels**, each
  with the minimum needed to assert a result. Official documents with audience profiles, stable
  rule identifiers and examples proven by a named test. A map of twelve information-quality
  dimensions to the mechanism that evidences each one, with declared gaps.
- **Requirements.** An analysis record with type, state, data provenance and validation level. A
  test citation as evidence of an example. Two measures the reference lists as gaps: the deviation
  between a table's first published value and its revision, and a declared deadline per delivery
  with a record of delay and cause.
- **bricksmith state.** Versioned documents with code citations and an information-quality screen
  exist.

### 12. Models and monitoring (changes only)

- **Observed.** Propagating one model change to every model and simulation that reads it, with a
  gate after each stage: identical to a snapshot, or different only inside the expected slice and
  identical outside. Resuming a chain from a point. Cost measured per cycle.
- **Pain-derived.** A period overwrite replaces only the dates of the run, so a shortened window or
  a removed sample leaves rows of an earlier generation that must be cleaned before the load.
- **Requirements.** A chained impact plan with gates. An "identical outside the slice" comparison
  mode, by hash for large tables. The plan lists periods that will stop existing and proposes their
  removal as an explicit, authorized step.
- **bricksmith state.** Model uses, alias impact, comparison and regression gates exist. Monitoring
  is ahead of the reference.

### 13. Genie spaces

- **Pain-derived.** The benchmark evaluates only the published space, so a candidate must be
  published to be tested. Benchmark questions have no stable identifier. Usage collection is run by
  a person because no service identity exists.
- **Requirements.** A **rehearsal space** per branch or target, benchmarked and compared before the
  real one changes. A stable identifier per benchmark question. Adoption of an existing remote
  resource in the deploy plan instead of creating a duplicate.
- **bricksmith state.** Spaces as code, preflight, a quality gate and persisted usage are covered.

### 14. Developer experience

- **Observed.** A resumable, no-administrator bootstrap for two operating systems with stable
  support codes. A worktree initializer that gives each tree its own environment and verifies the
  editable install points at that tree. Retired environment variable names are errors.
- **Pain-derived.** The bootstrap needed dozens of fixes. A shared virtual environment produced
  false green results.
- **Requirements.** A `doctor` command that checks each prerequisite with a stable code and
  **diagnoses and instructs, never installs**, including an editable install that points at another
  tree. Unknown or retired keys in the environment file are errors with the suggested replacement.
- **bricksmith state.** Absent for projects.

### 15. Specification and pull-request flow

- **Pain-derived.** A stale branch nearly redeployed hundreds of outdated files over what another
  session had published, and two concurrent deploys collided on the deployment lock.
- **Requirements.** A **deploy guard** for protected targets: clean tree, head level with the
  target's declared branch, a saved and fresh plan, a remote marker of the deployed revision and a
  refusal to move it backwards.
- **Out of scope.** Shared stash, over-orchestration and specification-CLI ergonomics belong to the
  specification tool, not to bricksmith.

### 16. Staging and validated publication

Requested during the review. Today a load writes straight to production: a problem at the source
is noticed only in production, and the wrong data stays visible until it is fixed.

- **Requirements.**
  1. **Staged run.** The same processing writes to a staging location out of consumers' sight, and
     later tasks of the run read from staging.
  2. **Publication gate.** Declared per table or group: quality checks, the stability light and the
     numbers contract, with "not verified" distinct from "passed".
  3. **Publish plan.** A group of tables publishes together or not at all. The previous version of
     every destination is recorded first, and a swap that fails midway undoes the ones already
     made. Atomicity across tables depends on the platform; the contract is "all or back", proven
     with an injected failure.
  4. **Hold and notify.** A run that fails the gate ends in a held state, production keeps the
     previous data, and a notice says what was held and why. Releasing needs a named person and a
     reason.
  5. **Rollback in minutes.** One command restores the whole group to the recorded versions, and
     publication first checks that table history is retained long enough.
- **bricksmith state.** The pieces exist separately: per-target names with read fallback, quality
  checks and regression gates, the stability light, restore by table version, notices. The flow
  does not.

### The bridge for the way back

bricksmith sees only projects written with its own task classes. A production project with its own
engine will not replace it. A **neutral project description** closes that gap: a versioned document
(tasks, outputs, edges, jobs, columns, durations) that any framework can export, accepted by
affected selection, the load sheet, deployment units, the catalog, the MCP server, the watcher and
staged publication in place of static discovery. The portal's neutral execution trace is the
precedent.

## Proposed epics and slices

Captured on the specification store: umbrella #354, epics N #355, B #359, H #365, I #371, A #378,
D #385, F #393, C #402, G #409 and E #415, each slice a member spec with the label used below. Every
slice is a vertical delivery: a public contract, a synthetic example, tests and a guide.

### Order and dependencies

| Order | Epic | Depends on |
|---|---|---|
| 1 | N. Neutral project description | — |
| 1 | B. Execution scope and protected targets | — |
| 2 | A. Staged publication | B |
| 2 | D. Load vetting and compute policy | B; the classic-compute decision for D4 |
| 2 | F. Consumption contracts | B for target-aware panels |
| 3 | C. Deployment units | B |
| 3 | G. Agent pack | Commands from A, B and D; plugin decisions |
| 4 | E. Periodic runs on the durable queue | A for the publish milestone, C for pinned code; classic compute for wave 5 |
| 1 | H. Registry workflow | — |
| 1 | I. Project delivery kit | — |

### N. Neutral project description

| Slice | Delivers | Acceptance |
|---|---|---|
| N1 | Versioned schema of the description, with export from a bricksmith project | Export then import yields the same graph; an unknown version is refused |
| N2 | Affected selection, catalog and MCP server accept a description | The three run on a description with no task module present |
| N3 | Durations and run history in the description feed estimates | The load sheet of D1 works from a description |

### B. Execution scope and protected targets

| Slice | Delivers | Acceptance |
|---|---|---|
| B1 | Execution slice in the context: declared dimension, owning column per table, default per target | Reads are filtered and writes narrowed; an empty slice fails; the scope is recorded on the table |
| B2 | Per-task slice declaration, shown in the plan | An undeclared task fails validation in a project that has a slice; a "combines partitions" task reads everything |
| B3 | Protected targets with authorized origins | A write or deploy from an unauthorized origin is refused by the library; no protected target is a default |
| B4 | Deploy guard | A stale head, a dirty tree, a stale plan or a backward move is refused; the deployed revision is readable |
| B5 | Work-item and variant placeholders; the plan shows the level each input is read from | A three-level chain resolves in the plan without a remote call |

### A. Staged publication

| Slice | Delivers | Acceptance |
|---|---|---|
| A1 | Staged run | After a staged run no production table version changed; downstream tasks read staging |
| A2 | Publication gate | A failing check holds the run; an unverified check is reported as such |
| A3 | Publish plan with recorded versions and undo | An injected failure in the middle leaves every destination at its previous version |
| A4 | Held state, notice and release | A held run publishes only after a release with person and reason; a discard removes staging |
| A5 | Group rollback | One command restores a published group; publication refuses when history retention is too short |
| A6 | Workspace proof | The whole flow on the free profile, with cleanup |

### D. Load vetting and compute policy

| Slice | Delivers | Acceptance |
|---|---|---|
| D1 | Load sheet from `run plan` | A period is stale when task code changed or an input was rewritten; a period with no history is built |
| D2 | Proof ladder | A paid load without plan proof and small-slice proof is refused, or carries the waiver reason |
| D3 | Compute policy per target and origin | A disallowed compute is refused by the launcher for any caller |
| D4 | Submit launcher with named compute profiles | Preview by default; the ceiling becomes the timeout; a second active run of the same target is refused |
| D5 | Error-aware retry and cost ceiling | An out-of-memory failure does not repeat on the same profile |
| D6 | Calibration proposal from metrics | The output is a reviewable proposal and edits nothing |
| D7 | Budget-policy permission check in the deploy plan | A run-as identity without use of the policy fails the plan, not the deploy |

### F. Consumption contracts

| Slice | Delivers | Acceptance |
|---|---|---|
| F1 | Consumption boundary | A dataset reading outside the declared scopes, or joining, fails offline |
| F2 | Numbers contract | A measure outside tolerance fails; evidence names the table versions compared |
| F3 | Fidelity sheet | An unmapped requested element, or an unrequested built one, fails |
| F4 | Report-file validators with three-state verdicts | A validator that cannot run on the current system reports "not verified" |
| F5 | `panel check` | One machine-readable report covers every applicable validator |
| F6 | Dashboards in non-production targets; rename guard covers views and their consumers | A renamed view with a declared consumer fails the plan |
| F7 | Genie rehearsal space and stable benchmark identifiers | A candidate is benchmarked before the published space changes |
| F8 | Self-contained HTML report builder | A column classified sensitive is refused without a recorded decision |

### C. Deployment units

| Slice | Delivers | Acceptance |
|---|---|---|
| C1 | Declared units and deterministic ownership | Every resource has exactly one owner; one unit's plan lists no other unit's resource |
| C2 | Cross-unit contracts and deploy order | An uncontracted cross-unit edge fails validation; no remote identifier appears in project files |
| C3 | Versioned code artifact and affected units | A change in one unit's task code selects only the units that import it |
| C4 | Stable paths for immutable-identity resources; adoption of existing resources | Renaming a unit recreates nothing |
| C5 | Unit migration plan by unbind and bind | A split of one unit into two reports zero recreations in preview |
| C6 | Workspace proof | Two units deploy, run across the boundary and are destroyed |

### G. Agent pack

| Slice | Delivers | Acceptance |
|---|---|---|
| G1 | Authoring rules and a router skill pack over the public CLI | Every step names a registered command; a lint enforces the size budget |
| G2 | `agents install` for the supported harnesses, preview by default | Each harness lists the expected skills and tools in a load test |
| G3 | Guardrail inventory | Each shipped hook maps to a CLI refusal that holds without the hook |
| G4 | Context budget | A test fails when the tool catalog or a flow exceeds its budget |
| G5 | MCP additions: profile, compare, export to a volume, evidence lookup, usage log | Export never overwrites; every tool honors the execution slice |

### E. Periodic runs on the durable queue

This epic also carries the generic part of the reference project's periodic-run epic: a monthly
run on its queue took eight rounds and about four times the simulated cost, because failures
detectable from metadata surfaced only in workers, a timed-out attempt kept writing beside its
retry, outside work could not be recorded, and close to 40% of worker hours ran no task.

| Slice | Delivers | Acceptance |
|---|---|---|
| E1 | Preflight when a queue opens: declared schemas and external connections | A divergent schema refuses the open before any worker starts; only metadata is read |
| E2 | Single writer after a timeout; measured ceiling with minimum samples and escalation | A task ignoring cancellation never has two attempts in one process |
| E3 | Outside resolution with a history proof; reopen a task with its finished descendants | A task marked done outside lets the queue finish by adoption |
| E4 | Deterministic failures fail once; suspect state; reaper of dead claims and run records | A listed error fails with attempt 1; a task reclaimed twice runs alone once |
| E5 | Queue proof on a Unity Catalog table and a SQL warehouse | The remote proof passes on the free profile and cleans up |
| E6 | Code-revision policy: refuse, adopt if compatible, pin | Under "pin", a deploy during the run does not change the code the queue runs |
| E7 | Readiness watcher | One notice per transition; the default mode never starts a job |
| E8 | Milestone ledger | A stage refuses to open without its declared milestone |
| E9 | Input fingerprints and minimal rerun | A source rewritten after the run lists only its dependents |
| E10 | Dispatch simulator with failure outcomes and worker startup | A recorded run is reproduced within the stated tolerance |
| E11 | Elastic worker launcher under a cost-per-hour ceiling | Quick tasks start no extra worker; holds cover only imminent capacity and expire |
| E12 | Worker startup by phase | Medians and 90th percentiles per class reproduce from the run log |
| E13 | Multi-node class for exclusive tasks | A routed task runs on it; other classes render unchanged |
| E14 | Accelerated-engine routing by measurement | Routing is proposed only when the duration ratio beats the cost ratio |

### H. Registry workflow

| Slice | Delivers | Acceptance |
|---|---|---|
| H1 | `registry suggest` | An existing equivalent is returned before a new name is accepted |
| H2 | Overrides as declarations, with classification | A code-level override without a declaration fails; an expired one fails |
| H3 | Description provenance | The "verified" stamp falls when the cited code changes |
| H4 | Column rename plan | A clone rehearsal passes before apply; the restore version is recorded |
| H5 | Debt report | Exemptions by rule, age and expiry; a ceiling per rule only decreases |

### I. Project delivery kit

| Slice | Delivers | Acceptance |
|---|---|---|
| I1 | `doctor` | Each failed prerequisite has a stable code and an instruction; nothing is installed |
| I2 | CI recipes for pull request, nightly and deploy | A rendered project passes its own recipe |
| I3 | `ci doctor` | An unenforced gate is reported |
| I4 | Catalog publication in CI with code pointers | The published catalog matches the merged revision |
| I5 | Analysis record and test citations | A cited test that no longer exists fails the check |
| I6 | Information-quality measures | First-published against revised value per table; deadline and delay per delivery |

## Adoption without replacing an engine

An existing project adopts in phases, each through its own review and deploy pipeline:

1. **Read-only, beside the engine.** Export the neutral description; use affected selection, the
   offline catalog, the MCP server, the doctor and the validators. Nothing writes.
2. **Guards.** The deploy guard, protected targets, the compute policy and the proof ladder. They
   only refuse.
3. **Staging.** Staged publication for one pilot group outside the critical calendar, then layer by
   layer.
4. **Slice and closing.** Per-task slice declarations, the watcher, milestones and the revision
   policy.
5. **Structure.** Stop committing generated files, then deployment units with a versioned code
   artifact.

The task engine, naming vocabulary, business rules, report generators and house style do not move
in either direction.

## Open decisions

1. Are deployment units a first-class, opt-in capability?
2. Is each unit's minimal bundle root file static and rendered only by the template, keeping
   [decision 0002](../decisions/0002-native-python-bundle-resources.md)?
3. Do skills ship as a plugin, as project files, or both? This depends on the two open plugin
   decisions.
4. Do dashboard skills enter the pack, limited to the generic ones?
5. Do report-file validators enter the library as an optional extra, partly reversing the earlier
   decision to leave report-as-code out?
6. May the MCP server write proposal files in the working tree, or does read-only stay a contract?
7. Is per-job classic compute accepted? The compute policy and the launcher depend on it.
8. Is the neutral project description a public, versioned contract?
9. How is a publication group declared: per job, per schema or freely?
10. Does the readiness watcher ever start a run on its own?
11. Is a specification workflow an option of the template?
12. Are a notebook kernel and editor settings part of the template?

This review assumed: yes, opt-in (1); static (2); plugin for skills and CLI for guardrails (3);
generic only (4); validation only (5); read-only for now (6); accepted (7); yes (8); freely, with
"all outputs of the run" as default (9); notify by default (10); an option, not a default (11);
optional and last (12).
