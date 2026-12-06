---
type: project
title: "Workspace code backup evidence: free environment"
description: "Remote test evidence for archiving workspace code folders to a volume (spec 316) on the free Databricks environment."
resource: "tests/remote/test_code_backup.py"
timestamp: "2026-12-06T11:40:00-03:00"
audience: both
authority: current
---

# Workspace code backup evidence: free environment

- Date: 2026-12-06
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Python 3.12, current `databricks-sdk` of the lockfile

## Commands and results

| Proof | Command | Result |
|---|---|---|
| Backup of a throwaway workspace folder | `BRICKSMITH_TEST_ENV=free BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_code_backup.py -q` | 1 passed (about 18 s) |
| Offline contract | `uv run pytest tests/unit/ops/test_code_backup.py tests/unit/ops/test_code_backup_cli.py -q` | passed |

## Scenario states

| Scenario | State | Note |
|---|---|---|
| Non-recursive workspace listing walked by bricksmith, hidden folder pruned | passed | `.hidden/` skipped with reason `hidden` |
| Workspace file kept by extension; binary file skipped (`extension`) | passed | |
| Python notebook exported as source and archived as `flow.py` | passed | content checked inside the archive |
| Preview writes nothing to the volume | passed | |
| Archive written to `<volume>/proof/<date>/<folder>.tgz`, downloaded with matching SHA-256 | passed | |
| Databricks Git folder skipped by default | not run | creating a Git folder needs a remote repository; proven offline |
| Size cap on exported bytes | not run | proven offline |
| `ops backup-code` CLI against the workspace | not run | the CLI wraps the same functions; proven offline with a fake workspace |

## Cleanup

The test deleted the archive directory, the workspace folder (recursive delete) and the managed volume; the
test-owned schema fixture removed the schema with verification (no leftovers reported).
