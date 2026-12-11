"""The serving sync uses the task context's client and never builds one of its own."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.monitor.model import hook as model_hook
from bricksmith.monitor.stability import hook as stability_hook

from .model.test_model_serving import _declaration as _model_declaration
from .stability.test_stability_serving import _declaration as _stability_declaration

HOOKS = [(model_hook, _model_declaration), (stability_hook, _stability_declaration)]


@pytest.mark.parametrize(("hook", "declaration"), HOOKS)
def test_the_hook_passes_the_clients_workspace_of_the_task_context(
    monkeypatch: pytest.MonkeyPatch,
    hook: Any,  # noqa: ANN401 - hook modules
    declaration: Any,  # noqa: ANN401 - hook modules
) -> None:
    seen: list[Any] = []
    execution = object()
    monkeypatch.setattr(hook, "Clients", lambda context: SimpleNamespace(workspace=lambda: ("ws", context)))
    monkeypatch.setattr(hook, "sync_after_serving", lambda names, workspace: seen.append((names, workspace)) or [])
    assert (
        hook.sync_serving(declaration(serving=True, serving_sync=["lb.s.t"]), SimpleNamespace(execution=execution))
        == []
    )
    assert seen == [(("lb.s.t",), ("ws", execution))]


@pytest.mark.parametrize(("hook", "declaration"), HOOKS)
def test_a_client_that_cannot_be_built_is_reported_never_raised(
    monkeypatch: pytest.MonkeyPatch,
    hook: Any,  # noqa: ANN401 - hook modules
    declaration: Any,  # noqa: ANN401 - hook modules
) -> None:
    def refuse(_context: object) -> Any:  # noqa: ANN401
        msg = "databricks.sdk needs sdk"
        raise RuntimeError(msg)

    monkeypatch.setattr(hook, "Clients", refuse)
    errors = hook.sync_serving(declaration(serving=True, serving_sync=["lb.s.t"]), SimpleNamespace(execution=object()))
    assert errors == ["lakebase sync: databricks.sdk needs sdk"]
