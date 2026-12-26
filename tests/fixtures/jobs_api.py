"""A real ``WorkspaceClient`` over a fake HTTP layer: the Jobs API answers, and every request is kept."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest

requests = pytest.importorskip("requests")
sdk = pytest.importorskip("databricks.sdk")

if TYPE_CHECKING:
    from databricks.sdk import WorkspaceClient  # pyright: ignore[reportMissingImports]

#: How many tasks one answer of the Jobs API carries.
PAGE = 100


class JobsApi:
    """The paths of the Jobs API that the portal reads, over ``jobs`` (name, bundle and number of tasks of each)."""

    def __init__(
        self,
        jobs: dict[int, tuple[str, str, int]],
        *,
        refused: tuple[int, ...] = (),
        schedules: dict[int, dict[str, str]] | None = None,
        runs: dict[int, list[dict[str, Any]]] | None = None,
        settings: dict[int, dict[str, Any]] | None = None,
    ) -> None:
        """Keep the jobs, the ids whose ``jobs/get`` is refused and, by job, the API's answers."""
        self.jobs, self.refused, self.schedules, self.runs = jobs, refused, schedules or {}, runs or {}
        self.settings = settings or {}
        self.requests: list[str] = []

    def _job(self, job_id: int, *, tasks: bool) -> dict[str, Any]:
        name, bundle, count = self.jobs[job_id]
        path = f"/Workspace/Users/u/.bundle/{bundle}/dev/state/metadata.json"
        settings: dict[str, Any] = {"name": name, "deployment": {"kind": "BUNDLE", "metadata_file_path": path}}
        if job_id in self.schedules:
            settings["schedule"] = self.schedules[job_id]
        settings |= self.settings.get(job_id, {})
        if tasks:
            settings["tasks"] = [{"task_key": f"t{n}", "python_wheel_task": {}} for n in range(min(count, PAGE))]
        return {"job_id": job_id, "settings": settings, "has_more": tasks and count > PAGE}

    def answer(self, method: str, url: str, params: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        """Return the status and body of one request."""
        parts = urlsplit(url)
        if not parts.path.startswith("/api/"):
            return 404, {}
        query = {key: values[0] for key, values in parse_qs(parts.query).items()} | (params or {})
        path = parts.path.split("/jobs/", 1)[1]
        self.requests.append(f"{method} {path}")
        if path == "list":
            expand = str(query.get("expand_tasks", "")).lower() == "true"
            return 200, {"jobs": [self._job(job_id, tasks=expand) for job_id in self.jobs]}
        if path == "runs/list":
            return 200, {"runs": self.runs.get(int(query["job_id"]), [])}
        job_id = int(query["job_id"])
        if job_id in self.refused:
            return 403, {"error_code": "PERMISSION_DENIED", "message": "no permission on this job"}
        return 200, self._job(job_id, tasks=True) | {"has_more": False, "run_as_user_name": "loader@example.com"}

    def client(self, monkeypatch: pytest.MonkeyPatch) -> WorkspaceClient:
        """Answer every HTTP request of ``requests`` from here and return a real client."""

        def request(_session: object, method: str, url: str, **kwargs: Any) -> Any:  # noqa: ANN401
            status, body = self.answer(method, url, kwargs.get("params"))
            response = requests.Response()
            response.status_code, response.url = status, url
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps(body).encode()  # noqa: SLF001 - no public way to set a body
            response.request = requests.Request(method, url).prepare()
            return response

        monkeypatch.setattr(requests.Session, "request", request)
        return sdk.WorkspaceClient(host="https://example.invalid", token="not-a-token", auth_type="pat")  # noqa: S106
