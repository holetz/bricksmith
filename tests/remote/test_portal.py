"""The portal against the selected free workspace, end to end in Chromium.

``bricksmith portal serve --json`` runs as a subprocess over a temporary project: a ``bricksmith.toml`` with
the explicit profile and warehouse, a temporary git repository with a ``quenching`` store branch (the git-store
fallback: no launcher resolves), and a disposable schema with one table plus one disposable job, both created and
destroyed here. Every registered panel is opened in Chromium through the one-use nonce link; the states, timings,
console errors and screenshots are recorded under ``BRICKSMITH_PROOF_OUT`` (default: the test's temporary directory).

What the workspace cannot run is recorded, never faked: a panel that cannot answer must say why (state ``unknown``
with a reason), and no panel may break the shell. The human's demo resources are never named, read or changed.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.clients import import_extra
from tests.fixtures import portal_proof

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from bricksmith.clients import Clients

TOKEN = "p" * 40
STATES = {"ok", "attention", "critical", "running", "unknown"}
#: A screen is settled when no loading view is left outside a sample of the states gallery (which shows one for good).
SETTLED = "() => ![...document.querySelectorAll('[data-test=loading]')].some((e) => !e.closest('[data-sample]'))"
#: The latency targets of the panel list and the tray's aggregate once the summaries are cached (spec 257).
PANELS_TARGET, SUMMARY_TARGET = 0.3, 2.0
STORE = {
    "specs/1.md": "---\ntitle: Portal proof epic\ndate: 2026-01-01\n---\n\n# Portal proof epic\n\n## Problem\n\nx\n\n"
    "## Tasks\n\n### 1. First\n- [ ] S1 Proof spec — spec: #2\n",
    "specs/2.md": "---\ntitle: Proof spec\ndate: 2026-01-01\nepic: 1\n---\n\n# Proof spec\n\n## Problem\n\nx\n",
    "specs/.next-id": "3\n",
}
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env={**os.environ, **GIT_ENV})


def _warehouse(clients: Clients) -> str:
    """The id of a SQL warehouse of the selected workspace (explicit list, first one)."""
    found = list(clients.workspace().warehouses.list())
    if not found:
        pytest.skip("the selected workspace has no SQL warehouse")
    return str(found[0].id)


def _project(root: Path, profile: str, warehouse: str, schema_scope: str) -> Path:
    project = root / "proof-project"
    project.mkdir()
    (project / "bricksmith.toml").write_text(
        f'[portal]\nprofile = "{profile}"\nwarehouse = "{warehouse}"\nrefresh_seconds = 30\n\n'
        f'[portal.models]\nscopes = ["{schema_scope}"]\n\n[portal.monitoring]\nscope = "{schema_scope}"\n',
        encoding="utf-8",
    )
    (project / "databricks.yml").write_text("bundle:\n  name: portal-proof\n", encoding="utf-8")
    _git(project, "init", "-q", "-b", "main")
    _git(project, "config", "commit.gpgsign", "false")
    _git(project, "checkout", "-q", "--orphan", "quenching")
    for rel, text in STORE.items():
        target = project / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(project, "add", rel)
    _git(project, "commit", "-q", "-m", "store")
    _git(project, "checkout", "-q", "-b", "work")
    return project


class Served:
    """The portal subprocess and what its handshake said."""

    def __init__(self, project: Path, profile: str) -> None:
        """Start ``portal serve --json`` with no launcher in the environment and read the handshake."""
        env = {k: v for k, v in os.environ.items() if k != "QUENCHING_CQ"}
        env["BRICKSMITH_PORTAL_TOKEN"] = TOKEN
        code = "import sys; from bricksmith.cli.main import main; sys.exit(main())"
        argv = [
            sys.executable,
            "-c",
            code,
            "portal",
            "serve",
            "--json",
            "--project",
            str(project),
            "--profile",
            profile,
        ]
        self.process = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=project
        )
        line = self.process.stdout.readline() if self.process.stdout else ""
        self.handshake: dict[str, Any] = json.loads(line) if line else {"ok": False, "message": "no handshake"}
        assert self.handshake.get("ok"), self.handshake
        self.url = f"http://127.0.0.1:{self.handshake['port']}"

    def get(self, path: str) -> Any:  # noqa: ANN401
        """Read one API route with the run's bearer token."""
        request = urllib.request.Request(f"{self.url}{path}", headers={"Authorization": f"Bearer {TOKEN}"})  # noqa: S310
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
            return json.loads(response.read())

    def stop(self) -> None:
        """Terminate the process and wait for it."""
        self.process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=15)
        if self.process.poll() is None:
            self.process.kill()


@pytest.fixture
def proof_out(tmp_path: Path) -> Path:
    """Where ``results.json`` and the screenshots go."""
    out = Path(os.environ.get("BRICKSMITH_PROOF_OUT") or tmp_path / "proof")
    out.mkdir(parents=True, exist_ok=True)
    return out


@pytest.fixture
def disposable_job(remote_clients: Clients, test_schema: str) -> Iterator[dict[str, Any]]:
    """One job created by this test (named after its schema, never run); deleted and verified gone."""
    jobs = import_extra("databricks.sdk.service.jobs", "sdk")
    compute = import_extra("databricks.sdk.service.compute", "sdk")

    workspace = remote_clients.workspace()
    name = f"bricksmith_portal_proof_{test_schema}"
    created = workspace.jobs.create(
        name=name,
        tasks=[
            jobs.Task(
                task_key="noop",
                notebook_task=jobs.NotebookTask(notebook_path=f"/Shared/{name}"),
                environment_key="default",
            )
        ],
        deployment=jobs.JobDeployment(
            kind=jobs.JobDeploymentKind.BUNDLE,
            metadata_file_path=f"/Workspace/Shared/.bundle/portal-proof/dev/state/{name}.json",
        ),
        environments=[
            jobs.JobEnvironment(
                environment_key="default",
                spec=compute.Environment(environment_version="2"),
            )
        ],
    )
    job_id = int(created.job_id or 0)
    try:
        yield {"job_id": job_id, "name": name}
    finally:
        with contextlib.suppress(Exception):
            workspace.jobs.delete(job_id)
        left = [j for j in workspace.jobs.list(name=name) if j.job_id == job_id]
        if left:
            pytest.fail(f"cleanup incomplete: job {job_id} ({name}) remains", pytrace=False)


def _table(clients: Clients, warehouse: str, full_name: str) -> None:
    """Create one tiny table in the test's own schema through the statement API."""
    result = clients.workspace().statement_execution.execute_statement(
        statement=f"CREATE TABLE {full_name} AS SELECT 1 AS id, 'proof' AS note",
        warehouse_id=warehouse,
        wait_timeout="50s",
    )
    state = str(getattr(getattr(result, "status", None), "state", ""))
    if "SUCCEEDED" not in state:
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline and result.statement_id:
            result = clients.workspace().statement_execution.get_statement(result.statement_id)
            state = str(getattr(getattr(result, "status", None), "state", ""))
            if "SUCCEEDED" in state or "FAILED" in state or "CANCELED" in state:
                break
            time.sleep(5)
    assert "SUCCEEDED" in state, state


def _timed(served: Served, path: str) -> tuple[Any, float]:
    started = time.monotonic()
    body = served.get(path)
    return body, round(time.monotonic() - started, 3)


def _settle(served: Served, deadline_seconds: float = 300) -> tuple[dict[str, Any], float]:
    """Read ``/api/summary`` until no summary is pending (or the deadline); return it and how long it took."""
    started = time.monotonic()
    summary = served.get("/api/summary")
    while any(row.get("pending") for row in summary["panels"]) and time.monotonic() - started < deadline_seconds:
        time.sleep(2)
        summary = served.get("/api/summary")
    return summary, round(time.monotonic() - started, 2)


def _drive(served: Served, listed: list[dict[str, Any]], out: Path, mask: Callable[[Any], None]) -> dict[str, Any]:
    """Open every panel's screen in Chromium: its state, time to a settled screen, console errors and a screenshot.

    ``mask`` rewrites the local details (the project path, the workspace host, the disposable job's id) and checks the
    page text before each shot.
    """
    sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed (dev group)")
    found: dict[str, Any] = {}
    with sync.sync_playwright() as driver:
        try:
            chromium = driver.chromium.launch()
        except sync.Error as error:
            pytest.skip(f"Playwright's Chromium is not available ({str(error).splitlines()[0]})")
        context = chromium.new_context(viewport={"width": 1280, "height": 860})
        page = context.new_page()
        console: list[str] = []
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
        page.goto(served.handshake["url"])
        page.wait_for_url(f"{served.url}/")
        for entry in listed:
            panel_id = entry["id"]
            console.clear()
            begin = time.monotonic()
            page.goto(f"{served.url}/#/{panel_id}")
            page.wait_for_selector(f"[data-test=screen][data-panel={panel_id}]", timeout=120_000)
            page.wait_for_function(SETTLED, timeout=120_000)
            elapsed = round(time.monotonic() - begin, 2)
            mask(page)
            page.screenshot(path=str(out / f"{panel_id}.png"), full_page=True)
            row = entry["summary"]
            found[panel_id] = {
                "state": row.get("state"),
                "reason": row.get("reason", ""),
                "text": row.get("text", ""),
                "seconds": elapsed,
                "console_errors": list(console),
            }
        context.close()
        chromium.close()
    return found


def test_portal_serves_every_panel_on_the_free_workspace(
    remote_clients: Clients, test_schema: str, disposable_job: dict[str, Any], proof_out: Path, tmp_path: Path
) -> None:
    remote_context = remote_clients.context
    profile = remote_context.profile or ""
    assert profile.upper() != "DEFAULT"
    warehouse = _warehouse(remote_clients)
    scope = f"{remote_context.catalog}.{test_schema}"
    _table(remote_clients, warehouse, f"{scope}.proof_table")
    project = _project(tmp_path, profile, warehouse, scope)
    served = Served(project, profile)
    results: dict[str, Any] = {"panels": {}, "profile_selected": True}
    try:
        panels, results["panels_read_seconds"] = _timed(served, "/api/panels")  # cold: right after start-up
        _cold, results["summary_seconds"] = _timed(served, "/api/summary")
        settled, results["summaries_settled_seconds"] = _settle(served)
        _warm, results["warm_panels_read_seconds"] = _timed(served, "/api/panels")
        _warm, results["warm_summary_seconds"] = _timed(served, "/api/summary")
        by_id = {row["id"]: row for row in settled["panels"]}
        listed = [{**p, "summary": by_id[p["id"]]} for p in panels["panels"]]
        ids = [p["id"] for p in listed]
        assert {"home", "about", "tasks", "jobs"} <= set(ids), ids
        mask = functools.partial(
            portal_proof.mask_and_check,
            project=project,
            host=remote_clients.workspace().config.host,
            ids=[str(disposable_job["job_id"])],
        )
        results["panels"] = _drive(served, listed, proof_out, mask)
        jobs_read = served.get("/api/panels/jobs/jobs")
        names = [j.get("name") for j in jobs_read.get("jobs", [])]
        results["disposable_job_listed"] = disposable_job["name"] in names
    finally:
        served.stop()
        portal_proof.publish_results(
            results,
            proof_out / "results.json",
            project,
            host=remote_clients.workspace().config.host,
            ids=[str(disposable_job["job_id"])],
        )
    for panel_id, row in results["panels"].items():
        assert row["state"] in STATES, (panel_id, row)
        if row["state"] == "unknown":
            assert row["reason"], f"{panel_id}: unknown without a reason"
        assert not row["console_errors"], (panel_id, row["console_errors"])
    assert results["panels"]["home"]["state"] != "unknown", results["panels"]["home"]
    assert results["panels"]["tasks"]["state"] != "unknown", results["panels"]["tasks"]
    assert results["disposable_job_listed"], "the jobs panel did not list the job this test created"
    assert results["warm_panels_read_seconds"] < PANELS_TARGET, results
    assert results["warm_summary_seconds"] < SUMMARY_TARGET, results
    assert results["summary_seconds"] < SUMMARY_TARGET + 1, results  # cold: bounded by the deadline, not the panels
