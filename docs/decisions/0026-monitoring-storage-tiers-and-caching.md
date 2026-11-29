---
type: decision
title: "0026. Monitoring state lives in Delta, reads are cached per identity, and Lakebase is an optional accelerator"
description: "Why the monitoring workspace app treats Delta tables as the only system of record, serves reads from a per-identity cache over small serving tables, and offers Lakebase only as an optional snapshot copy for reads."
resource: "src/bricksmith/app/cache.py, src/bricksmith/app/lakebase.py, src/bricksmith/monitor/serving.py, src/bricksmith/monitor/lakebase.py"
timestamp: "2026-11-29T18:00:00-03:00"
audience: both
authority: current
---

# 0026. Monitoring state lives in Delta, reads are cached per identity, and Lakebase is an optional accelerator

- Status: accepted
- Date: 2026-11-29
- Builds on: [0017](0017-model-monitoring-alert-actions.md) (alert actions are append-only rows),
  [0025](0025-monitoring-parameters-as-data.md) (parameters are append-only rows)

## Context

The monitoring workspace app reads the results of both monitors and writes decisions, marks and parameter changes.
Reading the views over full history costs seconds and warehouse time per click, so triaging dozens of alerts in a
sitting was slow. A faster read path must not change what the run reads or who may see which row.

## Decision

Three tiers, each with one job:

1. **Delta is the system of record.** Every decision, mark and settings row is an append-only Delta row, written
   through the warehouse with named parameters by the same row functions the CLI verbs use. The run reads and folds
   these rows; nothing is updated in place, and no other store is ever read by the run.
2. **Serving tables and a per-identity cache serve the reads.** With `serving: true` each run ends by replacing four
   small tables per monitor (status, open alerts, series index, incidents), selected from the views so their counts
   match them. The app caches its reads in memory, keyed by user, monitor, read and parameters, and versions each entry
   with a cheap probe (the latest finished run or serving stamp, and the latest decision or mark), asked at most every
   few seconds. A write drops exactly the keys it can change; an entry whose version moved is served once while it
   refreshes (stale-while-revalidate); answers carry an `ETag`. The cache is always per identity, so a user never reads
   another user's rows and the Unity Catalog grants of the caller still decide. Until a run folds a decision, reads
   overlay the unfolded rows and flag them pending.
3. **Lakebase is an optional read accelerator.** When asked, the serving tables are copied to Lakebase Postgres by
   synced tables in snapshot mode, started at the end of each run and after each write (debounced), and the app reads
   `status`, `alerts`, `incidents` and `series_index` from there as the caller. A read Lakebase cannot answer is answered
   from the warehouse. It is independent of the Lakebase model (Provisioned or Autoscaling): the store is a host,
   a database and a credential minted on each connect. Lakebase never receives a write of the app.

## Alternatives considered

- **Lakebase as the system of record for decisions.** It offers millisecond writes and row locks, but the run would
  read decisions through a second store or a reverse sync that is still in preview. Deferred; revisit if write
  contention appears.
- **A cache shared across users, or reads as a service principal.** A higher hit rate, but it bypasses row filters and
  column masks. Rejected: the cache is per identity.
- **Triggered or continuous sync.** Both need Change Data Feed and continuous is the most expensive; for small serving
  tables a snapshot is cheaper and simpler, and the pending overlay covers the gap.
- **Warehouse only, no cache.** Every click pays the latency and the cost; rejected for triage.
- **Rely only on the warehouse result cache.** It stays useful underneath, but an in-app cache is the only layer that
  is keyed by identity and invalidated by the app's own writes.

## Consequences

- A page answered from the cache is fluid, and a write shows at once; the price is memory in the app process, emptied
  by a restart.
- Without Lakebase the app works unchanged; with it, a copy that lags is invisible to the user because the version of
  the read joins Lakebase's stamp with the warehouse probe.
- Platform behaviors found on the way: snapshot synced tables leave `status.last_sync_time` unset, so freshness is
  checked on the data; a synced table that joins an existing pipeline stays offline until that pipeline's next update;
  a Lakebase database registered in Unity Catalog is read-only and readable only by serverless compute, so it is not
  used as the run's read path.
- Free Edition proves the Autoscaling form live; the Provisioned form is proven offline.
