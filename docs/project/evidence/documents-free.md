---
type: project
title: "Versioned documents evidence: free environment"
description: "Remote test evidence for publishing an issued document version to a volume without overwriting it (spec 314) on the free Databricks environment."
resource: "tests/remote/test_documents.py"
timestamp: "2026-12-06T12:05:00-03:00"
audience: both
authority: current
---

# Versioned documents evidence: free environment

- Date: 2026-12-06
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Python 3.12, current `databricks-sdk` of the lockfile

## Commands and results

| Proof | Command | Result |
|---|---|---|
| Publish to a managed volume | `BRICKSMITH_TEST_ENV=free BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_documents.py -q` | 1 passed (about 15 s) |
| Offline contract | `uv run pytest tests/unit/documents -q` | passed |

## Scenario states

| Scenario | State | Note |
|---|---|---|
| Citations of a synthetic document checked against a temporary git history | passed | runs locally; git needs no workspace |
| Preview writes nothing to the volume | passed | |
| `publish` stores the document and `manifest.json` (sha256, revision) through the Files API | passed | |
| Publishing the same bytes again is `unchanged` | passed | |
| Other bytes for the same version are refused and the stored file is untouched | passed | |
| `/Volumes` filesystem client on compute | not run | proven offline on a temporary root only |
| `documents publish` CLI against the workspace | not run | the CLI path is proven offline with the filesystem client; the live run drives the same library calls |

## Cleanup

The test-owned schema fixture removed the schema and the managed volume with verification (no
leftovers reported).
