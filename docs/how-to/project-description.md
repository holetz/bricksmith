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
optionally, how long each task is expected to take. A bricksmith project exports one; a project built on another
task engine can write one itself, so read-only tools can work from the description alone.

```bash
bricksmith project export > project.json                        # this project, to standard output
bricksmith project export --output project.json --durations seconds.json
bricksmith project check project.json                           # exit 4 when invalid or of an unknown version
bricksmith project schema                                       # the JSON Schema below
```

All three commands are offline and change no workspace. `--target` picks the deploy target whose physical names
the export writes, as for `bricksmith tasks graph`. `--durations` is a JSON object of task id to expected seconds;
a task it does not name exports `"duration_seconds": null`.

## What a description holds

- **`tasks`** — `id` (unique), `name`, `kind` (free text: what the engine calls it), `outputs` (logical
  names), `enabled` (default `true`), optional `scope`, `duration_seconds`, and the source `path` (project-relative)
  with its `line`; `line` needs `path`. The export fills both.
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
publishes a new version with a migration note here; within a version, nothing changes. Supported: **1**.

Migration note: task `path` and `line` were added to version 1 as optional keys, since a new optional field neither
changes a meaning nor is required. A reader older than this addition refuses a document that carries them; a document
without them reads the same as before.

## Who reads it

`bricksmith tasks affected` and `tasks list --affected` ([Affected selection](affected.md)), `catalog render`
([Catalog](catalog.md)) and `bricksmith-mcp` ([MCP server](mcp-server.md)) each take `--description FILE` in place of
task discovery. A description alone is enough: no task module has to be present.

## JSON Schema (version 1)

The schema checks shape; the loader also checks cross-references (every producer, consumer and job task names a
task of the same document).

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "additionalProperties": false,
  "description": "A project's tasks, logical outputs, edges and jobs, independent of the engine that runs them. Cross-references (producers, consumers, job tasks) must name tasks of the same document.",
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
            "type": "integer"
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
            "type": "string"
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
      "const": 1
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
