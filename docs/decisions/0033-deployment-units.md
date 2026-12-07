---
type: decision
title: "0033. A project may split into deployment units with deterministic resource ownership"
description: "Why a project stays one bundle by default but may declare deployment units, each a bundle root with its own state, where every resource has exactly one owner decided by rule or by a justified override."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-06T22:00:00-03:00"
audience: both
authority: current
---

# 0033. A project may split into deployment units with deterministic resource ownership

## Status

Accepted. It extends the single-bundle model of the bundle layer; decision 0002 (native Python bundle resources, no
generated YAML) is unchanged.

## Context

One bundle per project means one plan, one approval and one failure domain: a merge plans every resource, one review
covers everything and one failure blocks every team. Splitting by hand into several bundles loses what bricksmith
derives from the task graph, and nothing then guarantees that two bundles never claim the same resource.

## Decision

- **Opt-in units.** `[units.<name>]` declares a deployment unit: a bundle root (`root`, default `units/<name>`) with
  its own state, and the tasks it holds (`select`). Without units the project is one bundle, built exactly as before.
- **One owner per resource, by rule.** Every task belongs to exactly one unit. A job goes to the unit holding most of
  its tasks; a managed schema follows the tasks of its scope, a volume its schema and a catalog the tasks of its
  schemas. Ownership is computed over every target before any filter.
- **Overrides are declared and justified.** `owns = { "<type>.<key>" = "<why>" }` wins over the rule; a tie, or a
  resource with no task basis (a Genie space, a hand-written `preserved` entry), needs one. Anything else is an error.
- **A unit's plan lists only its own resources.** The loader adds only the unit's resources, and `bundle plan --unit`
  also fails when the CLI's plan carries a resource another unit owns.
- **The unit is a parameter.** The project root and its `bricksmith.toml` stay unique; each unit root holds a minimal,
  static `databricks.yml`, rendered only by the template or written by hand, never generated.

## Consequences

- Existing projects build unchanged, with the same resource fingerprint.
- Edges across units, the code each unit ships, stable paths for immutable resources and moving resources between
  units are separate steps; until the last exists, moving a resource recreates it and the plan's destroy policy
  blocks it.
