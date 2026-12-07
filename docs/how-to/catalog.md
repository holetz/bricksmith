---
type: how-to
title: "Offline catalog"
description: "How to render an offline catalog of tables, models and lineage, as one report or as browsable pages, with bricksmith catalog render."
resource: "src/bricksmith/catalogdocs/**"
timestamp: "2026-12-06T11:00:00-03:00"
audience: both
authority: current
---

# Offline catalog

`bricksmith catalog render` documents a project's tables, models and lineage without Spark, a workspace or any data scan by default. It reads the task graph (discovered statically, so task modules are never imported or executed) and, optionally, the [column registry](registry.md).

```bash
bricksmith catalog render --project . --registry registry/columns.toml            # Markdown to stdout
bricksmith catalog render --project . --format json --output catalog.json         # JSON to a file
bricksmith catalog render --project . --registry registry/columns.toml --pages docs/catalog   # browsable pages
```

Options: `--project` (default `.`), `--registry` (optional), `--format markdown|json` (default `markdown`; the global `--json` also selects JSON), `--output PATH`, `--pages DIR` and `--workspace-url URL` (see [Browsable pages](#browsable-pages)), `--revision ID` (see [Revision stamp](#revision-stamp)) and `--live` (see [Live metadata](#live-metadata)).

## What it reports

- **Tables**: each logical output with its physical name, scope, producing tasks and, when the registry knows it, description, declared grain and resolved columns (type, description, sensitivity).
- **Models**: grouped by the explicit `model` attribute of a `Train`, `Evaluate` or `Predict` task, with each task's id, role and alias. A model is never inferred from an output name, and no other metadata is dumped.
- **Lineage**: every read with its kind (`data`, `external`, `temporal`), provenance and producer.
- **Sensitivity coverage**: columns that are classified, unclassified or unknown (used but undefined).
- **Diagnostics** of the graph, and registry tables that no task produces.

## From a project description

`bricksmith catalog render --description project.json` builds the same tables, lineage and sources from a
[project description](project-description.md), with no task module and no `bricksmith.toml` needed. Models and graph
diagnostics come from bricksmith's own task classes, so a description carries neither; a task with no `path` lists no
source link.

## Browsable pages

`--pages DIR` writes Markdown pages instead of the single report:

- `DIR/index.md`: every schema with its table count, a **downstream index** (each table with its number of downstream consumers and upstream tables) and every external resource with the tasks that read it.
- `DIR/schemas/<catalog>.<schema>.md`: the tables of one logical scope with status, downstream count and description.
- `DIR/tables/<catalog>.<schema>.<table>.md`: description, physical name, status, grain and registry columns; the producing tasks with a link to each source file and line; upstream tables; external resources the producers read (found statically from `read_external`); and downstream consumers, grouped by consumer scope when there are more than ten.

Source links are relative to the page, so they work wherever the pages and the project sit in the same repository. `--workspace-url https://<workspace>` adds a Catalog Explorer link per table (the render itself stays offline; without the option no link is written). Characters outside letters, digits, `.`, `_` and `-` in a page name become `_`.

The pages are byte-identical for identical inputs. `tables/` and `schemas/` are generated: a page whose table or schema no longer exists is deleted there, and nothing else under `DIR` is touched. `--pages` cannot be combined with `--output` or JSON output.

## Column code pointers

With a project root (always the case for `--project`; never for `--description`) every registry column of a table points at the code that produces it: the first line of a producing task's source file that holds the column name as a whole word, else that task's declaration line. The table page's `Columns` grid shows it as a `path:line` link in a `Code` cell, and each JSON column gains `code: {task, path, line}`. Source files are read as text and never imported. The pointer is textual evidence in the producer, not column-level lineage: a name that is a common word may match an unrelated line. A table with no readable source has no pointer (`-` on the page, no `code` key in the JSON).

## Revision stamp

`--revision ID` writes `Revision: ID` on the index page (and the Markdown report) and a `revision` key in the JSON, so a published catalog can be checked against the commit it was built from. Without it nothing is stamped and the output stays byte-identical for identical inputs.

## Publication in CI

The project template ships a [`catalog.yml` recipe](template.md#ci-recipes) that renders the offline catalog on every push to `main` and uploads it as the workflow artifact `catalog-<sha>`. It never reads a workspace; live metadata stays this page's separate, opt-in `--live` layer.

## Live metadata

With `--live` (and the explicit `--profile`/`--target` of the run context) the catalog reads two things per table, both metadata only. A table that is missing or cannot be described is left out. Without `--live` nothing is read and the output is unchanged.

### Last writes

The task, run, plan fingerprint and code revision that produced the table's latest write, from one read-only `DESCRIBE HISTORY`, shown as a `last_write` entry in the JSON and a **Last writes** table in the Markdown. A table never written by bricksmith has none. See [Write provenance](writes.md#write-provenance).

### Table detail

Size in bytes, file count and partition columns, from one `DESCRIBE DETAIL` (table metadata only, never a data scan), shown as a `detail` entry in the JSON, a **Table details** table in the Markdown and on each table page.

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

`to_pages(report, source_root=..., workspace_url=...)` returns the pages as `{relative path: text}` without I/O, and `write_pages(directory, pages)` writes them; `bricksmith.catalogdocs.live.read_details(spark, physical_names)` reads the live detail for `build_catalog(..., details=...)`.

## Scope

Apart from the opt-in `--live` metadata reads, the catalog is derived from project files only.
