"""Suite-wide bootstrap: the shared fixture library and the layer markers derived from test paths.

Each first-level directory under ``tests/`` is one declared proof layer (``.agents/quenching.json`` holds its reach
and budget, ``tests/README.md`` describes it). Shared fixtures live in ``tests/fixtures/``, one module per layer.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

pytest_plugins = ["tests.fixtures.jvm", "tests.fixtures.remote", "tests.fixtures.unit"]


def pytest_configure(config: pytest.Config) -> None:
    """Give each checkout its own pytest basetemp so parallel worktree slots never prune each other's directories.

    pytest keeps numbered ``pytest-<n>`` directories under one per-user root and prunes old ones when a session
    starts, so two slots running at once delete the directory the other is using. The root is keyed by the
    checkout path and lives outside the checkout, so tests that walk up from ``tmp_path`` never meet this
    repository's own files. An explicit ``--basetemp`` is left alone.
    """
    if config.option.basetemp is not None:
        return
    key = hashlib.sha256(str(config.rootpath.resolve()).encode()).hexdigest()[:12]
    config.option.basetemp = Path(tempfile.gettempdir()) / f"bricksmith-pytest-{key}"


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
