"""The last answer a panel gave each person, kept so that Home can show it without asking the panel's source again.

A panel that reads a source runs the read through :meth:`Answers.run`: the answer is kept under the panel's name and the
caller's identity, and a read that fails leaves the answer before it in place and says that a later read failed.
:meth:`Answers.peek` returns what is kept and never reads. Nothing of an error is kept, only that the read failed: its
text can quote an address or a setting.
"""

from __future__ import annotations

import itertools
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

#: How many answers are kept, over every panel and person; the one used least recently goes first.
MAX_ANSWERS = 512


@dataclass(frozen=True)
class Answer:
    """What a panel's source answered last: ``value`` as read ``at`` that time, and whether a later read ``failed``.

    ``at`` is ``None`` while no read has succeeded; ``value`` says nothing then.
    """

    value: Any = None
    at: datetime | None = None
    failed: bool = False


@dataclass(frozen=True)
class _Held:
    answer: Answer
    #: The order in which the reads behind the value and behind the last outcome began.
    value_began: int = -1
    last_began: int = -1


class Answers:
    """The last answer per panel and person; thread-safe, because a panel's summary and inbox are read at once."""

    def __init__(self, *, max_answers: int = MAX_ANSWERS, clock: Callable[[], datetime] | None = None) -> None:
        """Bind how many answers are kept and the clock."""
        self._max, self._clock = max(1, max_answers), clock or (lambda: datetime.now(UTC))
        self._held: OrderedDict[tuple[str, str], _Held] = OrderedDict()
        self._order = itertools.count()
        self._lock = threading.Lock()

    def run[T](self, panel: str, identity: str, read: Callable[[], T]) -> T:
        """Return what ``read`` answers and keep it; when it raises, keep the answer before and pass the error on."""
        with self._lock:
            began = next(self._order)
        at = self._clock()
        try:
            value = read()
        except Exception:
            self._keep((panel, identity), began, None)
            raise
        self._keep((panel, identity), began, Answer(value, at))
        return value

    def _keep(self, key: tuple[str, str], began: int, answer: Answer | None) -> None:
        """Keep an outcome (``None``: the read failed) unless a read that began later has answered already."""
        with self._lock:
            held = self._held.get(key, _Held(Answer()))
            last = max(began, held.last_began)
            if answer is not None and began > held.value_began:
                # a read that began later and failed is still the newest thing known
                failed = held.answer.failed and held.last_began > began
                held = _Held(replace(answer, failed=failed), began, last)
            elif answer is None and began > held.last_began:
                held = _Held(replace(held.answer, failed=True), held.value_began, last)
            self._held[key] = held
            self._held.move_to_end(key)
            while len(self._held) > self._max:
                self._held.popitem(last=False)

    def peek(self, panel: str, identity: str) -> Answer | None:
        """Return what is kept for ``identity``, or ``None`` when no read of ``panel`` has ended yet; never reads."""
        with self._lock:
            held = self._held.get((panel, identity))
            return None if held is None else held.answer


__all__ = ["MAX_ANSWERS", "Answer", "Answers"]
