---
type: project
title: "Monitoring app evidence: free environment"
description: "Remote test evidence for the deployed monitoring workspace app (spec 200) on the free Databricks environment."
resource: "tests/remote/test_monitoring_app.py, tests/remote/fixtures/app_project/**"
timestamp: "2026-11-29T12:30:00-03:00"
audience: both
authority: current
---

# Monitoring app evidence: free environment

- Date: 2026-11-29
- Specification: spec 200 (epic 191), absorbing spec 158
- Environment: `free` (named profile, serverless compute, serverless SQL warehouse). The workspace host, profile and
  identity are intentionally not recorded (`<free-workspace-host>`).
- Command: `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free uv run --group remote pytest tests/remote/test_monitoring_app.py -q`
- Result: 1 passed on the final code (about 7 minutes)
- Versions: Databricks CLI 1.22.1, databricks-sdk 0.171.0, Python 3.12 (app runtime, installed by `uv sync`)

The test copies the fixture project, builds the wheel, deploys a bundle written in Python (job, stability dashboard,
monitoring app), runs the job, then calls the deployed app with the caller's own OAuth token. The guide is
[Declare the monitoring app](../../how-to/bundles-and-jobs.md#declare-the-monitoring-app).

## Scenario states

| Scenario | State | Note |
|---|---|---|
| bundle validate, deploy (schema, job, dashboard, app), second deploy with the app host | passed | |
| app install with `pyproject.toml` + `uv.lock` (no `requirements.txt`) on Python 3.12 | passed | the `requirements.txt` route is refused: the runtime is Python 3.11 |
| job run: drifted month opens an alert; views created | passed | |
| app answers with the caller's token (`/api/policy`, overview, alerts) | passed | needs `localhost:8000` in the allowed hosts |
| ignore through the app signs with the forwarded identity, not the form's author | passed | |
| mark through the app | passed | |
| reprocess through the app starts the job run | passed | started by the app's identity; the platform has no `jobs` user scope |
| next run honors the ignore (`accepted`), the mark and profiles the named periods | passed | |
| every dashboard dataset answers on the warehouse | passed | |
| teardown: bundle destroy, workspace folder, app deletion wait, schema | passed | verified by the test |
| the page driven in a browser | not run | the proof calls the API |

## Findings fixed by the run

- A job task read `bricksmith.toml` as synced: bundle variables are not substituted, so the proof writes literal names.
- Inside a runtime with no profile or host the runner now uses the ambient Spark session and SDK authentication.
- The text run summary named no error for a failed task; it now prints it. A failed task still ends the job `SUCCESS`.
- The platform proxy forwards `Host: localhost:8000`; the app needs it in `--allow-host`.
- The platform rejects a `jobs` user scope; the app's own identity starts the reprocess run.

## Cleanup

The test destroyed its bundle and verified the app, schema, job and dashboard were gone. One schema from an earlier
proof (created 2026-11-24, not owned by this run) was left untouched.
