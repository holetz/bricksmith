---
type: decision
title: "0024. Tasks are classes with typed attributes, discovered statically"
description: "Why a task is a subclass of a bricksmith base with literal class attributes instead of a decorated function with a metadata mapping, and how discovery reads it without importing."
resource: "src/bricksmith/tasks/**, src/bricksmith/graph/**, src/bricksmith/runner/**, src/bricksmith/dab/**"
timestamp: "2026-11-28T16:00:00-03:00"
audience: both
authority: current
---

# 0024. Tasks are classes with typed attributes, discovered statically

- Status: accepted
- Date: 2026-11-28
- Amends: [0009](0009-one-library-shared-task-scopes.md) (the task model it names is now class-based) and
  [0012](0012-model-monitoring-declared-on-tasks.md) (model monitoring is declared with `ModelMonitor`
  attributes, no longer with a `metadata` mapping)

## Context

A task was a function with an `@task` decorator. Only the identity fields were typed; write
strategy, keys, layout, model, feature and monitor settings travelled in an open `metadata`
mapping validated far from the declaration. Functions cannot be extended, so a project could not
define a base with shared defaults and required attributes, which is how data pipelines are
usually organized (a table base whose `run` writes the table and whose subclasses must declare a
schema). Workflow steps such as notebooks and conditions lived in `bricksmith.toml`, outside the
task graph.

## Decision

- A task is a concrete subclass of a bricksmith base. `Task` holds `run(self, ctx)` and the
  declaration as literal class attributes; subclasses inherit and override them. Built-in bases are
  abstract, and a project base opts out of being a task with `abstract = True` (not inherited).
- The decorator and `metadata` are removed. Each base exposes typed attributes and translates them
  into the option mappings the storage, plan, model and monitor validators already own.
- There is no `kind` attribute: the kind is derived from the nearest built-in base.
- Data objects are `Table` (abstract: schema, layout, description, keys, checks, properties,
  governance) with one subclass per write strategy, plus `View`, `MaterializedView`, `MetricView`
  and `SqlFunction`. Model, feature and monitor tasks have typed bases. Databricks job task types
  are bases too: they join the same graph, ordered by `after`, replacing `[[jobs.*.steps]]`.
- Discovery stays static. It parses class bodies, merges literal attributes along the inheritance
  chain and follows bases through the same module, relative and project imports, and bricksmith's
  own bases by name. A base it cannot follow is a diagnostic, never an import. The same validator
  runs on the parsed literals and, at import, on the live class.

## Consequences

- One declaration form, extensible by inheritance, with required attributes checked before
  anything runs.
- Bases inherited from third-party packages are not supported; discovery reports them.
- Graph JSON, plan hashes and experiment fingerprints change shape; plans and fingerprints saved
  before this change read as changed.
- Every how-to page, example and test moves to the class form; the template is born on it.
