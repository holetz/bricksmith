---
type: project
title: "Volume streaming evidence: free environment"
description: "Remote test evidence for streamed volume transfers, recursive listing and deletion (spec 299) on the free Databricks environment."
resource: "tests/remote/test_volumes.py"
timestamp: "2026-12-06T02:00:00-03:00"
audience: both
authority: current
---

# Volume streaming evidence: free environment

- Date: 2026-12-06
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Python 3.12, current `databricks-sdk` of the lockfile

## Commands and results

| Proof | Command | Result |
|---|---|---|
| Files API streaming, directories | `BRICKSMITH_TEST_ENV=free BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_volumes.py -k streamed -q` | 1 passed (about 87 s) |
| Offline contract | `uv run pytest tests/unit/io tests/unit/mlops/test_volume_paths.py -q` | passed |

## Scenario states

| Scenario | State | Note |
|---|---|---|
| `mkdir` of nested directories | passed | |
| Upload of a 100 MiB synthetic file through `upload_file` | passed | the first live run failed: the SDK probes `seekable()` on the stream; the reader now reports a one-pass stream |
| Download with matching size and SHA-256 | passed | |
| `list(recursive=True)` shows nested files and directories | passed | |
| Non-recursive delete of a non-empty directory refused; `delete(recursive=True)` | passed | |
| `/Volumes` filesystem client on compute | not run | proven offline on a temporary root only |
| Peak memory of the 100 MiB transfer | unproven | chunking is proven by a reader that sees no read above 1 MiB; process memory was not measured live |
| `ModelVolumePaths.ensure` live | not run | pure directory creation, proven offline; creation is refused outside dev environments |

## Cleanup

The test-owned schema fixture removed the schema and the managed volumes with verification (no
leftovers reported).
