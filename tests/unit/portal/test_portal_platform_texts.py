"""The texts Databricks writes that the portal repeats are masked: a run's state message and a Genie message's error.

The SDK client is the real one; only the network is faked.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from starlette.testclient import TestClient

from bricksmith.portal.config import load
from bricksmith.portal.genie.api import SdkGenie
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.home import Home
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import COOKIE, Session
from tests.fixtures.jobs_api import JobsApi

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

SECRET = "hunter2-invented"  # noqa: S105 - an invented value
TOKEN = "e" * 40
TEXT = f"cannot open jdbc:postgresql://db.example;user=ana;password={SECRET}; while reading"
MASKED = "cannot open jdbc:postgresql://db.example;user=ana;password=<redacted>; while reading"
ORDINARY = "Task load failed: the table was not found"


class _Api(JobsApi):
    """The Jobs API with one Genie conversation beside it."""

    def answer(self, method: str, url: str, params: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        if "/genie/spaces/s1/conversations/c1/messages" in url:
            failed = {"message_id": "m1", "content": "revenue?", "status": "FAILED", "error": {"error": TEXT}}
            plain = {"message_id": "m2", "content": "units?", "status": "FAILED", "error": {"error": ORDINARY}}
            return 200, {"messages": [failed, plain]}
        return super().answer(method, url, params)


def _runs() -> list[dict[str, Any]]:
    end = int((datetime.now(UTC) - timedelta(minutes=5)).timestamp() * 1000)
    base = {"job_id": 1, "start_time": end - 60_000, "end_time": end}
    state = {"life_cycle_state": "TERMINATED", "result_state": "FAILED"}
    return [
        {**base, "run_id": 7, "state": {**state, "state_message": TEXT}},
        {**base, "run_id": 8, "state": {**state, "state_message": ORDINARY}},
    ]


def test_every_answer_of_the_portal_carries_the_masked_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))
    (tmp_path / "bricksmith.toml").write_text('[portal]\nprofile = "free"\n', encoding="utf-8")
    client = _Api({1: ("load", "demo", 1)}, runs={1: _runs()}).client(monkeypatch)
    registry = Registry([Jobs(lambda _profile: client, sdk=True), Genie(api=SdkGenie(client)), Home()])
    app = create_portal(
        registry, project=tmp_path, config=load(tmp_path), allowed_hosts=("testserver",), session=Session(TOKEN)
    )
    with TestClient(app, base_url="http://testserver", cookies={COOKIE: TOKEN}) as http:
        jobs = http.get("/api/panels/jobs/jobs").json()
        one = http.get("/api/panels/jobs/runs?job_id=1").json()
        genie = http.get("/api/panels/genie/messages?space=s1&conversation=c1").json()
        others = [http.get(path).json() for path in ("/api/inbox", "/api/summary", "/api/panels/home/now")]
    for runs in (jobs["failures"], jobs["jobs"][0]["runs"], one["runs"]):
        assert {run["run_id"]: run["message"] for run in runs} == {7: MASKED, 8: ORDINARY}
    assert [m["error"] for m in genie["messages"]] == [MASKED, ORDINARY]
    assert SECRET not in json.dumps([jobs, one, genie, others])
    assert any("failed" in item["title"] for item in others[0]["items"])
