---
type: project
title: "Release readiness: coverage matrix"
description: "Dated coverage matrix of the library, template and plugin artifacts and of the free and corporate workspace capabilities, with what was not run."
resource: "scripts/verify_dist.py"
timestamp: "2026-12-06T00:10:00-03:00"
audience: both
authority: current
---

# Release readiness: coverage matrix

- Date: 2026-12-06 (spec 23, slice BS-17, epic 5; unblocked by epic 279)
- Scope: what is proved, partly proved, unsupported or **not run** for the first release. This
  page records evidence only. It is **not a release approval**: publishing, repository visibility
  and the human-gated surfaces stay separate decisions.
- Environment of the runs on this page: Linux 7.0 x86_64, Python 3.12.11 (`uv run`), commit
  `bcb22917` of `main`. Workspace host, profile and identity are intentionally not recorded.

The 2026-10-14 pause on this slice was lifted by the human in epic 279 (`## Design`,
2026-12-05). Older evidence pages keep their own dates; a historical pass is not a rerun, and
the rows below cite the page and date each claim comes from.

## Artifact coverage

| Artifact | Proof | State | Source and date |
|---|---|---|---|
| Library wheel | clean-environment install, import of every module with no heavy extra present, `bricksmith context show` | passed | `python3 scripts/verify_dist.py`, run 2026-12-06 (below) |
| Library sdist | same, from the source archive | passed | same run |
| JVM feature kernel in both archives | `--require-kernel` | not run | the kernel JAR was not built in this run; CI builds it first with `scripts/build_kernel.py` |
| Template: static render and offline tests | four answer combinations rendered twice, byte-identical | passed (historical) | [template-copier](template-copier.md), 2026-12-05 |
| Template: `copier update` clean merge | task edit and `.env` survive, template change arrives | passed (historical) | [template-copier](template-copier.md), 2026-12-05 |
| Template: `copier update` conflicts | not exercised | not run | [template-copier](template-copier.md) |
| Template: install the built wheel into a rendered project and plan offline | `uv run pytest tests/contract/test_template_install.py -q` | passed | [template-copier](template-copier.md), 2026-12-11 |
| Template: deploy and run a rendered project | `BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_template_deploy.py -q` | not run (the Free workspace's organization was not active and refused job creation) | [template-copier](template-copier.md), 2026-12-11 |
| Agent bundles (`plugins/bricksmith-omnigent`, three read-only bundles) | contract tests pin the grants against the CLI parser: `uv run pytest tests/contract/test_omnigent_agents.py tests/contract/test_dist.py -q` | passed (70 passed, 2026-12-06) | offline only |
| Agent bundles run by an agent harness | no session was driven | not run | human-gated (epic 6) |
| Claude Code plugin manifest, load and behavior | no Claude Code plugin manifest is shipped in this repository; nothing was loaded or exercised | not run | human-gated (epic 6) |

### `scripts/verify_dist.py` (unchanged)

Command: `python3 scripts/verify_dist.py` (builds both archives into a temporary directory,
installs each alone into a fresh `uv venv`, probes with `python -I`).
Exit: 0. Output, in short:

- `bricksmith-0.0.0-py3-none-any.whl: 335 modules imported`, then `bricksmith context show`
  printed the default context (`environment: free`, every other field unset).
- `bricksmith-0.0.0.tar.gz: 335 modules imported`, same context output.
- Heavy integrations (`databricks`, `pyspark`, `mlflow`, `sklearn`) were absent in both
  environments and none was loaded by importing the package.

Version `0.0.0` is the pre-release version; no `0.1.0` artifact exists.

### Repository gate

`scripts/verify_repo.sh` on this commit's tree, 2026-12-06: exit 0, 6045 passed, 116 skipped.
The skips include the local Spark parity tests (no local Spark session) and, in that run, the
copier render and update tests (`copier` was not installed then; it is now in the development
dependency group, so the gate runs them). The Spark proofs did not run in the gate; the copier
proof is the one in [template-copier](template-copier.md).

## Workspace capability matrix

Stages follow [BS-00](bs-00-free.md): configured, authenticated, compute-tested, resources-tested,
deployment-tested. Every remote proof listed ran on the explicitly selected **Free** profile.

| Capability | Free workspace | Corporate workspace | Evidence |
|---|---|---|---|
| Configuration, authentication, serverless compute, schema and volume lifecycle, bundle deploy/run/destroy (BS-00) | passed, 4 passed, 2026-10-13 | not run | [bs-00-free](bs-00-free.md) |
| Storage writes (BS-04), schema evolution (BS-05), native jobs (BS-06), quality (BS-08) | passed, 2026-10-13 | not run | [bs-04](bs-04-free.md), [bs-05](bs-05-free.md), [bs-06](bs-06-free.md), [bs-08](bs-08-free.md) |
| Workspace volumes and bounded I/O (BS-09) | passed; PostgreSQL proof ran in local Docker, 2026-10-13 | not run | [bs-09](bs-09-free.md) |
| Experiments (BS-10), model datasets (BS-11) | passed, 2026-10-14 | not run | [bs-10](bs-10-free.md), [bs-11](bs-11-free.md) |
| Model training and tracking record (BS-12, first half) | passed (training and metadata assertions) | not run | [bs-12-free](bs-12-free.md) |
| **Unity Catalog model registration, aliases, fresh-process load, promotion, rollback, retirement (BS-12)** | **not supported on Free**: the workspace refuses to create a model version from a run; recorded as unproven | **not run** | [bs-12-free](bs-12-free.md) closure, 2026-12-05; [model-flow-free](model-flow-free.md) |
| Monitoring metrics and alerts (BS-13), operations (BS-14), governance (BS-15) | passed, 2026-10-14 | not run | [bs-13](bs-13-free.md), [bs-14](bs-14-free.md), [bs-15](bs-15-free.md) |
| Feature engineering, feature store, data stability | passed, 2026-11-23 | not run | [features](features-free.md), [feature-store](feature-store-free.md), [stability](stability-free.md) |
| Model stages, evaluation, credit checks, report, end-to-end flow | passed on Free up to registration, 2026-11-23/24 | not run | [stages](model-stages-free.md), [evaluation](model-evaluation-free.md), [credit](model-credit-free.md), [report](model-report-free.md), [flow](model-flow-free.md) |
| Deployed monitoring app | passed, 2026-11-29 | not run | [monitoring-app](monitoring-app-free.md) |
| Class-based tasks, project portal, bundle plan and apply | passed, 2026-12-05 | not run | [class-based-tasks](class-based-tasks-free.md), [portal](portal-free.md), [bundle-plan](bundle-plan-free.md) |
| Classic compute, concurrency above 2 | not applicable on Free; sequential runs only | not run | [bs-00-free](bs-00-free.md) |

No remote run was made for this page: the capability rows quote the dated pages above and none
of them is claimed as a rerun on 2026-12-06.

## Not run

- **Unattended CI authentication** (OAuth machine credentials) and the CI remote workflows:
  spec 7 task 1.6 stays **not run** until unattended CI authentication exists (spec 28). No
  remote CI result is claimed.
- **Corporate workspace**: no capability was run there; it is optional supplementary proof only
  for what Free cannot do (model registration), and none was made.
- **Unity Catalog model registration on Free**: not supported (see the matrix); the lifecycle
  tasks that depend on it are unproven.
- **JVM kernel packaging check** (`--require-kernel`) and a **0.1.0 release artifact**.
- **Template**: conflict handling on update, install from a release wheel, deploy of a rendered
  project.
- **Claude Code plugin** manifest, load and behavior, and agent-harness runs of the omnigent
  bundles: human-gated surfaces (epic 6), not exercised.
- **Full-history private-denylist scan**: not executed for this page; it remains the gate of any
  publication or visibility change.
- **Release approval**: none implied.
