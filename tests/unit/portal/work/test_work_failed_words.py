"""The work source's failures: a refused read says its code alone, a refused write its message with no secret in it."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.work.cli import QuenchingCliSource
from bricksmith.portal.work.gitstore import GitStoreSource
from bricksmith.portal.work.refusals import refuse_read, refuse_write
from bricksmith.portal.work.source import WorkConflictError, WorkError

if TYPE_CHECKING:
    from pathlib import Path

    from tests.fixtures.portal_work import FakeCq

SECRET = "s3cr3tInvented"  # noqa: S105 - looked for in what is shown and logged
QUOTED = f"fatal: unable to access 'https://ana:{SECRET}@garden.example/specs.git/'"


def _source(fake_cq: FakeCq, root: Path) -> QuenchingCliSource:
    return QuenchingCliSource(root, launcher=fake_cq.launcher)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"ok": False, "code": "sp-store-unreadable", "message": QUOTED}, "sp-store-unreadable"),
        ({"ok": False, "code": QUOTED, "message": QUOTED}, "work-refused"),
        ({"schema": QUOTED, "version": QUOTED}, "work-contract-version"),
        (QUOTED, "work-bad-json"),
        ("", "work-exit-2"),
    ],
)
def test_a_refused_read_of_the_launcher_says_its_code_on_every_screen(
    fake_cq: FakeCq, tmp_path: Path, caplog: pytest.LogCaptureFixture, body: object, code: str
) -> None:
    for verb in ("rank", "list --full", "list", "status", "schedule", "activity"):
        fake_cq.reply(verb, body, code=2)
    work, ctx = _source(fake_cq, tmp_path), PortalContext(tmp_path, PortalConfig())
    tasks, portfolio = Tasks(work), Portfolio(work)
    said = []
    for read, query in ((tasks.spec, {"id": "7"}), (tasks.epic, {"id": "7"}), (portfolio.portfolio, {}),
                        (portfolio.deliveries, {}), (portfolio.gantt, {})):  # fmt: skip
        with pytest.raises(Refused) as refused:
            read(ctx, query)
        said.append(refused.value.message)
    assert set(said) == {f"the specs could not be read ({code})"}
    registry = Registry([tasks, portfolio])
    shown = str(registry.inbox(ctx)) + str([registry.summary(p, ctx) for p in registry.panels])
    assert f"WorkError ({code})" in shown
    assert SECRET not in shown + caplog.text


def test_the_summaries_of_both_panels_say_the_code_when_the_launcher_cannot_start(tmp_path: Path) -> None:
    work = QuenchingCliSource(tmp_path, launcher=[str(tmp_path / SECRET)])
    registry, ctx = Registry([Tasks(work), Portfolio(work)]), PortalContext(tmp_path, PortalConfig())
    said = [registry.summary(panel, ctx).reason for panel in registry.panels]
    assert said == ["the summary failed: WorkError (work-launcher-failed)"] * 2


def test_a_refused_write_keeps_the_message_of_the_launcher_without_the_secret(fake_cq: FakeCq, tmp_path: Path) -> None:
    message = f"section Problem is required; {QUOTED}"
    fake_cq.reply("discover", {"ok": False, "code": "sp-usage", "message": message}, code=2)
    with pytest.raises(WorkError) as failed:
        _source(fake_cq, tmp_path).note("7", "x")
    with pytest.raises(Refused) as refused:
        refuse_write(failed.value)
    assert refused.value.status == 422
    assert refused.value.message.startswith("sp-usage: section Problem is required; ")
    assert SECRET not in refused.value.message


@pytest.mark.parametrize("raised", [True, False])
def test_git_that_fails_keeps_its_code_and_none_of_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, raised: bool
) -> None:
    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        if raised:
            raise OSError(5, QUOTED)
        return subprocess.CompletedProcess(argv, 128, "", QUOTED)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(WorkError) as failed:
        GitStoreSource(tmp_path)._git("log")  # noqa: SLF001 - the one door to git
    assert failed.value.code == ("work-git-failed" if raised else "work-store-unreadable")
    assert SECRET not in str(failed.value)


def test_a_launcher_that_cannot_start_says_the_type(tmp_path: Path) -> None:
    with pytest.raises(WorkError) as failed:
        QuenchingCliSource(tmp_path, launcher=[str(tmp_path / SECRET)]).specs()
    assert str(failed.value) == "work-launcher-failed: FileNotFoundError"


def test_a_conflict_and_a_read_only_store_keep_their_status() -> None:
    for refuse in (refuse_read, refuse_write):
        with pytest.raises(Refused, match="the store changed since you loaded it") as moved:
            refuse(WorkConflictError("sp-stale-write", QUOTED))
        assert moved.value.status == 409
        assert SECRET not in moved.value.message
        with pytest.raises(Refused) as closed:
            refuse(WorkError("work-read-only"))
        assert closed.value.status == 403
        with pytest.raises(KeyError):
            refuse(KeyError("not the work source's"))
