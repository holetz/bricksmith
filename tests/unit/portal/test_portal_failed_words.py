"""A failed read never repeats the text of its error: an invented secret goes through each source of the portal.

The secret is in the text of the error and in the text of its cause, and is looked for in every answer and in the log.
"""
# ruff: noqa: ARG002 - the fakes keep the signatures they stand for

from __future__ import annotations

import json
import subprocess
from concurrent.futures import wait
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.ai.base import AIProviderError
from bricksmith.app.access import Access
from bricksmith.app.guards import Refused
from bricksmith.monitor.stability.ops import Operations
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.ops.runlog import RunRecord
from bricksmith.portal import monitoring
from bricksmith.portal.agent_sessions.scan import roots
from bricksmith.portal.bi.powerbi import PowerBI
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.registry import Registry
from bricksmith.portal.runplan import UNREAD, Plans
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "f" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}
SECRET = "s3cr3tInvented"  # noqa: S105 - looked for in what is shown and logged
QUOTED = f"cannot reach https://ana:{SECRET}@garden.example/x\nSELECT '{SECRET}'"


#: What answers from the monitoring tables: the summaries, the inbox, the screen and the search.
FAILING = ("/api/panels", "/api/inbox", "/api/monitoring/stability/status", "/api/find")


def leak(*_args: object, **_kwargs: object) -> NoReturn:
    try:
        raise OSError(QUOTED)  # noqa: TRY301 - the cause of the error below
    except OSError as error:
        raise RuntimeError(QUOTED) from error


class Point:
    name = "plugin"

    def __init__(self, value: object = None) -> None:
        self.value = value

    def load(self) -> object:
        return self.value if self.value is not None else leak()


class Leaky(Panel):
    """A panel whose every call fails with the secret."""

    id, title, section = "leaky", "Leaky", "data"

    def summary(self, ctx: PortalContext) -> Summary:
        leak()

    def inbox(self, ctx: PortalContext) -> list[Any]:
        leak()

    def reads(self) -> dict[str, Any]:
        return {"rows": leak}

    def renew(self, ctx: PortalContext) -> None:
        leak()

    def mount(self, portal: object) -> Any:  # noqa: ANN401
        leak()


def _client(tmp_path: Path, *panels: Panel, config: PortalConfig | None = None, **options: Any) -> TestClient:  # noqa: ANN401
    registry = Registry.load(builtins=(), plugins=[*(Point(p) for p in panels), Point()])
    app = create_portal(
        registry, project=tmp_path, config=config or PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana@example.com"), **options,
    )  # fmt: skip
    cast("Any", app).state.portal.summaries.wait_for = lambda futures, _seconds: wait(futures, 10)
    return TestClient(app, base_url=f"http://{HOST}")


def test_a_panel_that_fails_everywhere_repeats_nothing_in_the_answers_and_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    client = _client(tmp_path, Leaky())
    paths = ("/api/panels", "/api/summary", "/api/inbox", "/api/panels/leaky/rows")
    shown = [client.get(path, headers={**BEARER, "x-read-again": "p1"}) for path in paths]
    summaries = {p["id"]: p["summary"]["reason"] for p in shown[0].json()["panels"]}
    assert summaries == {"leaky": "the summary failed: RuntimeError", "plugin": "failed to load: RuntimeError"}
    assert {u["reason"] for u in shown[2].json()["unread"]} == {
        "the inbox failed: RuntimeError", "failed to load: RuntimeError",
    }  # fmt: skip
    assert (shown[3].status_code, shown[3].json()["error"]) == (503, "the read failed: RuntimeError")
    written = capfd.readouterr()
    assert SECRET not in "".join(r.text for r in shown) + caplog.text + written.out + written.err
    for part in (
        "failed to load",
        "failed to mount",
        "summary failed",
        "inbox failed",
        "/api/panels/leaky/rows failed",
    ):
        assert part in caplog.text
    assert "caused by OSError" in caplog.text
    assert "in leak" in caplog.text


def test_a_route_outside_the_reply_helper_repeats_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    broken = SimpleNamespace(prepare=leak)
    client = _client(tmp_path, assistant=lambda _portal: cast("Any", broken))
    reply = client.post("/api/assistant/chat", headers=BEARER, json={"message": "hi"})
    written = capfd.readouterr()
    assert (reply.status_code, reply.json()) == (500, {"error": "internal error"})
    assert SECRET not in reply.text + caplog.text + written.out + written.err


def test_a_statement_the_warehouse_refused_is_said_in_fixed_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    status = SimpleNamespace(state="FAILED", error=SimpleNamespace(message=QUOTED))
    refused = SimpleNamespace(statement_id="s1", status=status)
    api = SimpleNamespace(execute_statement=lambda **_: refused)
    runner = SqlRunner(SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v))
    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Operations(runner, "main.mon")})
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    from bricksmith.portal.panels.stability import PANEL  # noqa: PLC0415 - beside the factories it reads

    config = PortalConfig(profile="free", warehouse="wh1", tables={"monitoring": {"scope": "main.mon"}})
    client = _client(tmp_path, PANEL, config=config)
    shown = [client.get(p, headers=BEARER) for p in FAILING]
    summary = next(p for p in shown[0].json()["panels"] if p["id"] == "stability")["summary"]
    assert summary["reason"] == "the summary failed: StatementError"
    assert (shown[2].status_code, shown[2].json()["error"]) == (400, "the statement failed")
    assert (shown[3].status_code, shown[3].json()["kinds"][0]["read"]) == (200, "failed")  # the search
    assert SECRET not in "".join(r.text for r in shown) + caplog.text


@pytest.mark.parametrize("read", ["job", "diagnose"])
def test_a_job_the_workspace_refused_is_said_in_fixed_words(tmp_path: Path, read: str) -> None:
    jobs = SimpleNamespace(get=leak, get_run=leak, list=lambda **_: [], list_runs=lambda **_: [])
    panel = Jobs(lambda _profile: SimpleNamespace(jobs=jobs), sdk=True)
    ctx = PortalContext(tmp_path, PortalConfig(profile="free"))
    with pytest.raises(Refused) as refused:
        panel.reads()[read](ctx, {"job_id": "7", "run_id": "7"})
    said = {
        "job": "RuntimeError",
        "diagnose": "run 7 could not be read, or is not a run of this bundle's jobs",
    }
    assert refused.value.message == said[read]


def test_a_failed_task_whose_output_cannot_be_read_says_the_type_of_the_error(tmp_path: Path) -> None:
    state = SimpleNamespace(life_cycle_state="TERMINATED", result_state="FAILED")
    run = SimpleNamespace(job_id=1, state=state, tasks=[SimpleNamespace(task_key="load", run_id=71, state=state)])
    listed = SimpleNamespace(job_id=1, settings=SimpleNamespace(name="load"))
    jobs = SimpleNamespace(
        list=lambda **_: [listed],
        get=lambda **_: listed,
        get_run=lambda **_: run,
        list_runs=lambda **_: [],
        get_run_output=leak,
    )
    panel = Jobs(lambda _profile: SimpleNamespace(jobs=jobs), sdk=True)
    found = panel.read_diagnose(PortalContext(tmp_path, PortalConfig(profile="free")), {"run_id": "7"})
    assert [t["message"] for t in found["failed_tasks"]] == ["output unavailable: RuntimeError"]
    assert SECRET not in str(found)


def test_a_project_whose_code_fails_leaves_the_plan_with_the_type_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("bricksmith.tasks.discovery.discover", leak)
    found = Plans().look(tmp_path, RunRecord("r1", "a plan", started="2026-03-04T10:00:00+00:00"))
    assert found.state == UNREAD
    assert found.reason.endswith("the local plan could not be built: RuntimeError")
    assert SECRET not in found.reason + caplog.text


@pytest.mark.parametrize("raised", [True, False])
def test_git_that_fails_is_said_by_its_exit_code_or_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, raised: bool
) -> None:
    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        if raised:
            raise OSError(5, QUOTED)
        return subprocess.CompletedProcess(argv, 128, "", QUOTED)

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(subprocess, "run", run)
    _, unread = roots(tmp_path)
    assert unread is not None
    assert unread.reason == ("git could not run (OSError)" if raised else "git failed with exit code 128")


def _powerbi(status: int, body: object) -> PowerBI:
    def http(_method: str, url: str, _headers: object, _body: object) -> tuple[int, Any]:
        return (200, {"access_token": "t", "expires_in": 3600}) if "oauth2" in url else (status, body)

    return PowerBI(workspace_id="w", model_ids=["m"], tenant_id="t", client_id="c", secret=lambda: "x", http=http)


@pytest.mark.parametrize(
    ("detail", "said"),
    [
        (json.dumps({"errorCode": "ModelRefreshFailed_CredentialsNotSpecified", "errorDescription": QUOTED}),
         "ModelRefreshFailed_CredentialsNotSpecified"),
        (json.dumps({"errorCode": QUOTED}), "the refresh failed and the service gave no error code"),
        (json.dumps([QUOTED]), "the refresh failed and the service gave no error code"),
        (QUOTED, "the refresh failed and the service gave no error code"),
        ("", ""),
    ],
)  # fmt: skip
def test_a_failed_refresh_says_the_code_of_the_service_alone(detail: str, said: str) -> None:
    row = {"status": "Failed", "startTime": "t0", "endTime": "t1", "serviceExceptionJson": detail}
    [refresh] = _powerbi(200, {"value": [row]}).history("m")
    assert refresh.error == said


def test_a_refused_import_repeats_no_text_given_as_a_code() -> None:
    with pytest.raises(Exception, match="could not be read") as refused:
        _powerbi(400, {"error": {"code": QUOTED}}).import_state("i1")
    assert SECRET not in str(refused.value)


def test_a_provider_that_fails_says_fixed_words_to_the_genie_screen(tmp_path: Path) -> None:
    def refuse(_ctx: PortalContext, _text: str) -> str:
        raise AIProviderError(QUOTED)

    with pytest.raises(Refused) as refused:
        Genie(suggest=refuse).propose(PortalContext(tmp_path, PortalConfig()), {"question": "revenue?"})
    assert refused.value.message == "the AI provider failed (AIProviderError); run `bricksmith ai check` to see why"
