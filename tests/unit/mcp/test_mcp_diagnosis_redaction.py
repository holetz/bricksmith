"""The MCP diagnosis tool hides what ``redact_text`` hides, in every text of a run that Databricks writes.

The SDK client is the real one; only the network is faked.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from bricksmith.mcp.workspace import Workspace
from tests.fixtures.jobs_api import JobsApi

SECRET = "hunter2-invented"  # noqa: S105 - an invented value
TOKEN = "dapi" + "0123456789abcdef" * 2  # an invented token in the shape of one
TEXTS = [
    f"password={SECRET}",
    f"Server=h;Uid=u;Pwd={SECRET}",
    f"jdbc:x://h;password={SECRET};db=a",
    f"MY_TOKEN=ab;{SECRET}",
    f"connection_string:\n  Server=h;Key={SECRET}",
    f"--access-keys {SECRET}",
    f"access_keys[0]={SECRET}",
    f"Authorization: Bearer {SECRET}",
    f"clone https://someone:{SECRET}@files.example/x",
    f"https://h.example/#token={SECRET}",
    f"token \x1b[31m=\x1b[0m {SECRET}",
    f"cannot read /Workspace/Users/u/.bundle/b/files/src/x.py password={SECRET}",
    f"token: {TOKEN}",
]


@pytest.mark.parametrize("text", TEXTS)
def test_every_text_of_the_diagnosis_is_masked(text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    failed = {"state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED", "state_message": text}}
    run = {"run_id": 7, "job_id": 1, "tasks": [{"task_key": "load", "run_id": 71, **failed}], **failed}
    api = JobsApi({1: ("load", "demo", 1)})

    def answer(_method: str, url: str, _params: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        if "get-output" in url:
            return 200, {"error": text, "error_trace": text, "logs": text}
        return 200, run

    monkeypatch.setattr(api, "answer", answer)
    client = api.client(monkeypatch)
    found = Workspace(lambda: client, None).run_diagnosis({"run_id": 7})
    said = json.dumps(found)
    assert SECRET not in said
    assert TOKEN not in said
    assert "<redacted>" in found["message"]
    [task] = found["failed_tasks"]
    assert all("<redacted>" in task[key] for key in ("message", "traceback", "logs"))
