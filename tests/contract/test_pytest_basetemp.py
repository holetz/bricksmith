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
    STALE_SESSION_SECONDS,
    checkout_basetemp_root,
    prune_stale_sessions,
    pytest_configure,
    session_basetemp,
)

if TYPE_CHECKING:
    import pytest

REPOSITORY = Path(__file__).resolve().parents[2]


def _config(root: Path, basetemp: Path | None = None) -> pytest.Config:
    return SimpleNamespace(rootpath=root, option=SimpleNamespace(basetemp=basetemp))  # type: ignore[return-value]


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


def test_the_hook_sets_a_session_directory_under_the_checkout_root(tmp_path: Path) -> None:
    config = _config(tmp_path)

    pytest_configure(config)

    basetemp = Path(config.option.basetemp)
    try:
        assert basetemp.parent == checkout_basetemp_root(tmp_path)
        assert basetemp.is_dir()
    finally:
        basetemp.rmdir()


def test_an_explicit_basetemp_is_left_alone(tmp_path: Path) -> None:
    explicit = tmp_path / "chosen"
    config = _config(tmp_path, explicit)

    pytest_configure(config)

    assert config.option.basetemp == explicit


_PROBE_CONFTEST = "from tests.conftest import pytest_configure  # noqa: F401\n"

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
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_probe.py"]

    runs = [
        subprocess.Popen(command, cwd=project, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(2)
    ]
    outputs = [run.communicate(timeout=120)[0].decode() for run in runs]

    for run, output in zip(runs, outputs, strict=True):
        assert run.returncode == 0, output
