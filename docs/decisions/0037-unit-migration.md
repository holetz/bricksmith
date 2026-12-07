---
type: decision
title: "0037. Resources move between deployment units by unbind and bind, previewed from a saved ownership"
description: "Why a unit migration compares a saved bundle units payload with the working tree, why it moves state with the Databricks CLI's unbind and bind instead of recreating resources or writing state, and why every identity resolves before the first unbind."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-07T12:00:00-03:00"
audience: both
authority: current
---

# 0037. Resources move between deployment units by unbind and bind, previewed from a saved ownership

## Status

Accepted. It extends decision 0033 (deployment units) and reuses the binding of decision 0036; decision 0002
(native Python bundle resources, no generated YAML) is unchanged.

## Context

Each deployment unit is a bundle with its own deployment state. When a resource changes unit, the source unit's next
deploy deletes it and the destination's creates it again: a new id, lost history and links, and for data a dropped
schema. Splitting a bundle must move state, not resources.

## Decision

- **Before and after, offline.** The ownership before is a `bundle units --json` payload saved at the deployed
  revision (`--from FILE`); the ownership after is the working tree's. The preview needs no workspace. A payload
  without units is refused: moving a project-root bundle into units is out of scope.
- **Unbind, then bind.** Each move is a `databricks bundle deployment unbind` in the source unit's root followed by a
  `bind` in the destination's, all unbinds first, binds in the deploy order. The CLI's own commands change the state;
  bricksmith never writes it (decision 0036).
- **The source still declares what it releases.** The CLI unbinds only a resource its bundle declares, which the
  working tree no longer gives the source. `bricksmith bundle units migrate` sets `BRICKSMITH_UNIT_KEEP` (a JSON list
  of addresses) and the resource loader adds them to that unit's slice. The variable is only read for a unit.
- **Zero recreations or nothing.** A move is a recreation when its kind has no bind identity (a hand-written
  `preserved` entry) or its source unit is no longer declared. The preview counts them; with any, the command exits 4
  and `--apply` refuses.
- **Resolve everything first.** `--apply` resolves every identity (a job by its deployed name, a Genie space by its
  `[adopt]` id or single exact title; schemas, volumes and catalogs by full name) before the first unbind, so a
  missing or ambiguous name leaves no resource unbound from both units. A CLI refusal stops the run and every step's
  outcome is reported; nothing is retried or hidden.
- **Preview by default.** Nothing is called without `--apply`, which is guarded like a deploy (`require_origin`).
  Deploying the affected units is printed as the next step, never run by the migration.
- An address the selected target does not deploy is not a step for that target.

## Consequences

- Splitting one unit into two, with the source unit still declared, moves without recreating anything.
- A half-run migration is visible step by step and finished by rerunning `--apply` or binding by hand with
  `bundle adopt`.
- Whether the installed CLI unbinds and binds catalogs and Genie spaces is proven on a workspace, not offline.

## Alternatives considered

- Reading the before ownership from a git revision or from each unit's remote state: rejected, the first needs a
  checkout of the old revision to load the project, the second needs the workspace for a preview.
- Editing deployment state files: rejected, bricksmith never writes deployment state.
