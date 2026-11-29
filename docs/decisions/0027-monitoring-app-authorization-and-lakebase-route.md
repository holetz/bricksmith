---
type: decision
title: "0027. The monitoring app acts as the calling user, with roles over grants, and Lakebase resources follow decision 0002"
description: "Why the monitoring app authorizes with the caller's forwarded identity and token, adds roles mapped to groups over Unity Catalog grants, starts jobs with its own identity, installs with uv, and declares only Lakebase Provisioned resources from Python."
resource: "src/bricksmith/app/access.py, src/bricksmith/app/cli.py, src/bricksmith/app/bundle.py"
timestamp: "2026-11-29T18:00:00-03:00"
audience: both
authority: current
---

# 0027. The monitoring app acts as the calling user, with roles over grants, and Lakebase resources follow decision 0002

- Status: accepted
- Date: 2026-11-29
- Extends: [0002](0002-native-python-bundle-resources.md) (bundle resources are built natively in Python)
- Builds on: [0026](0026-monitoring-storage-tiers-and-caching.md), [0025](0025-monitoring-parameters-as-data.md)

## Context

The app writes decisions that change what the next run judges, so who wrote a row, and whether they may, matters. A
Databricks App runs as a service principal by default and forwards the calling user's email and, for declared scopes,
token. The platform supports only the `apps`, `files`, `genie` and `sql` user scopes (and `postgres` for Lakebase), and
Lakebase Autoscaling resources exist only as YAML in bundles, which decision 0002 forbids generating.

## Decision

- **The author is the forwarded identity, never a field.** `x-forwarded-email` signs every write; an `author` in a body
  is ignored. A deployed write without the header is `401`. A local run has no proxy and takes `--author`.
- **The user's token is the floor.** The app builds its workspace client from `x-forwarded-access-token`, so Unity
  Catalog grants, row filters and column masks apply to every read and write, and a statement the warehouse refuses for
  missing privileges is `403`. The cache is per identity for the same reason (decision 0026).
- **Roles add to the grants, never replace them.** `viewer`, `operator` and `approver` map to workspace groups
  (`--role-group`), read with the caller's own token; the highest earned role counts. Approver is a separate role so a
  relaxing parameter change needs a different person from its author. With no mapping the role gate is off and only the
  grants decide. Every write and refusal logs an audit line.
- **Jobs start with the app's identity.** The platform offers no `jobs` user scope, so the reprocess and rerun actions
  start the bound job as the app, which holds `CAN_MANAGE_RUN` on it, after the caller's role check. The row that
  records the decision still names the user.
- **The app installs through `uv`.** The runtime defaults to Python 3.11 and `pip` when a `requirements.txt` exists, so
  the app's source carries a `pyproject.toml` and a `uv.lock` and no `requirements.txt`; the platform runs `uv sync` and
  `requires-python` picks Python 3.12. Proven live on the free environment.
- **Lakebase routes extend 0002.** The bundle declares what Python bundle resources cover: a Provisioned database
  instance, its database catalog and snapshot-mode synced tables, and binds the app to the database. An Autoscaling
  project (`postgres_*` resources, YAML only) is referenced by configuration and never created by the bundle; the free
  environment proof creates it through the SDK in the test harness. This keeps 0002 intact: nothing is hand-written
  YAML and nothing is generated.

## Alternatives considered

- **Service principal reads with role-only authorization.** A higher cache hit rate, but it bypasses Unity Catalog row
  filters and column masks. Rejected.
- **Let the form name the author.** The first console did and any user could sign as another; removed.
- **Hand-written YAML for `postgres_*` resources (amending 0002).** Breaks the no-YAML rule; rejected for a
  model-agnostic store with Provisioned resources from Python and a referenced Autoscaling project.
- **Provisioned Lakebase only.** Leaves the free environment, which offers an Autoscaling project, unproven; rejected.
- **Lower `requires-python` or keep `pip` on 3.11.** Rejected: the library requires 3.12.

## Consequences

- A user sees and changes exactly what their grants allow, and every row has a human author.
- Starting a job needs the app's own `CAN_MANAGE_RUN`; a user who may decide but not run jobs can still trigger a
  reprocess through the app, which is why the role check comes first.
- The Autoscaling form depends on configuration outside the bundle; the Provisioned form is fully declarative.
- The proxy forwards `Host: localhost:<port>`, so the app's allowed hosts list that and the public host.
