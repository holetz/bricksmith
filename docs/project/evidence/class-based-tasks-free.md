---
type: project
title: "Class-based tasks evidence: free environment"
description: "Remote test evidence for the class-based task changes (spec 182) on the free Databricks environment (spec 190)."
resource: "tests/remote/**"
timestamp: "2026-12-05T20:00:00-03:00"
audience: both
authority: current
---

# Class-based tasks evidence: free environment

- Date: 2026-12-05
- Specification: spec 190 (epic 267), proving the behaviour spec 182 shipped
- Environment: `free` (named profile, serverless compute). The workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`).
- Command: `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free uv run pytest tests/remote/test_storage.py tests/remote/test_evolution.py tests/remote/test_feature_store.py tests/remote/test_jobs.py -q`
- Result: 18 passed on the final code (about 18 minutes)

## Scenario states

| Scenario | State | Test |
|---|---|---|
| Class-declared write strategies (overwrite, static, slice, merge, append, SCD2, views) | passed | `test_storage.py` (8) |
| `CREATE TABLE` with declared checks and `cluster_by` | passed | `test_create_with_checks_then_added_check_and_clustering_evolution` |
| A check added by `ALTER` is enforced; a violating insert is refused | passed | same test, and the rename test in `test_evolution.py` |
| Clustering evolution: columns, `auto`, none | passed | same test (`set_clustering` plans applied and read back) |
| `FeatureTable` merge by closing, duplicate keys refused | passed | `test_feature_store.py` (2) |
| Workflow job tasks (condition, script, notebook, run-job) deploy, run in order and are destroyed | passed | `test_jobs.py` |
| `{{job.start_time.iso_date}}` is accepted in the deployed task parameters | passed | the ordered job ran green with it |
| `{{job.start_time.iso_date}}` resolves in UTC | unproven | the fixture tasks do not print the date, so the timezone was not observed |

## Defect found and fixed

The first live job run failed: the task module import raised `ValueError: PathFinder is not in list`,
because inside a Databricks task `sys.meta_path` does not list `PathFinder` itself and the loader
indexed it. The loader now falls back to the position just before its project finder
(`src/bricksmith/runner/loader.py`), with a unit test that removes `PathFinder` from the meta path.
After the fix the job passed.

## Cleanup

Tests used unique test-owned schemas and the bundle was destroyed on teardown. An earlier aborted run
(parallel pytest processes sharing one temp root) left a bundle deployment that the next run's teardown
removed; no resource of this proof remained afterwards.
