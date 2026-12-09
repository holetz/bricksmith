"""The deployed monitoring app on the selected workspace: deploy, decide through the app, the next run honors it.

One scenario over a Python-defined bundle (job, stability dashboard, app): a drifted month opens an alert; through the
deployed app, with the caller's own OAuth token (the on-behalf-of path), an ignore, a mark and a reprocess are written;
the reprocess run folds them; every dashboard dataset is queried; the bundle is destroyed on every exit path.
"""
# ruff: noqa: PT018, S608 - dense assertions on run outcomes; SQL over a test-owned schema and ids the test read

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

from bricksmith.env import auth_settings
from bricksmith.monitor.stability.dashboard import dashboard_definition
from bricksmith.preflight import remove_owned_schema, unique_schema_name

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

FIXTURE = Path(__file__).parent / "fixtures" / "app_project"
ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 1800
BUNDLE_NAME = "bricksmith_app_fixture"
PERIODS = "2026-05..2026-06"
MARKED_PERIOD = "2026-04"


class Deployment:
    """A copy of the fixture project bound to one context, schema, warehouse and app name."""

    def __init__(self, directory: Path, context: ExecutionContext, schema: str, warehouse: str, app: str) -> None:
        self.directory, self.context, self.schema, self.warehouse, self.app = directory, context, schema, warehouse, app
        self.allow_host = "pending.invalid"

    def environment(self) -> dict[str, str]:
        # The selected profile is passed explicitly; inherited DATABRICKS_* settings never reach the CLI.
        base = {k: v for k, v in os.environ.items() if not k.startswith(("DATABRICKS_", "BUNDLE_VAR_"))}
        env = {**base, **auth_settings(self.context)}
        env.pop("DATABRICKS_SERVERLESS_COMPUTE_ID", None)
        env.update(
            BUNDLE_VAR_catalog=self.context.catalog or "",
            BUNDLE_VAR_schema=self.schema,
            BUNDLE_VAR_warehouse_id=self.warehouse,
            BUNDLE_VAR_app_name=self.app,
            BUNDLE_VAR_app_allow_host=self.allow_host,
        )
        return env

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["databricks", "bundle", *args, "-t", self.context.bundle_target or "ci"],
            cwd=self.directory,
            env=self.environment(),
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT,
        )

    def ok(self, *args: str) -> str:
        result = self.cli(*args)
        assert result.returncode == 0, f"{' '.join(args)} failed:\n{(result.stdout + result.stderr)[-2500:]}"
        return result.stdout

    def token(self) -> str:
        """Return the caller's own OAuth access token for the selected profile (explicit, never ``DEFAULT``)."""
        profile = self.context.profile or ""
        out = subprocess.run(
            ["databricks", "auth", "token", "--profile", profile, "-o", "json"],
            env=self.environment(),
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert out.returncode == 0, out.stderr[-500:]
        return str(json.loads(out.stdout)["access_token"])


def _build_project(directory: Path, catalog: str, schema: str) -> None:
    shutil.copytree(FIXTURE, directory, ignore=shutil.ignore_patterns("__pycache__", ".databricks"))
    dist = directory / "dist"
    built = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist), str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT,
    )
    assert built.returncode == 0, built.stderr[-800:]
    wheel_file = next(dist.glob("bricksmith-*.whl"))
    shutil.copy(wheel_file, directory / "app" / wheel_file.name)  # the app installs it from its own source directory
    for name, replacements in (
        ("bricksmith.toml", {"__WHEEL__": wheel_file.name, "__CATALOG__": catalog, "__SCHEMA__": schema}),
        ("app/pyproject.toml", {"__WHEEL__": wheel_file.name}),
        ("databricks.yml", {"__VENV__": str(ROOT / ".venv")}),
    ):
        path = directory / name
        path.write_text(
            _replace(path.read_text(encoding="utf-8"), replacements),
            encoding="utf-8",
        )
    # The Apps runtime installs with `uv sync` from pyproject.toml + uv.lock (no requirements.txt); the lock pins the
    # wheel just built, so it is written here, next to it, never committed.
    locked = subprocess.run(
        ["uv", "lock", "--python", "3.12"],
        cwd=directory / "app",
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT,
    )
    assert locked.returncode == 0, locked.stderr[-800:]


def _replace(text: str, replacements: dict[str, str]) -> str:
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def _warehouse(clients: Clients) -> str:
    """Return the id of a serverless SQL warehouse of the selected workspace."""
    found = [w for w in clients.workspace().warehouses.list() if getattr(w, "enable_serverless_compute", False)]
    assert found, "the selected workspace has no serverless SQL warehouse"
    return str(found[0].id)


@pytest.fixture
def monitoring_app_deployment(
    tmp_path: Path, remote_context: ExecutionContext, remote_clients: Clients
) -> Iterator[Deployment]:
    """Yield the project; teardown destroys the bundle and verifies nothing of the proof is left, on every path."""
    schema = unique_schema_name(remote_context.schema_prefix or "bricksmith_ci")
    app = f"bs-mon-{uuid.uuid4().hex[:8]}"
    directory = tmp_path / "project"
    _build_project(directory, remote_context.catalog or "", schema)
    current = Deployment(directory, remote_context, schema, _warehouse(remote_clients), app)
    workspace = remote_clients.workspace()
    try:
        yield current
    finally:
        destroy = current.cli("destroy", "--auto-approve")
        folder = f"/Workspace/Users/{workspace.current_user.me().user_name}/.bundle/{BUNDLE_NAME}"
        try:
            workspace.workspace.delete(folder, recursive=True)
        except Exception as error:  # noqa: BLE001 - an already removed folder is fine
            sys.stderr.write(f"workspace folder cleanup: {type(error).__name__}\n")
        deadline = time.monotonic() + 600  # an app is deleted asynchronously: wait for it to leave the list
        left_apps = [a.name for a in workspace.apps.list() if a.name == app]
        while left_apps and time.monotonic() < deadline:
            time.sleep(10)
            left_apps = [a.name for a in workspace.apps.list() if a.name == app]
        left = [s.name for s in workspace.schemas.list(catalog_name=remote_context.catalog or "")]
        leftovers = [name for name in left if (name or "") == schema]
        if leftovers:
            remove_owned_schema(workspace, remote_context.catalog or "", leftovers[0] or "")
        assert destroy.returncode == 0, destroy.stderr[-500:]
        assert not left_apps, f"the app survived destroy: {left_apps}"
        assert not leftovers, "the bundle schema survived destroy"


def _sql(clients: Clients, warehouse: str, statement: str) -> list[dict[str, Any]]:
    """Run one statement on the warehouse and return its rows as dicts (strings), failing on any non-success."""
    result = clients.workspace().statement_execution.execute_statement(
        warehouse_id=warehouse, statement=statement, wait_timeout="50s"
    )
    deadline = time.monotonic() + 300
    while result.status and str(result.status.state).endswith(("PENDING", "RUNNING")) and time.monotonic() < deadline:
        time.sleep(3)
        result = clients.workspace().statement_execution.get_statement(result.statement_id or "")
    assert result.status and str(result.status.state).endswith("SUCCEEDED"), (statement, result.status)
    names = [
        c.name or "" for c in (result.manifest.schema.columns if result.manifest and result.manifest.schema else [])
    ]
    rows = result.result.data_array if result.result and result.result.data_array else []
    return [dict(zip(names, row, strict=True)) for row in rows]


def _diagnose(clients: Clients, warehouse: str, scope: str, job_id: int) -> None:
    """Print what the run left in the schema and how each job task ended, before teardown removes them."""
    workspace = clients.workspace()
    shown = _sql(clients, warehouse, f"SHOW TABLES IN {scope}")
    sys.stderr.write(f"SCHEMA: {[r.get('tableName') for r in shown]}\n")
    for listed in workspace.jobs.list_runs(job_id=job_id):
        for task in workspace.jobs.get_run(run_id=listed.run_id or 0).tasks or []:
            out = workspace.jobs.get_run_output(run_id=task.run_id or 0)
            sys.stderr.write(f"TASK {task.task_key} {task.state} {out.error} {(out.logs or '')[-1500:]}\n")


def _app_log(monitoring_app_deployment: Deployment) -> None:
    """Print the app's own log (build, start or a refused request) before teardown removes the app."""
    logs = subprocess.run(
        [
            "databricks",
            "apps",
            "logs",
            monitoring_app_deployment.app,
            "--profile",
            monitoring_app_deployment.context.profile or "",
        ],
        env=monitoring_app_deployment.environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    lines = [ln for ln in (logs.stdout + logs.stderr).splitlines() if "[APP]" in ln or "[SYSTEM]" in ln]
    sys.stderr.write("APP LOG:\n" + "\n".join(lines)[-6000:] + "\n")


class AppClient:
    """The deployed app, called with the caller's own bearer token the way the workspace proxy expects."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    def call(self, method: str, path: str, body: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - the https URL of the app just deployed
            f"{self.url}{path}",
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as reply:  # noqa: S310
                return reply.status, json.loads(reply.read() or b"{}")
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                return error.code, json.loads(raw or b"{}")
            except ValueError:
                return error.code, {"raw": raw[:300].decode("utf-8", "replace")}

    def wait_ready(self, minutes: int = 6) -> tuple[int, dict[str, Any]]:
        deadline = time.monotonic() + minutes * 60
        status, body = 0, {}
        while time.monotonic() < deadline:
            status, body = self.call("GET", "/api/policy")
            if status == 200:
                return status, body
            time.sleep(10)
        return status, body


def test_decisions_made_in_the_deployed_app_are_honored_by_the_next_run(
    monitoring_app_deployment: Deployment, remote_clients: Clients
) -> None:
    workspace = remote_clients.workspace()
    scope = f"{monitoring_app_deployment.context.catalog}.{monitoring_app_deployment.schema}"
    monitoring_app_deployment.ok("validate")
    monitoring_app_deployment.ok("deploy")
    summary = json.loads(monitoring_app_deployment.ok("summary", "--output", "json"))
    assert summary["resources"]["jobs"]["stability_run"]["id"]

    # The app's host is known only once the app exists: redeploy with it, then start the app.
    url = str(workspace.apps.get(monitoring_app_deployment.app).url)
    monitoring_app_deployment.allow_host = urlsplit(url).netloc
    monitoring_app_deployment.ok("deploy")
    monitoring_app_deployment.ok("run", "stability_run")  # run 1: the drifted month opens an alert
    monitoring_app_deployment.ok("run", "monitoring")
    app = AppClient(url, monitoring_app_deployment.token())
    status, policy = app.wait_ready()
    if status != 200:
        _app_log(monitoring_app_deployment)
    assert status == 200, f"the deployed app did not answer: {status} {policy}"
    assert policy["policy"]["ignore_max_days"] == 90

    overview_status, overview = app.call("GET", "/api/overview")
    if overview_status != 200:
        _diagnose(
            remote_clients,
            monitoring_app_deployment.warehouse,
            scope,
            int(summary["resources"]["jobs"]["stability_run"]["id"]),
        )
    assert overview_status == 200, json.dumps(overview)
    datasets = overview["monitors"]["stability"]
    assert datasets, "the app lists no monitored dataset after the first run"
    dataset = str(datasets[0]["dataset"])
    alerts_status, alerts = app.call("GET", f"/api/stability/alerts?name={dataset}")
    assert alerts_status == 200 and alerts["alerts"], (alerts_status, alerts)
    alert_id = str(alerts["alerts"][0]["alert_id"])

    # The app signs every row with the forwarded identity, never with the form's author.
    ignore_status, ignored = app.call(
        "POST",
        "/api/stability/action",
        {"name": dataset, "alert_id": alert_id, "action": "ignore", "reason": "live proof", "days": "3",
         "author": "someone-else"},
    )  # fmt: skip
    assert ignore_status == 200, ignored
    assert ignored["action"]["author"] != "someone-else"
    mark_status, marked = app.call(
        "POST",
        "/api/stability/mark",
        {"name": dataset, "period": MARKED_PERIOD, "mark": "accepted", "reason": "live proof"},
    )
    assert mark_status == 200, marked
    reprocess_status, started = app.call("POST", "/api/stability/reprocess", {"periods": PERIODS})
    if reprocess_status != 200:
        _app_log(monitoring_app_deployment)
    assert reprocess_status == 200, started
    run_id = int(started["reprocess"]["run_id"])
    run = workspace.jobs.wait_get_run_job_terminated_or_skipped(run_id=run_id)
    assert run.state and str(run.state.result_state).endswith("SUCCESS"), run.state

    # The reprocess run is the next run: it folded the ignore, the mark and profiled the named periods.
    runs = _sql(
        remote_clients,
        monitoring_app_deployment.warehouse,
        f"SELECT periods_reprocessed FROM {scope}.stability_runs ORDER BY started_at DESC LIMIT 1",
    )
    assert PERIODS.split("..", maxsplit=1)[0] in (runs[0]["periods_reprocessed"] or ""), runs
    queue = _sql(
        remote_clients, monitoring_app_deployment.warehouse,
        f"SELECT effective_state FROM {scope}.stability_open_alerts WHERE alert_id = '{alert_id}'",
    )  # fmt: skip
    assert queue and queue[0]["effective_state"] == "accepted", queue
    results = _sql(
        remote_clients, monitoring_app_deployment.warehouse,
        f"SELECT DISTINCT `mark` FROM {scope}.stability_results WHERE period = '{MARKED_PERIOD}'",
    )  # fmt: skip
    assert [r["mark"] for r in results] == ["accepted"], results
    stored = _sql(
        remote_clients, monitoring_app_deployment.warehouse,
        f"SELECT author FROM {scope}.stability_actions WHERE alert_id = '{alert_id}'",
    )  # fmt: skip
    assert stored and all(r["author"] != "someone-else" for r in stored), stored

    # Every dashboard dataset answers on the warehouse (the dashboard itself is a deployed bundle resource).
    assert summary["resources"]["dashboards"]["stability"]["id"]
    for item in dashboard_definition(scope=scope)["datasets"]:
        _sql(remote_clients, monitoring_app_deployment.warehouse, "".join(item["queryLines"]))
