"""Run each form once: a key made when the form opens names one write, and the same key again gets the first answer.

The keys live in the memory of this process. They cover a second click, a request sent again after an answer that got
lost and two requests at once, not a restart of the portal.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.portal.work.refusals import refuse_write
from bricksmith.portal.work.source import WorkError, WorkRefusedError, WorkUnknownError

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Mapping

    from bricksmith.portal.panel import PortalContext, Run

#: How many finished forms are remembered; the oldest one goes first. A refused form takes no place.
KEPT = 500
MAX_KEY = 100
SENT = "work-form-sent"


@dataclass
class _Form:
    lock: threading.Lock = field(default_factory=threading.Lock)
    done: bool = False
    users: int = 0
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

    def _take(self, name: Hashable) -> _Form:
        with self._lock:
            form = self._forms.setdefault(name, _Form())
            form.users += 1
            return form

    def _give_back(self, name: Hashable, form: _Form, *, finished: bool) -> None:
        """Drop a form that wrote nothing and nobody holds; a ``finished`` one is the newest of the ones kept."""
        with self._lock:
            form.users -= 1
            if finished:
                self._forms.pop(name, None)
                self._forms[name] = form
                done = [n for n, f in self._forms.items() if f.done]
                for old in done[: max(0, len(done) - self._kept)]:
                    del self._forms[old]
            elif not form.done and not form.users and self._forms.get(name) is form:
                del self._forms[name]

    def once(self, name: Hashable, sent: object, write: Callable[[], Any]) -> Any:  # noqa: ANN401 - what the write answers
        """Run ``write`` for the form ``name``, or answer what it answered before; a second one at once waits for it.

        A refusal wrote nothing and is not kept, so the form can be corrected and sent again. A write whose end is
        not known is kept: sending it again could write twice.
        """
        form = self._take(name)
        finished = False
        try:
            with form.lock:
                if form.done:
                    if form.unknown is not None:
                        raise form.unknown
                    if form.sent != sent:
                        text = "This form was already sent with another text, and nothing more was written. Open a new one."  # noqa: E501
                        raise WorkRefusedError(SENT, text, 409)
                    return form.answer
                try:
                    form.answer = write()
                except WorkUnknownError as error:
                    form.done, form.sent, form.unknown, finished = True, sent, error, True
                    raise
                form.done, form.sent, finished = True, sent, True
                return form.answer
        finally:
            self._give_back(name, form, finished=finished)

    def keyed(self, name: str, run: Run) -> Run:
        """Return the panel's write ``name`` made to write once for each ``form_key`` of one person.

        The same key again gets the first answer. A body with no key writes as it is, which keeps a page of an older
        version working. A refusal of the work source is raised as the refusal the screen shows.
        """

        def send(ctx: PortalContext, body: Mapping[str, Any]) -> Any:  # noqa: ANN401 - the panel's JSON
            key = body.get("form_key")
            if key is None:
                return run(ctx, body)
            if not isinstance(key, str) or not 0 < len(key) <= MAX_KEY:
                raise Refused(422, f"form_key is a text of 1 to {MAX_KEY} characters")

            def write() -> Any:  # noqa: ANN401 - the panel's JSON
                try:
                    return run(ctx, body)
                except Refused as refused:
                    if isinstance(refused.__cause__, WorkUnknownError):
                        raise refused.__cause__ from None
                    raise

            sent = {k: v for k, v in body.items() if k != "form_key"}
            try:
                return self.once((ctx.project, ctx.identity, name, key), sent, write)
            except WorkError as error:
                refuse_write(error)

        return send


__all__ = ["KEPT", "MAX_KEY", "Forms"]
