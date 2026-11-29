"""``bricksmith app``: the options it refuses, the clients it builds and a real request served by uvicorn."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn

from bricksmith.app import cli
from bricksmith.cli.main import main
from bricksmith.errors import UsageError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.settings_ops import SettingsOperations
from bricksmith.monitor.stability.ops import Operations

if TYPE_CHECKING:
    from collections.abc import Iterator


def _args(**overrides: Any) -> argparse.Namespace:  # noqa: ANN401
    values = {
        "warehouse": "wh", "scope": "main.mon", "monitor": None, "stability_prefix": "stability_",
        "model_prefix": "model_monitoring_", "job": "7", "host": "127.0.0.1", "port": 0, "on_behalf_of": False,
        "allow_host": [], "author": None, "role_group": [], "ignore_days": 7, "ignore_max_days": 90,
        "env_file": None, "env": None, "profile": None, "target": None, "json": False, "settings_table": None,
    }  # fmt: skip
    return argparse.Namespace(**{**values, **overrides})


class _Sql:
    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        return [{"dataset": "orders", "status": "red"}] if statement.startswith("SELECT") else []


def test_the_command_refuses_what_it_cannot_serve() -> None:
    with pytest.raises(UsageError, match="--warehouse"):
        cli.build_app(_args(warehouse=""))
    with pytest.raises(UsageError, match="--allow-host"):
        cli.build_app(_args(on_behalf_of=True))
    assert main(["app"]) == 2  # registered, and refuses without a warehouse


def test_the_monitors_are_built_from_one_workspace_or_from_the_callers_token(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = SimpleNamespace(jobs=object(), statement_execution=object())
    monkeypatch.setattr("bricksmith.clients.Clients.workspace", lambda _self: workspace)
    monitors = cli.monitors_for(_args())(None)
    assert isinstance(monitors["stability"], Operations) and isinstance(monitors["model"], ModelOperations)
    assert monitors["stability"].jobs is workspace.jobs
    only = cli.monitors_for(_args(monitor=["model", "model"]))(None)
    assert list(only) == ["model"]
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    with pytest.raises(UsageError, match="DATABRICKS_HOST"):
        cli.monitors_for(_args(on_behalf_of=True))
    made: list[dict[str, Any]] = []

    def client(**kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        made.append(kwargs)
        return workspace

    monkeypatch.setenv("DATABRICKS_HOST", "https://example.cloud.databricks.com")
    sdk = SimpleNamespace(WorkspaceClient=client)
    monkeypatch.setattr(
        "bricksmith.clients.import_extra",
        lambda module, extra: sdk if (module, extra) == ("databricks.sdk", "app") else None,
    )
    cli.monitors_for(_args(on_behalf_of=True))("user-token")
    assert made == [{"host": "https://example.cloud.databricks.com", "token": "user-token", "auth_type": "pat"}]


def test_the_settings_table_is_optional_validated_and_built_like_the_monitors(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.settings_for(_args()) is None
    with pytest.raises(UsageError, match="--settings-table"):
        cli.settings_for(_args(settings_table="main.mon"))
    workspace = SimpleNamespace(statement_execution=object())
    monkeypatch.setattr("bricksmith.clients.Clients.workspace", lambda _self: workspace)
    factory = cli.settings_for(_args(settings_table="main.mon.monitoring_settings"))
    assert factory is not None
    table = factory(None)
    assert isinstance(table, SettingsOperations) and table.table == "main.mon.monitoring_settings"
    made: list[dict[str, Any]] = []

    def client(**kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        made.append(kwargs)
        return workspace

    monkeypatch.setenv("DATABRICKS_HOST", "https://example.cloud.databricks.com")
    sdk = SimpleNamespace(WorkspaceClient=client)
    monkeypatch.setattr(
        "bricksmith.clients.import_extra",
        lambda module, extra: sdk if (module, extra) == ("databricks.sdk", "app") else None,
    )
    on_behalf = cli.settings_for(_args(settings_table="main.mon.monitoring_settings", on_behalf_of=True))
    assert on_behalf is not None and isinstance(on_behalf("user-token"), SettingsOperations)
    assert made == [{"host": "https://example.cloud.databricks.com", "token": "user-token", "auth_type": "pat"}]
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    parsed = parser.parse_args(["app", "--warehouse", "wh", "--settings-table", "main.mon.monitoring_settings"])
    assert parsed.settings_table == "main.mon.monitoring_settings"


def test_on_behalf_of_listens_for_the_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "monitors_for", lambda _a: lambda _t: {})
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")
    _, host, port = cli.build_app(_args(on_behalf_of=True, allow_host=["app.example"]))
    assert (host, port) == ("0.0.0.0", 8000)  # noqa: S104 - what the platform proxy reaches


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    monkeypatch.setattr(cli, "monitors_for", lambda _a: lambda _t: {"stability": Operations(_Sql(), "main.mon")})
    app, _, _ = cli.build_app(_args(port=port))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    sock.close()


def test_a_real_request_round_trip(served: str) -> None:
    with urllib.request.urlopen(f"{served}/", timeout=5) as page:  # noqa: S310 - localhost
        assert page.status == 200 and b"/static/app.js" in page.read()
    with urllib.request.urlopen(f"{served}/api/overview", timeout=5) as response:  # noqa: S310
        assert response.headers["Cache-Control"] == "no-store"
        assert json.loads(response.read())["monitors"]["stability"][0]["dataset"] == "orders"
    request = urllib.request.Request(  # noqa: S310
        f"{served}/api/stability/mark", data=b'{"name": "o"}', headers={"Content-Type": "text/plain"}, method="POST"
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)  # noqa: S310
    assert refused.value.code == 415


def test_roles_need_on_behalf_of_and_the_local_author_is_not_for_a_deployed_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(UsageError, match="--role-group needs --on-behalf-of"):
        cli.access_for(_args(role_group=["viewer=g"]))
    with pytest.raises(UsageError, match="--author is for a local run"):
        cli.access_for(_args(author="me", on_behalf_of=True))
    with pytest.raises(UsageError, match="--role-group must be"):
        cli.access_for(_args(role_group=["boss=g"], on_behalf_of=True))
    monkeypatch.setenv("DATABRICKS_HOST", "https://h")
    access = cli.access_for(_args(role_group=["viewer=g,h", "operator=o"], on_behalf_of=True))
    assert access.roles_on and access.groups_for is not None and access.local_author is None
    assert cli.access_for(_args(author="me")).local_author == "me"


def test_the_groups_of_a_caller_are_read_with_their_own_token(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class _Workspace:
        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401
            seen.update(kwargs)
            groups = [SimpleNamespace(display="ops"), SimpleNamespace(display=None)]
            self.current_user = SimpleNamespace(me=lambda: SimpleNamespace(groups=groups))

    monkeypatch.setattr("bricksmith.clients.import_extra", lambda *_a: SimpleNamespace(WorkspaceClient=_Workspace))
    assert cli.groups_for("https://h")("tok") == ["ops"]
    assert seen == {"host": "https://h", "token": "tok", "auth_type": "pat"}


def test_serving_turns_on_the_serving_reads_of_both_monitors(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = SimpleNamespace(jobs=object(), statement_execution=object())
    monkeypatch.setattr("bricksmith.clients.Clients.workspace", lambda _self: workspace)
    plain = cli.monitors_for(_args())(None)
    assert not plain["stability"].serving and not plain["model"].serving  # type: ignore[attr-defined]
    served = cli.monitors_for(_args(serving=True))(None)
    assert served["stability"].serving and served["model"].serving  # type: ignore[attr-defined]
