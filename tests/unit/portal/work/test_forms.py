"""One form, one write: again, at once, after a refusal and after a write whose end is not known."""

# ruff: noqa: EM101 - fixed codes

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from bricksmith.portal.work.forms import Forms
from bricksmith.portal.work.source import WorkError, WorkRefusedError, WorkUnknownError


def test_the_same_form_again_gets_the_first_answer() -> None:
    forms, wrote = Forms(), []
    first = forms.once("k", {"title": "a"}, lambda: wrote.append(1) or {"spec": "7"})
    assert forms.once("k", {"title": "a"}, lambda: wrote.append(2)) == first
    assert forms.once("other", {"title": "a"}, lambda: "new") == "new"
    assert wrote == [1]
    with pytest.raises(WorkRefusedError, match="already sent with another text") as changed:
        forms.once("k", {"title": "b"}, lambda: wrote.append(3))
    assert (changed.value.status, wrote) == (409, [1])


def test_the_same_form_at_once_writes_once() -> None:
    forms, wrote, both = Forms(), [], threading.Barrier(6)

    def write() -> int:
        wrote.append(1)
        threading.Event().wait(0.05)
        return len(wrote)

    def send(_: int) -> int:
        both.wait()
        return forms.once("k", "text", write)

    with ThreadPoolExecutor(6) as pool:
        assert list(pool.map(send, range(6))) == [1] * 6


def test_a_refusal_is_not_kept_and_an_unknown_end_is() -> None:
    forms = Forms()

    def refuse() -> None:
        raise WorkError("sp-leak")

    def lose() -> None:
        raise WorkUnknownError("work-timeout")

    with pytest.raises(WorkError):
        forms.once("k", "a", refuse)
    with pytest.raises(WorkUnknownError):
        forms.once("k", "corrected", lose)
    for text in ("corrected", "other"):
        with pytest.raises(WorkUnknownError, match="not known whether"):
            forms.once("k", text, lambda: "written twice")


def test_only_the_oldest_finished_forms_are_forgotten() -> None:
    forms = Forms(kept=2)
    for name in "abc":
        forms.once(name, "x", lambda name=name: name)
    assert forms.once("c", "x", lambda: "again") == "c"
    assert forms.once("a", "x", lambda: "again") == "again"
