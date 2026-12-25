---
type: decision
title: "0042. The portal core belongs to quenching, and bricksmith extends it with its Databricks panels"
description: "Why the project portal will load its shell, panel contract and work screens from the project's quenching instead of keeping a copy, why the portal may require quenching while the library and the monitoring app may not, and why the core is neither a package nor a pinned copy."
resource: "src/bricksmith/portal/**"
timestamp: "2026-12-25T21:00:00-03:00"
audience: both
authority: current
---

# 0042. The portal core belongs to quenching, and bricksmith extends it with its Databricks panels

- Status: accepted, not built yet; [epic 697](https://github.com/holetz/bricksmith/blob/quenching/specs/697.md) owns
  the work
- Date: 2026-12-25
- Will amend, once built: [0029](0029-project-portal-panels-and-local-handshake.md), which stays in force until then

## Context

The portal of this repository and the one of quenching have the same origin: quenching ported the shell and the work
screens from here on 2026-12-21. Four days later they had drifted. The two `kit.js` files have about 570 lines each and
share 78, and both repositories had open specs to copy improvements from each other. The Tasks and Portfolio screens
and their work source are about 4,200 lines here, over a store whose format and rules belong to quenching.

quenching is this project's agent development layer. A project that opens the portal to steer its specs already has it
in `.agents/quenching`, at the version that writes its store.

A probe on 2026-12-25 loaded the 12.0.0 core from that folder into the bricksmith interpreter (Python 3.12), with one
extra panel. The board read the 37 open specs of this repository and the extra panel answered in the same portal.

## Decision

- **quenching owns the core**: the panel contract, the shell, the kit and the work screens (board, epics, decision
  queue, portfolio and Gantt).
- **bricksmith is an extension of it.** What is about Databricks stays here: Jobs, Runs, Costs, Genie, BI, Models,
  Quality and the two monitoring panels.
- **The core is loaded in place**, from the project's `.agents/quenching`, never copied or pinned here. The portal checks
  the version of the core's contract and refuses one it does not know, saying how to update.
- **The portal requires quenching; the library does not.** Tasks, jobs, bundles and `bricksmith app` never import it.
- **No new way to share the portal.** Docker and a shared portal on Databricks Apps are out of scope: nobody is waiting
  for them, and the author of a write, the push of the store and access control are not designed.

## Alternatives considered

- **Keep two portals and copy improvements.** It is what happened: each improvement is specified, built and reviewed
  twice, and the copies still drift.
- **A quenching package installed with the `portal` extra.** The package in the environment and the copy in
  `.agents/quenching` could have different versions and write the same store. Its main gain, a portal without
  quenching in the project, is not needed.
- **A copy of the core pinned by hash**, as the interface libraries of
  [0028](0028-vendored-no-build-interface-libraries.md). It has the same two versions, and adds a refresh to each
  upgrade.
- **This repository owns the core.** Then every project that uses quenching without Databricks would need bricksmith.

## Consequences

- `bricksmith portal` stops working in a project without quenching. The template and the guides have to say so.
- The upgrade of quenching can break the portal, so the contract has a version of its own.
- The Tasks and Portfolio screens, `portal/work/` and later the shell of this repository are deleted. Specs 677 to 682,
  which would improve them here, are paused.
- Open until the migration is developed: what happens to the Databricks App mode of the portal (`--on-behalf-of`), and
  where the assistant drawer, the desktop handshake and the operator and approver roles live.
- Independently of all this, the Tasks panel becomes read-only in the Databricks App mode
  ([spec 696](https://github.com/holetz/bricksmith/blob/quenching/specs/696.md)): reading the code shows that a write
  there does not name the caller to the store and is not pushed.
