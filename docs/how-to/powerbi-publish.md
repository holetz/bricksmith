---
type: how-to
title: "Power BI publish, report artifacts and refresh tasks"
description: "How to publish a Power BI report file with a service principal behind --apply, keep every published file as a versioned artifact with a manifest, sha256 and pointer file, and wait for a semantic model refresh inside a job task."
resource: "src/bricksmith/powerbi/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# Power BI publish, report artifacts and refresh tasks

`bricksmith.powerbi` delivers Power BI work from a project: it publishes a report file to a workspace, keeps each
published file as an immutable artifact version, and refreshes a semantic model from a job task, failing the task when
the refresh fails. It uses only the standard library and is never loaded by `import bricksmith`. The service principal
and its token flow are the same as the portal's [BI screen](portal-bi.md).

## Publish a report file

```bash
export POWERBI_CLIENT_SECRET=…        # the service principal's secret; never on the command line
bricksmith powerbi publish reports/sales.pbix \
  --workspace-id <workspace id> --name "Sales overview" \
  --tenant-id <tenant id> --client-id <client id> \
  --artifacts artifacts/powerbi
```

Without `--apply` this is a **dry run**: it reads the file and the artifact root, prints the size, the sha256, the
conflict mode and the artifact version it would create, and exits 0. No secret is read, no request is sent and nothing
is written. Add `--apply` to publish: the secret is read from `--secret-env` (default `POWERBI_CLIENT_SECRET`) before
anything else, the file is stored as an artifact version, uploaded through the workspace's imports endpoint, and the
import is polled until it succeeds (`--timeout`, default 600 seconds).

| Option | Meaning |
| --- | --- |
| `--conflict` | `CreateOrOverwrite` (default) replaces or creates the report, `Overwrite` replaces an existing one only, `Abort` refuses when one exists |
| `--artifacts DIR` | store the file as a new artifact version under `DIR` before the upload |
| `--artifact-name` | the artifact's name under `DIR` (default: the file's stem) |
| `--json` | the plan (dry run) or the import result as JSON |

A refused upload, a failed import (with the service's error code) or a timeout exits 5 (`publish_failed`); a missing
secret exits 3. The secret never appears in the output or an error.

From Python, `plan_publish(...)` returns the same plan and `publish(client, plan)` performs it with a
`bricksmith.portal.bi.powerbi.PowerBI` client; `publish` refuses a plan whose file changed since it was made.

## Versioned artifacts

Every stored file is a version that is never overwritten:

```text
artifacts/powerbi/sales/v1/sales.pbix
artifacts/powerbi/sales/v1/manifest.json     # name, version, file, size, sha256, created, source
artifacts/powerbi/sales/v2/...
artifacts/powerbi/sales/LATEST               # "v2": the newest version
```

Storing a file whose sha256 equals the newest version's reuses that version instead of adding a copy. A version
directory is created exclusively, so a rerun or a concurrent store fails rather than overwrite one. The artifact root is
any filesystem path: a local directory, or a `/Volumes/...` path when the code runs on Databricks. Read versions back
with `bricksmith.powerbi.artifacts.latest(root, name)` and `versions(root, name)`.

## Refresh a semantic model from a job task

`wait_for_refresh` triggers a refresh and polls the model's refresh history until that refresh is final. Call it from
an ordinary task so the refresh is a step of the job, after the tasks that write its tables:

```python
import os

from bricksmith.portal.bi.powerbi import PowerBI
from bricksmith.powerbi.refresh import wait_for_refresh
from bricksmith.tasks import Task


class RefreshSalesModel(Task):
    after = ("sales_summary",)

    def run(self, ctx):
        client = PowerBI(
            workspace_id="<workspace id>",
            model_ids=["<dataset id>"],
            tenant_id="<tenant id>",
            client_id="<client id>",
            secret=lambda: os.environ["POWERBI_CLIENT_SECRET"],
        )
        return wait_for_refresh(client, "<dataset id>", poll_seconds=30, timeout_seconds=3600).payload()
```

- A refresh **already running** (HTTP 409) is a warning in the log: the wait follows that refresh instead of failing,
  and the result carries `already_running=True`.
- A refresh that ends `failed`, `cancelled` or `disabled` raises `RefreshFailed` with the service's error, so the task
  fails and its dependents are blocked.
- A refresh not final within `timeout_seconds` raises `RefreshTimeout`; keep it below the job's own timeout.
- The refresh that was newest before the trigger is never mistaken for the new one.

## What has been proven

The request shapes, the dry run, artifact versioning and the refresh outcomes are proven offline with a fake HTTP
transport (`tests/unit/powerbi/`). A live publish and refresh need a Power BI tenant, which the free Databricks
environment does not have; see [the evidence page](../project/evidence/powerbi-publish.md).
