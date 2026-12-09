---
type: decision
title: "0040. The model dataset builders are a deprecated facade over model development stages"
description: "Amends decision 0015: model development stages are the one home of samples, labels and the exclusion cascade; the older ModelSpec builders delegate only where tests prove identical outputs, keep their bodies elsewhere, and warn as deprecated. ModelSpec itself is unchanged and nothing is removed."
resource: "src/bricksmith/mlops/reference.py"
timestamp: "2026-12-09T15:00:00-03:00"
audience: both
authority: current
---

# 0040. The model dataset builders are a deprecated facade over model development stages

- Status: accepted
- Date: 2026-12-09
- Amends: [0015](0015-model-development-stages.md) §Consequences ("Consolidating it onto these stages is a possible
  follow-up")

## Context

Two APIs describe a model's population, label and exclusions. Model development stages
(`bricksmith.mlops.stages`, decision 0015) work on named windows of closings, keep excluded rows with the cascade
columns and use the feature store spine. The older model dataset builders (`bricksmith.mlops.reference` and
`bricksmith.mlops.spark`: `build_population`, `build_features`, `build_labels`, `build_training`,
`build_prediction`) work on snapshot dates and day-based maturity, move excluded rows to a separate list and join
features themselves.

`ModelSpec` is more than the builders' input. Training, scoring, statistical adapters, GLM fitting, project scanning
and the model CLI all read it, so changing it would change those contracts too.

Most builder semantics have no stages equivalent: a snapshot date is not a closing, a day-based maturity is not a
horizon in periods, a date split with a gap is not a seeded split of shared closings, and the sample hash covers the
key only, not the key and the closing. Only the exclusion reason and the segment (the first rule a row meets, in
declared order) mean the same as the cascade's `exclusion_first`.

## Decision

- Model development stages are the one home of samples, labels and the exclusion cascade. New models use them.
- `ModelSpec`, its fields, parsing and validation are unchanged.
- A builder delegates to stages only where the existing tests prove identical outputs. The row
  `build_population` takes its exclusion reason and its segment from `bricksmith.mlops.stages.rows.first_rule`, the
  cascade's first rule. Its output is still a population and a separate exclusion list.
- Every other builder keeps its body, because no stages code reproduces it. The Spark builders keep theirs too: their
  only parity test runs on a remote workspace, so nothing proves a delegation locally.
- The ten builders are deprecated: each says so in its docstring and emits a `DeprecationWarning` that names
  `bricksmith.mlops.stages`. Nothing is removed in this release.

## Consequences

- One vocabulary for the exclusion rule: the older reason and segment come from the same function as the cascade.
- Callers keep working; with Python's default filters, the warning shows in tests and in `__main__` code only. A
  caller that runs with `-W error::DeprecationWarning` sees the builders fail and must filter the warning or migrate.
- The examples still use the deprecated Spark builders until they are migrated, in later work.
- Removing the builders is a later decision. It needs the examples migrated and a release that announces the removal.
