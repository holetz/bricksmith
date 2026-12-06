"""Each pytest process gets its own basetemp under a per-checkout root, so parallel runs never prune each other's."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from tests.conftest import (
    KEEP_TMP_VARIABLE,
    STALE_SESSION_SECONDS,
    checkout_basetemp_root,
    prune_stale_sessions,
    pytest_configure,
    pytest_unconfigure,
    remove_session_basetemp,
    session_basetemp,
)

if TYPE_CHECKING:
    import pytest

REPOSITORY = Path(__file__).resolve().parents[2]


def _config(root: Path, basetemp: Path | None = None) -> pytest.Config:
    return SimpleNamespace(rootpath=root, option=SimpleNamespace(basetemp=basetemp), stash={})  # type: ignore[return-value]


def test_each_checkout_gets_its_own_root_outside_the_checkout(tmp_path: Path) -> None:
    first, second = tmp_path / "slot-1", tmp_path / "slot-2"
    first.mkdir()
    second.mkdir()

    one, two = checkout_basetemp_root(first), checkout_basetemp_root(second)

    assert one != two
    assert checkout_basetemp_root(first) == one
    for root, checkout in ((one, first), (two, second)):
        assert root.parent == Path(tempfile.gettempdir())
        assert checkout not in root.parents


def test_each_session_in_one_checkout_gets_its_own_directory_under_the_root(tmp_path: Path) -> None:
    root = tmp_path / "root"

    one, two = session_basetemp(root), session_basetemp(root)

    assert one != two
    assert one.parent == root
    assert two.parent == root
    assert one.is_dir()
    assert two.is_dir()
    assert one.name.startswith(f"run-{os.getpid()}-")


def test_stale_sessions_are_pruned_and_fresh_ones_kept(tmp_path: Path) -> None:
    root = tmp_path / "root"
    stale, fresh, stale_file = root / "run-1-old", root / "run-2-new", root / "leftover"
    (stale / "nested").mkdir(parents=True)
    fresh.mkdir()
    stale_file.write_text("x")
    now = time.time()
    old = now - STALE_SESSION_SECONDS - 60
    os.utime(stale, (old, old))
    os.utime(stale_file, (old, old))

    prune_stale_sessions(root, now=now)

    assert not stale.exists()
    assert not stale_file.exists()
    assert fresh.is_dir()


def test_the_hook_sets_a_session_directory_under_the_checkout_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_temp, patched_temp = Path(tempfile.gettempdir()), tmp_path / "tmp"
    patched_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(patched_temp))
    config = _config(tmp_path)

    pytest_configure(config)

    basetemp = Path(config.option.basetemp)
    root = checkout_basetemp_root(tmp_path)
    try:
        assert basetemp.parent == root
        assert root.parent == patched_temp
        assert basetemp.is_dir()
    finally:
        remove_session_basetemp(basetemp)
    assert not root.exists()
    assert not (real_temp / root.name).exists()


def test_an_explicit_basetemp_is_left_alone(tmp_path: Path) -> None:
    explicit = tmp_path / "chosen"
    config = _config(tmp_path, explicit)

    pytest_configure(config)

    assert config.option.basetemp == explicit


def test_a_finished_session_removes_its_directory_and_the_emptied_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    basetemp = session_basetemp(root)
    (basetemp / "test0" / "nested").mkdir(parents=True)
    (basetemp / "test0" / "nested" / "data.txt").write_text("x")

    remove_session_basetemp(basetemp)

    assert not basetemp.exists()
    assert not root.exists()


def test_a_root_still_holding_another_session_survives(tmp_path: Path) -> None:
    root = tmp_path / "root"
    mine, other = session_basetemp(root), session_basetemp(root)

    remove_session_basetemp(mine)

    assert not mine.exists()
    assert other.is_dir()


def test_removing_an_already_missing_directory_is_ignored(tmp_path: Path) -> None:
    remove_session_basetemp(tmp_path / "root" / "run-1-gone")

    assert tmp_path.is_dir()


def test_unconfigure_removes_the_directory_configure_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEEP_TMP_VARIABLE, raising=False)
    config = _config(tmp_path)
    pytest_configure(config)
    basetemp = Path(config.option.basetemp)

    pytest_unconfigure(config)

    assert not basetemp.exists()


def test_unconfigure_never_removes_an_explicit_basetemp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEEP_TMP_VARIABLE, raising=False)
    explicit = tmp_path / "chosen"
    explicit.mkdir()
    config = _config(tmp_path, explicit)
    pytest_configure(config)

    pytest_unconfigure(config)

    assert explicit.is_dir()


def test_the_opt_out_variable_keeps_the_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEEP_TMP_VARIABLE, "1")
    config = _config(tmp_path)
    pytest_configure(config)
    basetemp = Path(config.option.basetemp)
    try:
        pytest_unconfigure(config)

        assert basetemp.is_dir()
    finally:
        remove_session_basetemp(basetemp)


_PROBE_CONFTEST = "from tests.conftest import pytest_configure, pytest_unconfigure  # noqa: F401\n"

_PROBE_TEST = textwrap.dedent(
    """
    import os
    import time
    from pathlib import Path


    def test_my_tree_survives_a_concurrent_session(tmp_path):
        mine = tmp_path / "mine.txt"
        mine.write_text(str(os.getpid()))
        barrier = Path(os.environ["PROBE_BARRIER"])
        (barrier / str(os.getpid())).write_text("started")
        deadline = time.monotonic() + 60
        while len(list(barrier.iterdir())) < 2:
            assert time.monotonic() < deadline, "the other session never started"
            time.sleep(0.05)
        assert mine.read_text() == str(os.getpid())
    """
)


def test_two_concurrent_sessions_in_one_checkout_both_finish_green(tmp_path: Path) -> None:
    project, barrier, system_temp = tmp_path / "project", tmp_path / "barrier", tmp_path / "tmp"
    for directory in (project, barrier, system_temp):
        directory.mkdir()
    (project / "pytest.ini").write_text("[pytest]\n")
    (project / "conftest.py").write_text(_PROBE_CONFTEST)
    (project / "test_probe.py").write_text(_PROBE_TEST)
    environment = {
        **os.environ,
        "PYTHONPATH": str(REPOSITORY),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PROBE_BARRIER": str(barrier),
        "TMPDIR": str(system_temp),
    }
    environment.pop(KEEP_TMP_VARIABLE, None)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_probe.py"]

    runs = [
        subprocess.Popen(command, cwd=project, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(2)
    ]
    outputs = [run.communicate(timeout=120)[0].decode() for run in runs]

    for run, output in zip(runs, outputs, strict=True):
        assert run.returncode == 0, output
    assert list(system_temp.glob("bricksmith-pytest-*")) == []
