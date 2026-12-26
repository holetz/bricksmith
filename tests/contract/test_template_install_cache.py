"""The template install test never caches the wheel it builds: each run would leave one more copy of bricksmith."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from tests.contract import test_template_install as install

if TYPE_CHECKING:
    import pytest


def test_the_built_wheel_is_installed_without_the_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def run(command: list[str], *_: object, **__: object) -> subprocess.CompletedProcess[str]:  # runs nothing
        commands.append(command)
        if "--wheel" in command:
            out = Path(command[command.index("--out-dir") + 1])
            out.mkdir()
            (out / "bricksmith-0-py3-none-any.whl").write_bytes(b"")
        if "copy" in command:
            Path(command[-1]).mkdir()
        return subprocess.CompletedProcess(command, 0, "customer_spend example" if "list" in command else '"example"')

    monkeypatch.setattr(install, "_run", run)
    install.test_a_rendered_project_installs_the_built_wheel_and_plans_offline(tmp_path)

    wheel = str(tmp_path / "wheels" / "bricksmith-0-py3-none-any.whl")
    (installing,) = [c for c in commands if wheel in c]
    assert "--no-cache" in installing
    (sync,) = [c for c in commands if "sync" in c and "--find-links" in c]
    assert sync[sync.index("--no-install-package") + 1] == "bricksmith"  # the sync would install it through the cache
