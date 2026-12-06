---
type: decision
title: "0032. Jobs run on serverless by default; a job may select a named classic cluster"
description: "Why bundle jobs stay serverless unless a job names a cluster declared in bundle.clusters, and what a clustered job renders."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-06T20:50:00-03:00"
audience: both
authority: current
---

# 0032. Jobs run on serverless by default; a job may select a named classic cluster

## Status

Accepted. It narrows the serverless-only direction recorded in the bundle how-to and in decision 0004's description of
the free tier; decision 0002 (native Python bundle resources) is unchanged.

## Context

Bundle jobs refused every compute except serverless. Some jobs need what serverless does not offer: a node size, a
worker count or autoscale range, a single-node preset, a cluster policy, Spark settings, or a task type such as
`SparkSubmit`. Hand-writing YAML for those jobs would drop them out of the Python-native bundle path.

## Decision

- **Serverless stays the default.** A job without `cluster` is built exactly as before, and `[bundle] compute` keeps
  refusing anything but `serverless`: compute is chosen per job, never for the whole bundle.
- **A named cluster is an explicit per-job opt-in.** `[bundle.clusters.<name>]` declares it (`spark_version` and
  `node_type_id` required; `num_workers`, an autoscale range or `single_node`; `data_security_mode`; `policy_id`;
  `spark_conf`; `custom_tags`) and `[jobs.<key>] cluster = "<name>"` selects it. One cluster per job.
- **What a clustered job renders.** `job_clusters` and a `job_cluster_key` on every code-running task, with `libraries`
  derived from the job's dependency lists, instead of the shared serverless `environments` entry. `SparkSubmit` is legal
  only there; the JAR `environment_version` check applies only to serverless jobs.
- **Unproven live.** Free Edition offers serverless only, so cluster jobs are proven offline against the native bundle
  schema; a live run needs an explicitly selected corporate profile and stays recorded as unproven until then.

## Consequences

- Existing projects build unchanged; resource snapshots gain an empty `cluster` field (version 1 still reads old files).
- Existing-cluster ids, pools, per-task clusters and warehouse choices stay out of scope.
