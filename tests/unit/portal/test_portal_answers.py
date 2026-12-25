"""The answers Home shows: what is kept after a good, a failed and a late read, for whom, and what each panel keeps."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, NoReturn

import pytest

from bricksmith.portal.answers import Answer, Answers

if TYPE_CHECKING:
    from collections.abc import Callable

NOW = datetime(2026, 3, 4, 10, 0, 0, tzinfo=UTC)


def _fail() -> NoReturn:
    msg = "https://ana:watering-can@seeds.invalid did not answer"
    raise RuntimeError(msg)


@pytest.fixture
def answers() -> Answers:
    """Answers whose clock moves one minute per read."""
    ticks = iter(range(100))
    return Answers(clock=lambda: NOW + timedelta(minutes=next(ticks)))


def test_nothing_is_kept_before_the_first_read(answers: Answers) -> None:
    assert answers.peek("jobs", "ana") is None


def test_the_last_answer_is_kept_with_the_time_its_read_began(answers: Answers) -> None:
    assert answers.run("jobs", "ana", lambda: 1) == 1
    assert answers.run("jobs", "ana", lambda: 2) == 2
    assert answers.peek("jobs", "ana") == Answer(2, NOW + timedelta(minutes=1))


def test_a_person_never_gets_the_answer_of_another(answers: Answers) -> None:
    answers.run("jobs", "ana", lambda: 1)
    assert answers.peek("jobs", "bo") is None
    assert answers.peek("runs", "ana") is None


def test_a_read_that_fails_first_is_a_failure_with_no_answer(answers: Answers) -> None:
    with pytest.raises(RuntimeError):
        answers.run("jobs", "ana", _fail)
    assert answers.peek("jobs", "ana") == Answer(None, None, failed=True)


def test_a_failure_after_a_good_read_keeps_the_answer_and_nothing_of_the_error(answers: Answers) -> None:
    answers.run("jobs", "ana", lambda: 1)
    with pytest.raises(RuntimeError):
        answers.run("jobs", "ana", _fail)
    assert answers.peek("jobs", "ana") == Answer(1, NOW, failed=True)
    assert "watering-can" not in repr(vars(answers))
    answers.run("jobs", "ana", lambda: 3)
    assert answers.peek("jobs", "ana") == Answer(3, NOW + timedelta(minutes=2))


def _within(answers: Answers, inner: Callable[[], Any], outer: Callable[[], Any]) -> None:
    """Begin the read ``outer``, run ``inner`` whole while it is under way, then let it end."""

    def read() -> Any:  # noqa: ANN401 - the answer of a fake read
        with contextlib.suppress(RuntimeError):
            answers.run("jobs", "ana", inner)
        return outer()

    with contextlib.suppress(RuntimeError):
        answers.run("jobs", "ana", read)


def test_a_read_that_began_first_and_ends_last_never_replaces_a_newer_answer(answers: Answers) -> None:
    _within(answers, lambda: "new", lambda: "old")
    assert answers.peek("jobs", "ana") == Answer("new", NOW + timedelta(minutes=1))
    _within(answers, lambda: "newer", _fail)
    assert answers.peek("jobs", "ana") == Answer("newer", NOW + timedelta(minutes=3))


def test_an_older_read_that_ends_after_a_newer_failure_is_shown_as_behind(answers: Answers) -> None:
    _within(answers, _fail, lambda: "old")
    assert answers.peek("jobs", "ana") == Answer("old", NOW, failed=True)


def test_the_answer_used_least_recently_goes_first() -> None:
    small = Answers(max_answers=2)
    for who in ("ana", "bo", "ana", "caio"):
        small.run("jobs", who, lambda: 1)
    assert small.peek("jobs", "bo") is None
    assert small.peek("jobs", "ana") is not None
