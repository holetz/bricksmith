---
type: how-to
title: "Neutral project description"
description: "How to export a bricksmith project as a versioned, engine-neutral JSON description of its tasks, outputs, edges, jobs, columns and durations, check a description another engine wrote, and what the version promises."
resource: "src/bricksmith/description/**"
timestamp: "2026-12-06T18:00:00-03:00"
audience: both
authority: current
---

# Neutral project description

A project description is one JSON document that says what a project runs without naming bricksmith's task
classes: its tasks, the logical outputs they write and the physical objects those map to, the edges between
tasks with where each edge came from, the jobs that group them, the declared columns of each output and,
optionally, how long each task is expected to take and how long its recent successful runs took. A bricksmith project exports one; a project built on another
task engine can write one itself, so read-only tools can work from the description alone.

```bash
bricksmith project export > project.json                        # this project, to standard output
bricksmith project export --output project.json --durations seconds.json
bricksmith project export --output project.json --history .bricksmith/runlog/events.jsonl
bricksmith project check project.json                           # exit 4 when invalid or of an unknown version
bricksmith project schema                                       # the JSON Schema below
```

All three commands are offline and change no workspace. `--target` picks the deploy target whose physical names
the export writes, as for `bricksmith tasks graph`. `--durations` is a JSON object of task id to expected seconds;
a task it does not name exports `"duration_seconds": null`. `--history` reads a run log offline and writes each
task's successful run seconds, newest first, as its `history`; tasks the project no longer has are dropped.

## What a description holds

- **`tasks`** — `id` (unique), `name`, `kind` (free text: what the engine calls it), `outputs` (logical
  names), `enabled` (default `true`), optional `scope`, `duration_seconds` and, from version 2, `history`: the seconds of the task's successful runs,
  newest first (default empty). From version 2 a task may also carry its source `path` (project-relative) with its
  `line`; `line` needs `path`. A bricksmith export fills both.
- **`outputs`** — the logical `name`, the `physical` object it maps to, its `producers` (task ids) and its
  declared `columns` (`name`, `type`, optional `comment`). Empty `columns` means *undeclared*, not *no
  columns*.
- **`edges`** — one per read or ordering of `consumer`: `producer` (the task it waits for), `target` (the
  logical output read, or the external resource), `reference` (as written), `kind` (`data`, `external`,
  `temporal` for an earlier window or version, `after` for ordering only) and `origin` (`declared` or
  `inferred`). Only an `external` edge has a null `producer`.
- **`jobs`** (optional) — `key`, `name` and the `tasks` each job runs. A bricksmith export uses the same
  selection as the bundle: the enabled tasks a job's `select` patterns pick, minus its `exclude`.

From Python:

```python
from bricksmith.description import load_description
from bricksmith.description.export import export_project

description = export_project(".")
assert load_description(description.to_json()) == description
```

The export refuses a graph with errors: run `bricksmith tasks validate` first.

## The version is the contract

Every document carries `"format": "bricksmith.project-description"` and an integer `version`. The loader is
strict: an unknown format, an unknown key at any level, a dangling task reference or a version outside the
supported list is refused, naming the supported versions. A change to a field's meaning, or a new required field,
publishes a new version with a migration note here; within a version, nothing changes. Supported: **1, 2**.

### Migration notes

- **1 → 2.** Version 2 adds the optional task keys `history`, `path` and `line`. A version 1 document loads unchanged (its tasks have
  no history) and is still checked as version 1, so it cannot carry them. Export and `to_dict` always write
  version 2. A reader pinned to version 1 refuses a version 2 document; widen its supported list to read it.

### Estimates from a description

`bricksmith.runner.schedule.durations_from_description(description)` returns, per enabled task, the median of its
10 most recent `history` entries, else its `duration_seconds`; a task with neither is left out. A description
exported from a run log (`--history`) estimates the same durations as that run log, so schedule estimates and the
load sheet work from a description alone.

## Who reads it

`bricksmith tasks affected` and `tasks list --affected` ([Affected selection](affected.md)), `catalog render`
([Catalog](catalog.md)) and `bricksmith-mcp` ([MCP server](mcp-server.md)) each take `--description FILE` in place of
task discovery. A description alone is enough: no task module has to be present. Affected selection needs each task's
`path` to map a changed file to it; a task without one is only selected downstream of another.

## JSON Schema (version 2)

The schema checks shape; the loader also checks cross-references (every producer, consumer and job task names a
task of the same document).

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "additionalProperties": false,
  "description": "A project's tasks, logical outputs, edges and jobs, independent of the engine that runs them. Cross-references (producers, consumers, job tasks) must name tasks of the same document. A task's history, path and line are keys of version 2 only; the loader refuses it in a version 1 document.",
  "properties": {
    "edges": {
      "items": {
        "additionalProperties": false,
        "properties": {
          "consumer": {
            "minLength": 1,
            "type": "string"
          },
          "kind": {
            "enum": [
              "data",
              "external",
              "temporal",
              "after"
            ]
          },
          "origin": {
            "enum": [
              "declared",
              "inferred"
            ]
          },
          "producer": {
            "minLength": 1,
            "type": [
              "string",
              "null"
            ]
          },
          "reference": {
            "minLength": 1,
            "type": "string"
          },
          "target": {
            "minLength": 1,
            "type": [
              "string",
              "null"
            ]
          }
        },
        "required": [
          "consumer",
          "producer",
          "target",
          "reference",
          "kind",
          "origin"
        ],
        "type": "object"
      },
      "type": "array"
    },
    "format": {
      "const": "bricksmith.project-description"
    },
    "jobs": {
      "items": {
        "additionalProperties": false,
        "properties": {
          "key": {
            "minLength": 1,
            "type": "string"
          },
          "name": {
            "minLength": 1,
            "type": "string"
          },
          "tasks": {
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          }
        },
        "required": [
          "key",
          "name",
          "tasks"
        ],
        "type": "object"
      },
      "type": "array"
    },
    "outputs": {
      "items": {
        "additionalProperties": false,
        "properties": {
          "columns": {
            "items": {
              "additionalProperties": false,
              "properties": {
                "comment": {
                  "type": "string"
                },
                "name": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": {
                  "type": "string"
                }
              },
              "required": [
                "name",
                "type"
              ],
              "type": "object"
            },
            "type": "array"
          },
          "name": {
            "minLength": 1,
            "type": "string"
          },
          "physical": {
            "minLength": 1,
            "type": "string"
          },
          "producers": {
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          }
        },
        "required": [
          "name",
          "physical",
          "producers"
        ],
        "type": "object"
      },
      "type": "array"
    },
    "tasks": {
      "items": {
        "additionalProperties": false,
        "properties": {
          "duration_seconds": {
            "minimum": 0,
            "type": [
              "number",
              "null"
            ]
          },
          "enabled": {
            "default": true,
            "type": "boolean"
          },
          "history": {
            "description": "Seconds of the task's successful runs, most recent first. Version 2 only.",
            "items": {
              "minimum": 0,
              "type": "number"
            },
            "type": "array"
          },
          "id": {
            "minLength": 1,
            "type": "string"
          },
          "kind": {
            "minLength": 1,
            "type": "string"
          },
          "line": {
            "minimum": 1,
            "type": [
              "integer",
              "null"
            ]
          },
          "name": {
            "minLength": 1,
            "type": "string"
          },
          "outputs": {
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          },
          "path": {
            "minLength": 1,
            "type": [
              "string",
              "null"
            ]
          },
          "scope": {
            "minLength": 1,
            "type": [
              "string",
              "null"
            ]
          }
        },
        "required": [
          "id",
          "name",
          "kind",
          "outputs"
        ],
        "type": "object"
      },
      "type": "array"
    },
    "version": {
      "enum": [
        1,
        2
      ]
    }
  },
  "required": [
    "format",
    "version",
    "tasks",
    "outputs",
    "edges"
  ],
  "title": "bricksmith project description",
  "type": "object"
}
```
