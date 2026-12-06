---
type: project
title: "Power BI publish evidence: unproven live"
description: "Evidence for Power BI report publish, versioned artifacts and the wait-for-refresh helper (spec 313, epic 281): proven offline, live proof unproven without a Power BI tenant."
resource: "src/bricksmith/powerbi/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# Power BI publish evidence: unproven live

- Date: 2026-12-06
- Environment: none live. The free Databricks environment has no Power BI tenant, workspace or service principal, so
  no request reached the Power BI service.

## Scenario states

| Scenario | State | Note |
|---|---|---|
| Dry run sends no request, reads no secret and writes no artifact | proven offline | `tests/unit/powerbi/test_cli.py` |
| `--apply` stores the artifact, uploads one multipart file part and polls the import to `Succeeded` | proven offline | fake transport; `test_cli.py`, `test_client_upload.py`, `test_publish.py` |
| A failed import and an import timeout fail the command | proven offline | `test_publish.py`, `test_cli.py` |
| Artifact versions with manifest, sha256 and pointer, never overwritten, identical bytes reused | proven offline | temporary directories; `test_artifacts.py` |
| Wait for refresh: completed returns, 409 warns and follows, failed/cancelled/disabled raise, timeout raises | proven offline | injected clock and sleep; `test_refresh.py` |
| Live upload to a Power BI workspace | unproven | needs a Power BI tenant and a service principal with workspace access |
| Live refresh of a semantic model from a job task | unproven | same reason |
| Artifacts written to a `/Volumes/...` path on a cluster | unproven | a filesystem write; not run on a cluster for this spec |

## Cleanup

Nothing was created outside temporary test directories.
