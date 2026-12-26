"""What the portal counts as waiting for a person: no notice about something not read, and no epic of Tasks."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.cli import _waiting
from bricksmith.portal.panel import Partial, PortalContext
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.work import WaitingItem
from tests.unit.portal.test_portal_tasks import FakeWork

if TYPE_CHECKING:
    from pathlib import Path


class EpicWork(FakeWork):
    """The specs of the Tasks tests, with the epic ``10`` waiting too or with its tasks not read."""

    def __init__(self, *, waits: bool = False, unread: bool = False) -> None:
        super().__init__()
        self.extra = [WaitingItem("10", "approval", "ready and not approved")] if waits else []
        if unread:
            self.rows[0] = replace(self.rows[0], tasks_unread="work-timeout")

    def waiting(self) -> list[WaitingItem]:
        return [*self.extra, *super().waiting()]


@pytest.mark.parametrize("epic", [{"waits": True}, {"unread": True}])
def test_an_epic_changes_nothing_in_the_summary_the_inbox_or_the_decision_queue(
    tmp_path: Path, epic: dict[str, bool]
) -> None:
    ctx = PortalContext(tmp_path, None)  # type: ignore[arg-type]
    panel = Tasks(EpicWork(**epic))  # type: ignore[arg-type]
    summary, decide = panel.summary(ctx), panel.decide(ctx, {})
    assert (summary.state, summary.waiting, summary.partial) == ("attention", 2, False)
    assert summary.text == "6 open · 2 waiting for a decision"
    assert [i.id for i in panel.inbox(ctx)] == ["approval-12", "decision-14"]
    assert [i["spec"] for i in decide["items"]] == ["12", "14"]
    assert not isinstance(decide, Partial)
    assert "tasks_unread" not in decide


@pytest.mark.parametrize(
    ("waiting", "row", "said"),
    [
        (0, {}, "0 waiting"),
        (2, {}, "2 waiting"),
        (2, {"partial": True}, "at least 2 waiting"),
        (2, {"unread": True}, "at least 2 waiting"),
        (0, {"partial": True}, "how many wait is not known"),
        (0, {"unread": True}, "how many wait is not known"),
    ],
)
def test_the_panels_command_never_says_a_count_it_does_not_know(waiting: int, row: dict[str, bool], said: str) -> None:
    rows = [{"unread": False, "partial": False, **row}]
    assert _waiting({"waiting": waiting, "panels": rows}) == said
