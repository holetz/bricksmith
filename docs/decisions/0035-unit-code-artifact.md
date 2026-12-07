---
type: decision
title: "0035. Each deployment unit pins a version of the project's code artifact"
description: "Why a deployment unit may run its bricksmith tasks from a pinned version of the project's own wheel instead of synced files, why bricksmith builds no wheel, and why affected units leave out the downstream closure."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-07T00:30:00-03:00"
audience: both
authority: current
---

# 0035. Each deployment unit pins a version of the project's code artifact

## Status

Accepted. It extends decisions 0033 (deployment units) and 0034 (cross-unit contracts); decision 0002 (native Python
bundle resources, no generated YAML) is unchanged: the unit root's `databricks.yml` stays static.

## Context

Units isolate resources, not code. A unit's bricksmith tasks need `bricksmith.toml` and the task folders, so each unit
root synchronizes the whole project: a change in shared code reaches every unit, and two units deployed at different
times run different code with nothing recording which.

## Decision

- **Opt-in, per unit.** `[bundle.artifact]` names the import package that carries the project and a `source` with
  `{version}` (a wheel path or a pip requirement); each unit pins a `version`. A project without units, or without
  the artifact, renders exactly as before.
- **A pinned slice runs the pinned code.** Every job of the unit depends on the formatted source instead of
  `[bundle] wheel`, and every bricksmith task passes `--project package:<name>`; the runner resolves it with
  `importlib.util.find_spec` (no import) to the installed package directory, which must hold `bricksmith.toml`.
- **A unit running bricksmith tasks must pin** once the artifact is declared (`unpinned_unit`).
- **bricksmith builds no wheel.** Projects keep their own build backend; the how-to shows how to ship the project
  files inside the package.
- **Affected units have no downstream closure.** `tasks affected --units` names a unit when its tasks' code (or code
  they import) changed, a file under its root changed, a Genie space it owns changed, or only its `version` moved in
  `bricksmith.toml`. A unit downstream reads tables, not code, so redeploying it would restore the blast radius units
  remove. Anything the task selection cannot place reaches every unit.

## Consequences

- Moving a unit to new code is a reviewed one-line change of its `version`, and `--units` selects only that unit.
- Workflow tasks pointing at workspace files (notebook, script) still need those files synced into the unit.
- The installed-package layout on a cluster or serverless environment and the sync root of an unpinned unit are
  proven on a workspace by the deployment-unit proof, not offline.
