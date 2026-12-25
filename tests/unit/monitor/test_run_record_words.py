"""What a run keeps of its own failure: the error's text, for the person who owns the job, with no secret in it."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest

from bricksmith.monitor.model import engine as model_engine
from bricksmith.monitor.model import hook as model_hook
from bricksmith.monitor.stability import engine, hook

if TYPE_CHECKING:
    from types import ModuleType

SECRET = "s3cr3tInvented"  # noqa: S105 - looked for in the record
QUOTED = f"column weight is missing; password={SECRET} at https://ana:{SECRET}@garden.example/x"


def _refuse(*_args: object, **_kwargs: object) -> NoReturn:
    raise RuntimeError(QUOTED)


@pytest.mark.parametrize("module", [engine, model_engine])
def test_the_outcome_of_a_check_that_failed_keeps_the_cause_without_the_secret(module: ModuleType) -> None:
    message = module.error_outcome("orders", RuntimeError(QUOTED)).message
    assert message.startswith("RuntimeError: column weight is missing; ")
    assert SECRET not in message


@pytest.mark.parametrize("module", [hook, model_hook])
def test_a_view_a_serving_table_or_a_sync_that_failed_keeps_no_secret(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(views=True, serving=True, serving_sync=("a.b.c",), scope="main.mon", prefix="p_")
    declaration = cast("Any", SimpleNamespace(config=config, physical="main.mon.t"))
    monkeypatch.setattr(module, "execute_statement", _refuse)
    monkeypatch.setattr(module, "Clients", _refuse)
    said = [
        *module.create_views(object(), declaration),
        *module.create_serving(object(), declaration, "r1"),
        *module.sync_serving(declaration, cast("Any", SimpleNamespace(execution=None))),
    ]
    assert len(said) > 2
    assert all("column weight is missing" in line for line in said)
    assert SECRET not in "".join(said)
