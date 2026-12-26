"""Run each form once: a key made when the form opens names one write, and the same key again gets the first answer.

The keys live in the memory of this process. They cover a second click, a request sent again after an answer that got
lost and two requests at once, not a restart of the portal.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.portal.work.source import WorkRefusedError, WorkUnknownError

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable

#: How many forms are remembered; the oldest finished one goes first.
KEPT = 500
MAX_KEY = 100
SENT = "work-form-sent"


@dataclass
class _Form:
    lock: threading.Lock = field(default_factory=threading.Lock)
    done: bool = False
    sent: object = None
    answer: Any = None
    unknown: WorkUnknownError | None = None


class Forms:
    """The answers of the forms sent, by who sent them and the key of the form."""

    def __init__(self, kept: int = KEPT) -> None:
        """Remember ``kept`` finished forms."""
        self._kept = kept
        self._lock = threading.Lock()
        self._forms: dict[Hashable, _Form] = {}

    def _form(self, name: Hashable) -> _Form:
        with self._lock:
            form = self._forms.setdefault(name, _Form())
            finished = [n for n, f in self._forms.items() if f.done and f is not form]
            for old in finished[: max(0, len(self._forms) - self._kept)]:
                del self._forms[old]
            return form

    def once(self, name: Hashable, sent: object, write: Callable[[], Any]) -> Any:  # noqa: ANN401 - what the write answers
        """Run ``write`` for the form ``name``, or answer what it answered before; a second one at once waits for it.

        A refusal wrote nothing and is not kept, so the form can be corrected and sent again. A write whose end is
        not known is kept: sending it again could write twice.
        """
        form = self._form(name)
        with form.lock:
            if form.done:
                if form.unknown is not None:
                    raise form.unknown
                if form.sent != sent:
                    text = "This form was already sent with another text, and nothing more was written. Open a new one."
                    raise WorkRefusedError(SENT, text, 409)
                return form.answer
            try:
                form.answer = write()
            except WorkUnknownError as error:
                form.done, form.sent, form.unknown = True, sent, error
                raise
            form.done, form.sent = True, sent
            return form.answer


__all__ = ["KEPT", "MAX_KEY", "Forms"]
