# Tests

Each first-level directory is one proof layer; `tests/conftest.py` derives the layer marker from the path, and
`tests/fixtures/` holds the fixtures shared across modules, one module per layer.

| Layer | What it proves |
| --- | --- |
| `unit` | In-process behavior of the library: pure logic, CLI, planning and execution on temporary trees, and local Spark parity where pyspark is available. |
| `contract` | Repository-facing contracts: packaging, the leak gate, the operation scripts, the quenching configuration and the plugin bundle. |
| `jvm` | The JVM feature kernel on a classic local Spark session (`uv run --isolated --with pyspark==4.0.1 pytest tests/jvm`). |
| `remote` | Behavior on a real Databricks workspace; opt-in with `BRICKSMITH_RUN_REMOTE_TESTS=true` (see `docs/project/databricks-tests.md`). |

A docs-only task selects the tests that guard the repository's own documentation (the `docs/` bundle pages and
indexes, the tutorials, the code standards and the changelog fragments) with the `docs` marker:
`uv run pytest tests/unit -q -m docs`. A new test of the repository's docs carries `pytestmark = pytest.mark.docs`.
Avoid `-k "doc..."` substrings for this: they also match unrelated tests, such as the Docker PostgreSQL one.

A test that serves an app uses `tests/fixtures/local_server.py`: a harness inherits `Served` and calls `hold_port()`
before it builds the app; any other test uses `LocalServer`. The port is held from its choice to the end of the server,
so a parallel test cannot take it. `tests/contract/test_local_ports.py` refuses any other way to choose a port and names
the exceptions with their reasons.

CI runs the suite in random order under coverage; the floor is `[tool.coverage.report] fail_under` in
`pyproject.toml`, and `.coverage-floor.json` records the per-root ratchet.

Each pytest process works in its own `run-<pid>-*` directory under a per-checkout root in the system temp
directory, and deletes that directory (and the root, once empty) when it finishes, pass or fail. To keep the trees
for inspection, pass `--basetemp <dir>` or set `BRICKSMITH_KEEP_PYTEST_TMP=1`; directories left by crashed runs are
pruned after 24 hours.

<!-- quenching-proof-readme-start -->
<!-- quenching-proof-readme-sha256 5de0f97bf5d2d775067dec41b7a8949b90423cd34835d74c1800768856e5a704 -->
## Declared proof layers

### contract
- Proves: the `contract` proof contract declared by the target.
- Marker: `contract`
- Reach: tree
- Budget: 300
- Required: yes
- Fixture modules: `fixtures/app_browser.py`, `fixtures/jvm.py`, `fixtures/portal_browser.py`, `fixtures/portal_work.py`, `fixtures/remote.py`, `fixtures/unit.py`

### jvm
- Proves: the `jvm` proof contract declared by the target.
- Marker: `jvm`
- Reach: session
- Budget: 600
- Required: no
- Fixture modules: `fixtures/app_browser.py`, `fixtures/jvm.py`, `fixtures/portal_browser.py`, `fixtures/portal_work.py`, `fixtures/remote.py`, `fixtures/unit.py`

### remote
- Proves: the `remote` proof contract declared by the target.
- Marker: `remote`
- Reach: workspace
- Budget: 3600
- Required: no
- Fixture modules: `fixtures/app_browser.py`, `fixtures/jvm.py`, `fixtures/portal_browser.py`, `fixtures/portal_work.py`, `fixtures/remote.py`, `fixtures/unit.py`

### unit
- Proves: the `unit` proof contract declared by the target.
- Marker: `unit`
- Reach: session
- Budget: 120
- Required: yes
- Fixture modules: `fixtures/app_browser.py`, `fixtures/jvm.py`, `fixtures/portal_browser.py`, `fixtures/portal_work.py`, `fixtures/remote.py`, `fixtures/unit.py`

### Declared cost contract
- Temp root: `isolated` — outside the repository, removed when the run ends
- Workers: `1`
- Task scope: `uv run pytest tests/unit`
- Close scope: `uv run pytest tests/unit tests/contract -m 'not slow'`
- CI scope: `uv run coverage run -m pytest --random-order`
<!-- quenching-proof-readme-end -->
