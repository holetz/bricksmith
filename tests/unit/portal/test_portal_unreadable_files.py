"""A saved plan or a run log that is there and cannot be opened is said to be unreadable, never absent."""

from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import UsageError
from bricksmith.ops.runlog import DEFAULT_PATH, read_runs
from bricksmith.portal import runplan
from bricksmith.portal.panels.runs import Runs
from bricksmith.portal.registry import Registry, Unavailable
from bricksmith.portal.runplan import DIFFERS, MATCHED
from bricksmith.runner import service
from bricksmith.runner.fingerprint import DEFAULT_DIR, FileFingerprintStore
from tests.unit.portal.test_portal_runplan import ctx_of, log_run, part_run, write_tasks

if TYPE_CHECKING:
    from collections.abc import Callable

#: An invented secret, in the name of the folder the file is in.
SECRET = "s3cr3t-token"  # noqa: S105 - invented


def denied(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Refuse to open the files called ``name``, as a folder nobody may enter does.

    ``is_file`` and ``is_dir`` answer false there, as they do from Python 3.14 on.
    """
    real = {verb: getattr(Path, verb) for verb in ("open", "read_text", "is_file", "is_dir")}

    def opened(verb: str) -> Callable[..., Any]:
        def call(self: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - the real method's
            if self.name == name:
                raise PermissionError(errno.EACCES, "Permission denied", str(self))
            return real[verb](self, *args, **kwargs)

        return call

    def probed(verb: str) -> Callable[[Path], bool]:
        return lambda self: self.name != name and real[verb](self)

    for verb in ("open", "read_text"):
        monkeypatch.setattr(Path, verb, opened(verb))
    for verb in ("is_file", "is_dir"):
        monkeypatch.setattr(Path, verb, probed(verb))


def saved_run(tmp_path: Path) -> tuple[Path, Path]:
    """Return a project with a run of a part of it, and the run's saved plan."""
    project = tmp_path / SECRET
    project.mkdir()
    write_tasks(project)
    part_run(project, "part")
    return project, project / DEFAULT_DIR / "part.json"


def reason_of(project: Path) -> str:
    found = Runs().read_plan(ctx_of(project), {"run_id": "part"})
    assert found["state"] == DIFFERS
    return str(found["reason"])


def test_a_saved_plan_nobody_may_open_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    project, _ = saved_run(tmp_path)
    assert Runs().read_plan(ctx_of(project), {"run_id": "part"})["state"] == MATCHED
    denied(monkeypatch, "part.json")
    reason = reason_of(project)
    assert reason.startswith(f"{runplan.UNREADABLE_RECORD} (PermissionError), and ")
    assert SECRET not in reason + caplog.text


def test_a_folder_in_the_place_of_a_saved_plan_is_unreadable(tmp_path: Path) -> None:
    project, record = saved_run(tmp_path)
    record.unlink()
    assert reason_of(project).startswith(f"{runplan.NOT_SAVED}, and ")
    record.mkdir()
    assert reason_of(project).startswith(f"{runplan.UNREADABLE_RECORD} (IsADirectoryError), and ")


def test_a_run_whose_id_names_no_file_looks_for_none(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    log_run(tmp_path, "../outside", "f" * 64, [])
    (tmp_path / DEFAULT_DIR).mkdir(parents=True)
    (tmp_path / DEFAULT_DIR.parent / "outside.json").write_text(json.dumps({"version": 99}), encoding="utf-8")
    found = Runs().read_plan(ctx_of(tmp_path), {"run_id": "../outside"})
    assert found["reason"].startswith(f"{runplan.NOT_SAVED}, and ")


def test_the_store_tells_an_absent_record_from_one_it_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = saved_run(tmp_path)
    store = FileFingerprintStore(project / DEFAULT_DIR)
    assert store.load("other") is None
    denied(monkeypatch, "part.json")
    with pytest.raises(PermissionError):
        store.load("part")
    with pytest.raises(UsageError):
        store.load("../part")


def test_a_run_log_nobody_may_open_is_not_a_project_with_no_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = saved_run(tmp_path)
    assert read_runs(project / "none.jsonl").runs == []
    denied(monkeypatch, DEFAULT_PATH.name)
    with pytest.raises(PermissionError):
        read_runs(project / DEFAULT_PATH)
    for read in ("runs", "run", "plan"):
        with pytest.raises(Unavailable) as refused:
            Runs().reads()[read](ctx_of(project), {})
        assert str(refused.value) == "the run log could not be read (PermissionError)"


@pytest.mark.parametrize(("there", "error"), [("folder", "IsADirectoryError"), ("file above it", "NotADirectoryError")])
def test_the_panel_of_an_unreadable_run_log_is_not_known(tmp_path: Path, there: str, error: str) -> None:
    log = tmp_path / SECRET / DEFAULT_PATH
    if there == "folder":
        log.mkdir(parents=True)
    else:
        log.parent.parent.mkdir(parents=True)
        log.parent.write_text("", encoding="utf-8")
    panel, ctx = Runs(), ctx_of(tmp_path / SECRET)
    summary = Registry([panel]).summary(panel, ctx)
    assert (summary.state, summary.unread, summary.unset) == ("unknown", True, False)
    assert summary.reason == f"the run log could not be read ({error})"
    assert summary.text == ""


def test_an_unreadable_run_log_stops_no_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / SECRET / DEFAULT_PATH).mkdir(parents=True)
    assert service.past_durations(tmp_path / SECRET) is None
    said = capsys.readouterr().err
    assert said == "the run log could not be read (IsADirectoryError): the tasks run in plan order\n"
