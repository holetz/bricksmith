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
- **The portal keeps running as a Databricks App.** The owner needs it. bricksmith stays the host there: it resolves the
  caller and the role, as [0027](0027-monitoring-app-authorization-and-lakebase-route.md) says, and gives them to the core
  on each request. The Databricks panels work as they do locally.
- **People approve and rank specs from the App, as themselves.** The owner needs it. A write there carries the caller as
  its author, is denied unless the caller's role allows it, and is confirmed only after the store branch was pushed. Until
  that path exists the work screens are read-only in the App. Docker is out of scope.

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
- The App needs what it does not have today: a bundle function that declares it, quenching in its source, and a source
  for the specs, because a bundle uploads the files git tracks and not the store branch. The old shell is not deleted
  before the App works on the new core.
- The App holds a credential that can push the store branch, and an approved spec may be built by an agent. So the
  credential is limited to that branch, and only the `approver` role approves.
- Whether an App can use git at all was not checked when this was decided; spec 699 proves it before the App is designed.
- Open until the migration is developed: where the assistant drawer and the desktop handshake live.
- Independently of all this, the Tasks panel becomes read-only in the Databricks App mode
  ([spec 696](https://github.com/holetz/bricksmith/blob/quenching/specs/696.md)): reading the code shows that a write
  there does not name the caller to the store and is not pushed.
