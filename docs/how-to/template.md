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
files and nothing else. It ships no hooks, scripts, copier `_tasks`, `_migrations` or extensions, so
rendering or updating a project executes nothing from the template. Its only CI surface is the four
workflow recipes below, which run in the generated project's own CI, never at render time.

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

- `pyproject.toml` — exactly one runtime dependency, `bricksmith[bundle]==<library version>`, and `pytest` as a dev group.
- `bricksmith.toml` — logical-to-physical catalog and schema mappings (identity by default), the
  `[hygiene]` table (the declared top-level folders and the size cap per tracked file), and the
  `[bundle]` and `[jobs.example]` declaration of one serverless job over the two example tasks.
- `databricks.yml` — the bundle name and a `dev` target; the resources come from `bricksmith.toml`.
- `catalogs/<catalog>/<schema>/source.py` and `downstream.py` — synthetic tasks built on the public
  `Task` base; the downstream one reads the source output, so the graph has one edge.
- `registry/columns.toml` — the registry the example tables use; table names match the tasks.
- `tests/unit/test_project.py` — offline checks that the tasks are discovered, the registry validates and,
  once the project is a git repository, the [repository hygiene check](hygiene.md) passes.
- `.github/workflows/` — the [CI recipes](#ci-recipes): `pull-request.yml`, `nightly.yml`, `catalog.yml`, `deploy.yml`,
  `genie-benchmarks.yml` and `routines.yml`.
- `.env.example` and `.gitignore` — `.env` is ignored and never rendered; it survives updates.
- `.copier-answers.yml` — the saved answers, which `copier update` needs.
- `CLAUDE.md` — only with `agent_integration=claude`: pointers to the CLI and public contracts.
  The Claude Code plugin is planned and installed separately; no skill body is copied.

## CI recipes

Each recipe is a static workflow, edited like any other file and merged by `copier update`. `.github` is declared in
the `[hygiene]` folders. Workspace hosts and credentials are never rendered: the deploy recipe reads
`DATABRICKS_HOST` from the environment's variables and `DATABRICKS_TOKEN` from its secrets.

- **`pull-request.yml`** — `ruff check`, `ruff format --check`, `pyright`, the tests the diff affects
  (`bricksmith tasks affected --base origin/<base> --only tests`, falling back to the whole suite when the selection
  is empty), then an offline plan: `bricksmith bundle validate` and `bricksmith run plan`, which read no workspace.
- **`nightly.yml`** — a schedule and manual dispatch that run the whole suite under pytest-cov. The suite-time budget
  is `SUITE_BUDGET_SECONDS`, enforced with `timeout`; the coverage ratchet is `fail_under` in `pyproject.toml`, and a
  run that clears it by more than two points warns so the floor is raised, never lowered silently.
- **`catalog.yml`** — on every push to `main` (and manual dispatch) it renders the [offline catalog](catalog.md) with
  `bricksmith catalog render --registry registry/columns.toml --pages catalog-site --revision <sha>` and uploads the
  pages as the artifact `catalog-<sha>`. Column pages link their code, the index carries the revision, and no workspace
  is read; live metadata is the separate `--live` layer.
- **`deploy.yml`** — manual dispatch with a `target`, run inside the protected environment of the same name: the schema
  guard against the previous commit, `bundle plan --save`, then `bundle apply`, which only previews unless the `apply`
  input is set. A plan that deletes or recreates a resource fails unless `allow_destroy` is set. The plan is saved to
  `$RUNNER_TEMP/deploy-plan.json`, outside the checkout, and the checkout fetches the full history: the
  [deploy guard](bundles-and-jobs.md#deploy-guard) refuses a tree with untracked files and must find the deployed
  revision among the head's ancestors. The rendered `.gitignore` also ignores a `deploy-plan.json` saved locally.
- **`genie-benchmarks.yml`** — on a pull request, `bricksmith tasks affected --only genie_spaces` selects the Genie
  agents the diff touches; each one is rehearsed with `bundle genie-rehearse --apply` (label `pr-<number>`, revision
  the head commit) inside the `genie-rehearsal` environment, whose `DATABRICKS_HOST` variable, `DATABRICKS_TOKEN`
  secret and `GENIE_REHEARSAL_TARGET` variable select the workspace and target. A regression fails the check; the
  stored runs are uploaded as the `genie-benchmarks` artifact. Nothing runs when no agent is affected. See
  [Genie spaces as code](genie-spaces.md#benchmark-in-ci-and-on-a-schedule).

- **`routines.yml`** — a daily schedule and manual dispatch that run the project's due [routines](routines.md): it
  restores the run ledger from the workflow cache, runs `bricksmith platform sync` and `bricksmith routine run --due`,
  then `bricksmith routine status --fail-on-overdue`, and saves the ledger even when a step failed. A failed routine
  and an overdue one both fail the job. It runs in the `routines` environment, which carries the same
  `DATABRICKS_HOST` variable and `DATABRICKS_TOKEN` secret as the deploy recipe, and the run step adds the library's `sdk`
  and `spark` extras for that step only. The rendered `bricksmith.toml` declares
  `platform-impact` weekly and `finops` and `governance-drift` daily but disabled until their inputs exist.

After the first push, `bricksmith ci doctor` asks GitHub whether the pull-request check is actually required on the
protected branch; see [CI doctor](ci-doctor.md).

The template test runs the lint, format, type and offline-plan commands on a real render. The deploy and Genie
benchmark recipes' live runs need a workspace and stay unproven here.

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

The pin names the version this repository builds, and a test fails when the template and
`pyproject.toml` disagree. Until that version is on an index you use, build the wheel from a
checkout of this repository (`uv build`) and point the project at its directory
(`uv sync --find-links <dir-with-the-wheel>`), and copy the wheel into the project's `dist/`
for the job. No public index availability is claimed. The [quickstart](../tutorials/quickstart.md)
walks the whole route, from the wheel to a deployed job.

## Acceptance still open

Static checks and a real copier run prove the template renders, renders deterministically and
updates an edited project; a contract test installs the built wheel into a rendered project and
plans it offline. Deploying, running and cleaning up a rendered project on Databricks is recorded
in the [evidence](../project/evidence/template-copier.md). Template tags and marketplace
publication are separate release steps.

The unit tests in `tests/unit/template/` check the static rules and run the real copier render
and update proof. `copier` is in the development dependency group, so `uv sync` installs it and
the gate and CI run those tests. A checkout without the development group (so no `copier` on
`PATH`) skips the five copier tests, and that proof then counts as not run.
