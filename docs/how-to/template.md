---
type: how-to
title: "Project template"
description: "How to start a bricksmith project from the static copier template and update it later without losing local edits."
resource: "template/**"
timestamp: "2026-12-05T23:30:00-03:00"
audience: both
authority: current
---

# Project template

`template/` is a [copier](https://copier.readthedocs.io/) template for a new bricksmith data
project ([decision 0005](../decisions/0005-copier-template.md)). It is **static**: it renders
files and nothing else. It ships no hooks, scripts, CI workflow, copier `_tasks`, `_migrations`
or extensions, so rendering or updating a project executes nothing from the template.

## Render a project

```bash
copier copy <path-or-url-to-this-repository>/template my-project
```

copier asks five questions. None is a secret: workspace hosts, profile names and credentials
are local configuration and are never answers.

| Question | Values | Effect |
|---|---|---|
| `project_name` | lowercase letters, digits, hyphens | project name in `pyproject.toml` and the README |
| `logical_catalog` | `main` by default | the `catalogs/<catalog>/` folder and the registry tables |
| `logical_schema` | `demo` by default | the schema folder of the example tasks |
| `scope_layout` | `shared` or `dedicated` | one schema for both tasks, or `<schema>_data` and `<schema>_ml` |
| `agent_integration` | `none` or `claude` | `claude` adds a short `CLAUDE.md` of pointers |

## What is rendered

- `pyproject.toml` — exactly one runtime dependency, `bricksmith==0.1.0`, and `pytest` as a dev group.
- `bricksmith.toml` — logical-to-physical catalog and schema mappings (identity by default) and the
  `[hygiene]` table: the declared top-level folders and the size cap per tracked file.
- `catalogs/<catalog>/<schema>/source.py` and `downstream.py` — synthetic tasks built on the public
  `Task` base; the downstream one reads the source output, so the graph has one edge.
- `registry/columns.toml` — the registry the example tables use; table names match the tasks.
- `tests/unit/test_project.py` — offline checks that the tasks are discovered, the registry validates and,
  once the project is a git repository, the [repository hygiene check](hygiene.md) passes.
- `.env.example` and `.gitignore` — `.env` is ignored and never rendered; it survives updates.
- `.copier-answers.yml` — the saved answers, which `copier update` needs.
- `CLAUDE.md` — only with `agent_integration=claude`: pointers to the CLI and public contracts.
  The Claude Code plugin is planned and installed separately; no skill body is copied.

## Set up and update

```bash
uv sync
uv run bricksmith tasks list
uv run bricksmith registry check
uv run bricksmith hygiene check
uv run pytest
```

`copier update` merges later template changes into the project, keeps edited tasks and the local
`.env`, and reports conflicts for you to resolve. Update needs a template reference (a git tag):
`copier update --vcs-ref <tag>`.

## Private wheel route

The pin `bricksmith==0.1.0` names the first release. Until that version is on an index you use,
build the wheel from a checkout of this repository (`uv build`) and point the project at its
directory (`uv sync --find-links <dir-with-the-wheel>`) or install the file with
`uv pip install <wheel>`. No public index availability is claimed.

## Acceptance still open

Static checks and a real copier run prove the template renders, renders deterministically and
updates an edited project; they do not close the template acceptance of the library epic. Still
not proven: installing the pinned library from a release wheel into a rendered project, and
deploying, running and cleaning up a rendered project on Databricks. Template tags and
marketplace publication are separate release steps. See the
[evidence](../project/evidence/template-copier.md).

The unit tests in `tests/unit/template/` check the static rules and run the real copier render
and update proof. `copier` is in the development dependency group, so `uv sync` installs it and
the gate and CI run those tests. A checkout without the development group (so no `copier` on
`PATH`) skips the five copier tests, and that proof then counts as not run.
