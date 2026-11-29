"""On behalf of the user the warehouse is read with the caller's token and the reprocess job is started by the app."""

from __future__ import annotations

import argparse
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from bricksmith import clients as clients_module
from bricksmith.app.cli import monitors_for

if TYPE_CHECKING:
    import pytest


class _Workspace:
    def __init__(self, **settings: Any) -> None:  # noqa: ANN401
        self.settings = settings
        self.jobs = SimpleNamespace(owner="user" if settings else "app")


class _Sdk:
    WorkspaceClient = _Workspace


def test_the_app_identity_starts_the_run_while_the_users_token_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", "https://w.example.com")
    monkeypatch.setattr(clients_module, "import_extra", lambda *_: _Sdk)
    args = argparse.Namespace(
        on_behalf_of=True, monitor=["stability"], warehouse="w1", scope="c.s", stability_prefix="stability_",
        model_prefix="model_",
    )  # fmt: skip
    ops: Any = monitors_for(args)("user-token")["stability"]
    assert ops.sql.workspace.settings["token"] == "user-token"  # noqa: S105 - a fake token
    assert ops.jobs.owner == "app"
