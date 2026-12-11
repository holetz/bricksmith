---
type: tutorial
title: "Quickstart: from a built wheel to a deployed job"
description: "One sequence from building the library wheel to a rendered project, an offline plan, a deploy and a run of its job on your Free Edition workspace."
resource: "template/**"
timestamp: "2026-12-11T12:00:00-03:00"
audience: both
authority: current
---

# Quickstart

This page takes you from a checkout of this repository to a job of your own project running on a Databricks
workspace. It is separate from the five-lesson [learning path](index.md): the lessons teach each idea on the
bundled examples, this page runs the whole route once on the [project template](../how-to/template.md).

You need `uv`, `copier` (`uv tool install copier`), the Databricks CLI, and, for steps 7 and 8, a Free Edition
workspace with a profile in your Databricks configuration. Steps 1 to 6 need no workspace. The library is not on
a package index, so the project installs it from the wheel you build in step 1; the template pins the library
version this checkout builds, so the two always agree.

## 1. Build the wheel

From the library checkout:

```bash
uv build --wheel --out-dir ../wheels
```

Expect `Successfully built ../wheels/bricksmith-<version>-py3-none-any.whl`.

## 2. Render the project

```bash
copier copy --defaults ./template ../my-project
```

Without `--defaults` copier asks five questions; none is a host, a profile or a secret.

## 3. Install it

In the new project, put the wheel where the job will find it (`dist/`, the `[bundle] wheel` of `bricksmith.toml`)
and install the pinned library from the same wheel:

```bash
cd ../my-project
mkdir dist && cp ../wheels/bricksmith-*.whl dist/
uv sync --find-links ../wheels
```

## 4. Check the setup

```bash
uv run bricksmith doctor
```

Each line is `ok`, `skipped` or `failed` with the fix. Without a profile the authentication check is `skipped`.

## 5. List the tasks

```bash
uv run bricksmith tasks list
```

You see the two example tasks, `customer_spend` and `customer_spend_band`, under the `main` catalog and the
`demo` schema.

## 6. Plan offline

```bash
uv run bricksmith run plan
uv run bricksmith bundle validate
uv run bricksmith run apply --dry-run --report report.json
```

The plan orders the two tasks by their dependency; `bundle validate` builds the bundle resources from
`bricksmith.toml` (the `example` job over those two tasks) and exits 0. The dry run writes the run report that
step 8 reads. Nothing here touches a workspace.

## 7. Review, then deploy

```bash
uv run bricksmith --profile <profile> bundle plan --save deploy-plan.json
uv run bricksmith --profile <profile> bundle apply deploy-plan.json
uv run bricksmith --profile <profile> bundle apply deploy-plan.json --apply
```

`bundle plan` only reads. `bundle apply` previews until you add `--apply`, and refuses when the workspace
changed since the plan was saved. The [bundles lesson](bundles-from-python.md) explains both.

## 8. Run the job and read the report

```bash
databricks bundle run example --target dev --profile <profile>
uv run bricksmith ops report --report-in report.json
```

The first command starts the deployed `example` job and waits for it; the job tasks run on serverless compute.
The second renders the run report written in step 6, with the diagnosis and recovery commands a failed task
would carry.

## Clean up

```bash
databricks bundle destroy --target dev --profile <profile>
```

This deletes the job and the schema the bundle created. Rendered projects update later with `copier update`;
see [the template guide](../how-to/template.md).

Next: [the how-to guides](../how-to/index.md), one capability per page.
