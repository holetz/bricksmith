---
type: how-to
title: "Offline catalog"
description: "How to render an offline catalog of tables, models and lineage with bricksmith catalog render."
resource: "src/bricksmith/catalogdocs/**"
timestamp: "2026-11-28T18:00:00-03:00"
audience: both
authority: current
---

# Offline catalog

`bricksmith catalog render` documents a project's tables, models and lineage without Spark, a workspace or any data scan by default. It reads the task graph (discovered statically, so task modules are never imported or executed) and, optionally, the [column registry](registry.md).

```bash
bricksmith catalog render --project . --registry registry/columns.toml            # Markdown to stdout
bricksmith catalog render --project . --format json --output catalog.json         # JSON to a file
```

Options: `--project` (default `.`), `--registry` (optional), `--format markdown|json` (default `markdown`; the global `--json` also selects JSON), `--output PATH` and `--live` (see [Last writes](#last-writes)).

## What it reports

- **Tables**: each logical output with its physical name, scope, producing tasks and, when the registry knows it, description, declared grain and resolved columns (type, description, sensitivity).
- **Models**: grouped by the explicit `model` attribute of a `Train`, `Evaluate` or `Predict` task, with each task's id, role and alias. A model is never inferred from an output name, and no other metadata is dumped.
- **Lineage**: every read with its kind (`data`, `external`, `temporal`), provenance and producer.
- **Sensitivity coverage**: columns that are classified, unclassified or unknown (used but undefined).
- **Diagnostics** of the graph, and registry tables that no task produces.

## Last writes

With `--live` (and the explicit `--profile`/`--target` of the run context) the catalog also reads, per table, the task, run, plan fingerprint and code revision that produced its latest write, from the table's Delta history, and adds a `last_write` entry to the JSON and a **Last writes** table to the Markdown. Each is one read-only `DESCRIBE HISTORY`; a table that is missing or was never written by bricksmith is left out. Without `--live` nothing is read and the output is unchanged. See [Write provenance](writes.md#write-provenance).

## Incomplete metadata

Without `--registry`, or for a table the registry does not describe, the table is reported with status `incomplete`; nothing is guessed. An explicitly given registry that cannot be read fails with a registry error instead of being ignored.

## Determinism

Every collection is sorted and nothing is time dependent, so identical inputs produce byte-identical output regardless of discovery order. The catalog evaluates the graph at a fixed date, so every exemption counts as live and none renders as expired; exemption expiry is enforced by graph validation, not by the catalog.

## Library use

```python
from bricksmith.catalogdocs import build_catalog, to_json, to_markdown
from bricksmith.graph import load_graph
from bricksmith.registry import load_registry

report = build_catalog(load_graph("."), load_registry("registry/columns.toml"))
print(to_markdown(report))
```

## Scope

Apart from the opt-in `--live` read of each table's last write, the catalog is derived from project files only.
