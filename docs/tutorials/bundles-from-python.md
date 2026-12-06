---
type: tutorial
title: "Bundles from Python"
description: "How a Databricks bundle gets its resources from Python code instead of YAML, and how to review a deploy before applying it."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# 3. Bundles from Python

A [Databricks Asset Bundle](https://docs.databricks.com/aws/en/dev-tools/bundles/) is the deploy unit: a folder
with a `databricks.yml` that the Databricks CLI uploads and turns into workspace resources (jobs, schemas,
volumes, apps). Deploying a bundle is what the previous lesson's Connect run never did.

## Python instead of YAML

bricksmith writes no resource YAML. `databricks.yml` keeps only the bundle name, variables and targets, and
points at a Python loader; the CLI calls it at deploy time and the loader builds every resource from the task
files and `bricksmith.toml`:

```yaml
# databricks.yml
bundle:
  name: my_project
python:
  venv_path: .venv
  resources:
    - "bricksmith.dab:load_resources"
targets:
  dev:
    mode: development
```

This needs the `bundle` extra and a Databricks CLI of the same version as `databricks-bundles`. Because the
resources come from code, a renamed task or a new job cannot drift from a hand-edited YAML copy. The reason is
recorded in [decision 0002](../decisions/0002-native-python-bundle-resources.md).

## Inspect resources offline

`bricksmith.toml` declares what the bundle should contain. Copy an example to a scratch folder and give it a
`[bundle]` section and one job:

```toml
# bricksmith.toml
[bundle]
wheel = "dist/bricksmith-*.whl"   # the dependency every bricksmith task installs

[jobs.monthly]
select = ["demo.ml.customer_snapshots", "demo.ml.customer_features"]
schedule = "0 0 3 1 * ?"
timezone = "UTC"
```

Then look at what the loader would build, without a workspace:

```bash
uv run bricksmith bundle validate --project <scratch copy>          # counts and diagnostics; exit 4 on errors
uv run bricksmith bundle resources --project <scratch copy> --json  # the full resource snapshot
```

The snapshot lists the `demo` catalog (referenced, not managed), the `demo.ml` schema and the `monthly` job with
its two tasks. Remove `[bundle] wheel` and validation reports `missing_wheel`: a job of bricksmith tasks needs
the wheel that carries the library.

## Review, then apply

A deploy changes a workspace, so it is two steps. Run them from the bundle root (the folder with
`databricks.yml`) against the Free environment:

```bash
uv run bricksmith bundle plan --env-file .env --env free --target dev --save deploy-plan.json   # read-only
uv run bricksmith bundle apply deploy-plan.json --env-file .env --env free                     # preview
uv run bricksmith bundle apply deploy-plan.json --env-file .env --env free --apply             # deploy
```

`bundle plan` asks the CLI what would be created, changed, deleted or recreated and fails (exit 4) on a delete
unless you pass `--on-destroy`. `bundle apply` only previews until you add `--apply`, and refuses if the
workspace changed since the plan was saved. The [bundles guide](../how-to/bundles-and-jobs.md) covers schemas,
volumes, targets and per-target names. A trial deploy on Free is yours to remove afterwards
(`databricks bundle destroy --target dev`).

Next: [Repository layout](repository-layout.md)
