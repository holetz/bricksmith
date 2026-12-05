"""Suite-wide bootstrap: the shared fixture library and the layer markers derived from test paths.

Each first-level directory under ``tests/`` is one declared proof layer (``.agents/quenching.json`` holds its reach
and budget, ``tests/README.md`` describes it). Shared fixtures live in ``tests/fixtures/``, one module per layer.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

pytest_plugins = ["tests.fixtures.jvm", "tests.fixtures.remote", "tests.fixtures.unit"]


STALE_SESSION_SECONDS = 24 * 60 * 60


def pytest_configure(config: pytest.Config) -> None:
    """Give each pytest process its own basetemp so parallel runs never prune each other's directories.

    pytest keeps numbered ``pytest-<n>`` directories under one per-user root and prunes old ones when a session
    starts, and it empties an explicit basetemp before using it, so two runs sharing one directory delete each
    other's trees. Each checkout keeps its own root, keyed by the checkout path and outside the checkout (tests that
    walk up from ``tmp_path`` never meet this repository's own files), and each process takes a unique child of it.
    An explicit ``--basetemp`` is left alone; xdist workers receive one from their controller.
    """
    if config.option.basetemp is not None:
        return
    config.option.basetemp = session_basetemp(checkout_basetemp_root(config.rootpath))


def checkout_basetemp_root(rootpath: Path) -> Path:
    """Return the per-checkout root that holds every session directory of that checkout."""
    key = hashlib.sha256(str(rootpath.resolve()).encode()).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"bricksmith-pytest-{key}"


def session_basetemp(root: Path, *, now: float | None = None) -> Path:
    """Prune stale children of ``root`` and create this process's own session directory under it."""
    root.mkdir(parents=True, exist_ok=True)
    prune_stale_sessions(root, now=time.time() if now is None else now)
    return Path(tempfile.mkdtemp(prefix=f"run-{os.getpid()}-", dir=root))


def prune_stale_sessions(root: Path, *, now: float) -> None:
    """Remove children of ``root`` untouched for longer than ``STALE_SESSION_SECONDS``; races are ignored."""
    for child in root.iterdir():
        try:
            if now - child.lstat().st_mtime <= STALE_SESSION_SECONDS:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        except OSError:
            continue


# QUENCHING PROOF COLLECTION HOOK: BEGIN
PROOF_ROOT = Path(__file__).resolve().parent
LAYER_MARKERS = {
    "contract": "contract",
    "jvm": "jvm",
    "remote": "remote",
    "unit": "unit",
}


def pytest_collection_modifyitems(session: pytest.Session, config: pytest.Config, items: list[pytest.Item]) -> None:
    """Attach the declared marker to each collected test from its first path segment."""
    del session, config
    for item in items:
        try:
            relative = Path(str(item.fspath)).resolve().relative_to(PROOF_ROOT)
        except ValueError:
            continue
        marker = LAYER_MARKERS.get(relative.parts[0]) if relative.parts else None
        if marker:
            item.add_marker(marker)


# QUENCHING PROOF COLLECTION HOOK: END
