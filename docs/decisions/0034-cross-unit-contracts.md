---
type: decision
title: "0034. Edges between deployment units need a contract, resolved by name at deploy time"
description: "Why an edge between jobs of two deployment units must be a declared contract, why a job started across units is resolved by name when bricksmith deploys the unit, and why deploy order follows only run_job contracts."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-06T23:30:00-03:00"
audience: both
authority: current
---

# 0034. Edges between deployment units need a contract, resolved by name at deploy time

## Status

Accepted. It extends decision 0033 (deployment units); decision 0002 (native Python bundle resources, no generated
YAML) is unchanged.

## Context

Each deployment unit is a bundle with its own state, and a bundle cannot reference a resource of another bundle: a
job that starts a job of another unit has no `${resources.jobs.<key>.id}` to use. Without a rule, projects move jobs
by hand to sit beside their caller or fix a remote job id in a project file, and nothing says in which order the
units must be deployed.

## Decision

- **Only resources cross units.** A job deploys as one resource of one unit, so edges inside a job never cross.
  An edge crosses units when a task reads a producer that runs in a job of another unit.
- **Every crossing edge is a contract.** Without one, validation fails with `cross_unit_edge`. The contracts are the
  existing cross-job ones: `run_job:<job>` (or a `RunJob` task) starts the other job by name, `trigger` waits for a
  table it writes, and `external` acknowledges it as an input this bundle does not produce. Inside one bundle,
  `external` still cannot cover a bricksmith job.
- **Started jobs resolve by name at deploy time.** `bricksmith bundle plan --unit` and `bundle apply` look the
  started job's name up in the workspace (a development-mode copy of the current user first, else the exact name;
  none or several fail) and hand the ids to the resource loader through `BRICKSMITH_JOB_IDS`. No identifier is
  written to a project file or the resource snapshot, and the unit root's `databricks.yml` stays static: no lookup
  variable is declared in YAML. Without the resolved id the loader refuses rather than deploying a broken reference.
- **Deploy order follows `run_job` contracts.** The started job must exist before its caller's unit deploys, so a
  unit deploys after the units whose jobs it starts. Trigger and external contracts are met at run time and impose
  no order. Units that start each other's jobs are a `unit_cycle` error.

## Consequences

- `bricksmith bundle units` lists each unit's `after` units, the cross-unit contracts and a deploy order.
- A raw `databricks bundle deploy` in a unit root that starts another unit's job fails with a pointer to
  `bricksmith bundle plan --unit`; units that start nothing across units deploy either way.
- The resolution needs the job deployed under a unique name in the workspace; the live check on a workspace
  belongs to the deployment-unit proof.
