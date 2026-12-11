---
type: how-to
title: "Context and command line"
description: "How the immutable execution context and the command line select one explicit Databricks environment."
resource: "src/bricksmith/context.py, src/bricksmith/cli/**"
timestamp: "2026-10-13T22:30:31-03:00"
audience: both
authority: current
---

# Context and command line

Every remote operation receives an immutable `ExecutionContext`. Nothing reads a global profile,
and importing bricksmith never loads `.env` or contacts Databricks.

## Precedence

For each setting, the first non-blank value wins:

1. Explicit arguments (`--env`, `--profile`, `--target`, or keyword arguments in Python).
2. Process environment (`BRICKSMITH_*`).
3. A dotenv file loaded explicitly (`--env-file .env`, or `load_dotenv(path)` in Python).
4. Project defaults.

`BRICKSMITH_TEST_ENV` selects the environment (`free` unless set). Only that environment's
`BRICKSMITH_<ENV>_*` fields are read. `BRICKSMITH_TARGET` names the bundle target and never picks
the workspace. See [.env.example](../../.env.example) and the
[test setup](../project/databricks-tests.md).

## Authentication rules

- With a profile, exported `DATABRICKS_HOST`, `DATABRICKS_TOKEN`, `DATABRICKS_CLIENT_ID` and
  `DATABRICKS_CLIENT_SECRET` are rejected instead of mixed in.
- With only an expected host (CI), an exported host must match it.
- A profile missing from the Databricks config file is an error; `DEFAULT` is never substituted.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | unexpected failure |
| 2 | usage error |
| 3 | configuration, authentication or missing extra |
| 4 | invalid input |
| 5 | a run finished with failed or blocked tasks |
| 6 | the Databricks platform refused or failed a call |

Exit 1 is a bug in bricksmith; report it. A Databricks SDK exception is never exit 1: it is translated
to a stable `code` so scripts can branch on the cause.

| `code` | Exit | Cause |
|---|---|---|
| `platform_unauthenticated` | 3 | the token or credentials were rejected |
| `platform_permission_denied` | 6 | a grant is missing |
| `platform_not_found` | 6 | the workspace object does not exist |
| `platform_unavailable` | 6 | rate limited, unavailable, timed out or an internal platform error |
| `platform_error` | 6 | any other platform error |

With `--json`, errors are written to stderr as `{"error": {"code": ..., "message": ...}}`. A failing
MCP tool carries the same `code` in `structuredContent.error`.

## Examples

```bash
bricksmith context show                                   # offline, nothing is contacted
bricksmith context show --json --env-file .env --env corporate
bricksmith --target ci context show --profile bricksmith-free
```

```python
from bricksmith.clients import Clients
from bricksmith.context import resolve_context
from bricksmith.env import load_dotenv

ctx = resolve_context(dotenv=load_dotenv(".env"), catalogs={"raw": "raw_dev"})
spark = Clients(ctx).spark()  # needs: pip install 'bricksmith[spark]'
```

Pass `providers={"spark": fake_factory}` to `Clients` in unit tests.
