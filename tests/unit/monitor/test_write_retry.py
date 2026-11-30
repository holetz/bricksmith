"""A monitor write that loses the table-creation race is retried as a merge, in both hooks."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.monitor.model import hook as model_hook
from bricksmith.monitor.model.tables import KINDS as MODEL_KINDS
from bricksmith.monitor.retry import pause_before_retry
from bricksmith.monitor.stability import hook as stability_hook
from bricksmith.monitor.stability.tables import KINDS as STABILITY_KINDS

CREATION_ERRORS = [
    "[TABLE_OR_VIEW_ALREADY_EXISTS] Cannot create table or view `c`.`s`.`t` because it already exists",
    "[DELTA_TABLE_ALREADY_EXISTS] This table already exists",
]


class Writer:
    """A fake write that raises the given errors first, then records the landed call."""

    def __init__(self, errors: list[Exception]) -> None:
        self.errors = errors
        self.calls = 0
        self.landed: list[tuple[str, str]] = []

    def write(self, physical: str, data: Any, operation: str = "") -> None:  # noqa: ANN401, ARG002 - any frame
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        self.landed.append((physical, operation))


def stability(writer: Writer) -> tuple[Any, Any, str]:
    kind = STABILITY_KINDS[0]
    store = SimpleNamespace(tables={kind: "c.s.t"}, spark=None, memory=lambda _p: [])
    return SimpleNamespace(write=writer.write), store, kind


def model(writer: Writer) -> tuple[Any, str]:
    kind = MODEL_KINDS[0]
    declaration = SimpleNamespace(tables={kind: "c.s.t"})
    store = SimpleNamespace(
        declaration=declaration, spark=None, memory=lambda _p: [], exists=lambda _p: False,
        ctx=SimpleNamespace(write=writer.write),
    )  # fmt: skip
    return store, kind


@pytest.mark.parametrize("text", CREATION_ERRORS)
def test_stability_creation_race_lands_as_a_merge(text: str) -> None:
    writer = Writer([RuntimeError(text)])
    ctx, store, kind = stability(writer)
    stability_hook._write(ctx, store, kind, [])  # noqa: SLF001
    assert writer.calls == 2
    assert writer.landed == [("c.s.t", "merge")]


@pytest.mark.parametrize("text", CREATION_ERRORS)
def test_model_creation_race_lands_as_a_merge(text: str) -> None:
    writer = Writer([RuntimeError(text)])
    store, kind = model(writer)
    model_hook._write(store, kind, [])  # noqa: SLF001
    assert writer.calls == 2
    assert writer.landed == [("c.s.t", "merge")]


def test_a_concurrency_error_still_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _s: None)
    writer = Writer([RuntimeError("ConcurrentAppendException")])
    ctx, store, kind = stability(writer)
    stability_hook._write(ctx, store, kind, [])  # noqa: SLF001
    assert writer.calls == 2


def test_an_unrelated_error_raises_at_once() -> None:
    writer = Writer([RuntimeError("PERMISSION_DENIED")])
    ctx, store, kind = stability(writer)
    with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
        stability_hook._write(ctx, store, kind, [])  # noqa: SLF001
    assert writer.calls == 1


def test_a_persistent_creation_race_raises_after_the_third_attempt() -> None:
    writer = Writer([RuntimeError(CREATION_ERRORS[0]) for _ in range(3)])
    store, kind = model(writer)
    with pytest.raises(RuntimeError, match="ALREADY_EXISTS"):
        model_hook._write(store, kind, [])  # noqa: SLF001
    assert writer.calls == 3


def test_the_pause_rule() -> None:
    assert pause_before_retry(RuntimeError(CREATION_ERRORS[0]), 1) == 0.0
    assert pause_before_retry(RuntimeError("CONCURRENT update"), 2) == 2.0
    assert pause_before_retry(RuntimeError("boom"), 1) is None
