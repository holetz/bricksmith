---
type: decision
title: "0036. Resources with immutable identity keep a stable declared folder, and existing ones are adopted by binding"
description: "Why Genie space and dashboard folders are declared literally in [paths] instead of derived from a unit or the bundle, why a change shows as a recreation in the plan, and why adoption runs the Databricks CLI's bind instead of writing deployment state."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-07T01:30:00-03:00"
audience: both
authority: current
---

# 0036. Resources with immutable identity keep a stable declared folder, and existing ones are adopted by binding

## Status

Accepted. It extends decision 0033 (deployment units); decision 0002 (native Python bundle resources, no generated
YAML) is unchanged.

## Context

A Genie space or a dashboard is recreated, not moved, when its folder changes. A folder derived from the bundle name,
the workspace root or a unit therefore turns a unit rename or a migration into a recreation that loses links and
history. A resource that already exists in the workspace and is then declared in a bundle would also be created a
second time.

## Decision

- **Declared, literal, independent of the unit.** `[paths]` maps `genie_spaces.<key>` and `dashboards.<key>` to an
  absolute folder. A reference to the bundle or workspace root is refused, and with units declared a space whose own
  `parent_path` holds one is `unstable_path`. Nothing is derived from a unit's name or root.
- **A change shows in the plan.** `bundle plan` repeats the CLI's `recreate` for these kinds as a named line and
  payload list, and hints at adoption for a `create`. No state of its own is kept: the CLI's plan is the truth.
- **Adoption binds.** `bundle adopt` previews, and with `--apply` runs the CLI's `bundle deployment bind` per match
  (the `[adopt]` id, else the single exact title match; several matches are an error, never a guess). bricksmith
  never writes deployment state.
- **Dashboards stay in project code.** Their folder is read with `bricksmith.dab.paths.folder`; they are not bound by
  `bundle adopt`.

## Consequences

- Renaming a unit changes no folder, so the plan recreates nothing.
- Moving an existing remote folder stays out of scope.
- Whether the installed CLI binds `genie_spaces` is proven on a workspace by the deployment-unit proof, not offline.
