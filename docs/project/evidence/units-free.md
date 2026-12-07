---
type: project
title: "Deployment units evidence: free environment"
description: "Remote test evidence for deploying, running across a contract, migrating and pinning deployment units (spec 408, epic 402) on the free Databricks environment."
resource: "tests/remote/test_units.py"
timestamp: "2026-12-07T11:45:00-03:00"
audience: both
authority: current
---

# Deployment units evidence: free environment

- Date: 2026-12-07
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Databricks CLI 1.22.1, Python 3.12, current `databricks-sdk` and `databricks-bundles` of the lockfile
- System under test: the shipped commands, `bundle units`, `bundle plan --unit --save`, `bundle apply --apply` and
  `bundle units migrate [--apply]`, driven through `bricksmith.cli.main` on `--env free`, plus the Databricks CLI
  (`bundle run`, `bundle destroy`) as a subprocess. The project is synthetic and written at test time: two units
  (`ingest`, `serve`) with static unit-root `databricks.yml` files, one task each, a job each and a `run_job`
  contract from `serve`'s job to `ingest`'s. The two schemas are test-owned and removed afterwards.

## Commands and results

| Proof | Command | Result |
|---|---|---|
| Whole module | `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free uv run pytest tests/remote/test_units.py -rs` | 2 passed, 1 skipped (unproven, see below); each scenario 160 to 190 s |

## Scenario states

| # | Scenario | State | Note |
|---|---|---|---|
| 1 | Two units, a `run_job` contract, a run across the boundary, destroy | passed | `bundle units` shows deploy order `ingest, serve`; `ingest`'s plan lists `jobs.load` and no `serve` resource, `serve`'s plan lists `jobs.report` and no `ingest` resource; both units applied in order; the `serve` job run succeeds and starts exactly one successful run of the `ingest` job, whose table the `serve` task reads. Both units destroyed; no job and no schema left |
| 1 | `${workspace.file_path}` under an upward `sync.paths` (unpinned units) | passed | tasks of both jobs found `bricksmith.toml` and the task folders through the synced project root |
| 2 | Migrate a job between units by unbind and bind | passed | preview: one move (`jobs.load`, `ingest` to `serve`), steps `unbind`, `bind`, `recreations: 0`, workspace unchanged; `--apply`: `unbound`, `bound`; both units deployed with no destructive change; the remote job id is the one it had before the migration |
| 3 | Unit pinned to a versioned artifact in a volume | proven in part, run unproven | `bundle units` shows each pin; both units deploy; the deployed job passes `--project package:<name>` and no workspace file path. The run was refused by serverless: `Library installation failed ... The library file does not exist or the user does not have permission to read the library file` for the pinned volume wheel, although the volume held both wheels (size read back). Whether the installed package is a directory the runner resolves is therefore **not proven** live |

## Defects found

- `bundle units migrate --apply` failed at its first step: it passed `--auto-approve` to
  `databricks bundle deployment unbind`, which the CLI (1.22.1) rejects as an unknown flag (only `bind` takes it).
  The merged unit tests had encoded the same assumption through a fake CLI. Fixed in this spec (task 3.1): the
  flag goes to `bind` only, and the unit expectations follow the real CLI.

## Platform findings

- `databricks bundle deployment unbind` and `bind` work for jobs on Free Edition; a bound job is updated in place by
  the destination unit's deploy, keeping its id.
- A bundle whose plan contains no resource (a unit that released everything) still plans and applies without
  a destructive change.
- With managed schemas on, a development-mode target prefixes the schema name, so the proof project sets
  `manage_schemas = false` and owns its schemas.

## What stays unproven

- Running a pinned unit from a volume wheel on serverless (scenario 3), and so the package-directory layout of an
  installed artifact. Proven offline only: the pin rendering and the `package:<name>` resolution.
- `bundle deployment bind` and `unbind` for schemas, volumes, catalogs and Genie spaces; only jobs were moved.
- Corporate-only features, development-mode copies under another identity, units on classic compute and
  `tasks affected --units` against a real merge base: proven offline only.
