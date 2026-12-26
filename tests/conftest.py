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

import pytest

pytest_plugins = ["tests.fixtures.jvm", "tests.fixtures.local_server", "tests.fixtures.remote", "tests.fixtures.unit"]


STALE_SESSION_SECONDS = 24 * 60 * 60
KEEP_TMP_VARIABLE = "BRICKSMITH_KEEP_PYTEST_TMP"
OWNED_BASETEMP = pytest.StashKey[Path]()

# Variables that make git read settings or locations from the caller's environment instead of the test repository.
GIT_ENVIRONMENT_EXACT = frozenset(
    {
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_NAMESPACE",
        "GIT_PREFIX",
    }
)
GIT_ENVIRONMENT_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


def isolate_git_environment(env: dict[str, str], empty_config: Path) -> None:
    """Strip every injected git setting from ``env`` and point the global and system config at an empty file.

    Agent harnesses and shells export ``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_n``/``GIT_CONFIG_VALUE_n`` (for example to
    set ``core.hooksPath``); git applies them to every repository, so they reach the temporary repositories the tests
    create and run hooks or identities that belong to the caller. ``env`` is changed in place.
    """
    for name in list(env):
        if name in GIT_ENVIRONMENT_EXACT or name.startswith(GIT_ENVIRONMENT_PREFIXES):
            del env[name]
    env["GIT_CONFIG_GLOBAL"] = str(empty_config)
    env["GIT_CONFIG_SYSTEM"] = str(empty_config)


_git_scratch: list[Path] = []


def pytest_sessionstart(session: pytest.Session) -> None:
    """Isolate git for every test of this process (an xdist worker runs its own session start too)."""
    del session
    scratch = Path(tempfile.mkdtemp(prefix="git-isolation-"))
    empty_config = scratch / "empty-gitconfig"
    empty_config.write_text("", encoding="utf-8")
    isolate_git_environment(os.environ, empty_config)  # type: ignore[arg-type]
    _git_scratch.append(scratch)


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Remove the empty config directory this process created."""
    del session
    while _git_scratch:
        shutil.rmtree(_git_scratch.pop(), ignore_errors=True)


def pytest_configure(config: pytest.Config) -> None:
    """Give each pytest process its own basetemp so parallel runs never prune each other's directories.

    pytest keeps numbered ``pytest-<n>`` directories under one per-user root and prunes old ones when a session
    starts, and it empties an explicit basetemp before using it, so two runs sharing one directory delete each
    other's trees. Each checkout keeps its own root, keyed by the checkout path and outside the checkout (tests that
    walk up from ``tmp_path`` never meet this repository's own files), and each process takes a unique child of it.
    An explicit ``--basetemp`` is left alone; xdist workers receive one from their controller. The directory this
    process created is recorded on the config so ``pytest_unconfigure`` removes it, and only it.
    """
    if config.option.basetemp is not None:
        return
    basetemp = session_basetemp(checkout_basetemp_root(config.rootpath))
    config.option.basetemp = basetemp
    config.stash[OWNED_BASETEMP] = basetemp


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove the session directory this process created, then its per-checkout root once that is empty.

    Runs after the session ends, whatever its outcome, and under xdist only after every worker finished; workers
    never own a directory because they receive an explicit basetemp. Set ``KEEP_TMP_VARIABLE`` to ``1`` (or pass
    ``--basetemp``) to keep the trees for inspection.
    """
    owned = config.stash.get(OWNED_BASETEMP, None)
    if owned is None or os.environ.get(KEEP_TMP_VARIABLE) == "1":
        return
    remove_session_basetemp(owned)


def remove_session_basetemp(basetemp: Path) -> None:
    """Delete ``basetemp`` and then its parent root when empty; races and leftovers of other sessions are ignored."""
    shutil.rmtree(basetemp, ignore_errors=True)
    try:
        basetemp.parent.rmdir()
    except OSError:
        return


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
