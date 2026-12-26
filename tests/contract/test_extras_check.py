"""The extras check names a lost integration and cannot be silently outgrown by a new extra.

The imports are faked: the project environment leaves the heavy integrations out, and the CI ``extras`` job, which
installs them, is where the real ones run.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import ModuleType

import extras_check
import pytest

pytestmark = pytest.mark.contract

PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"


def _fake_imports(monkeypatch: pytest.MonkeyPatch, *, missing: str | None = None) -> list[str]:
    loaded: list[str] = []

    def load(name: str) -> ModuleType:
        if name == missing:
            msg = f"No module named {name!r}"
            raise ModuleNotFoundError(msg)
        loaded.append(name)
        return ModuleType(name)

    monkeypatch.setattr(extras_check.importlib, "import_module", load)
    return loaded


def test_every_requirement_of_the_extras_is_imported_or_named_as_not_installed() -> None:
    imported, left_out = set(extras_check.MODULES), set(extras_check.NOT_INSTALLED)
    assert not imported & left_out
    assert imported | left_out == set(extras_check.requirements())


def test_what_is_left_out_is_in_no_group_the_extras_job_installs() -> None:
    groups = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["dependency-groups"]
    installed = " ".join([*groups["dev"], *groups["remote"]])
    for name in extras_check.NOT_INSTALLED:
        assert name not in installed


def test_the_check_passes_when_every_installed_integration_imports(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded = _fake_imports(monkeypatch)
    assert extras_check.main() == 0
    assert sorted(loaded) == sorted(extras_check.MODULES.values())
    assert "not installed, not checked: keyring" in capsys.readouterr().out


@pytest.mark.parametrize("name", sorted(extras_check.MODULES))
def test_one_missing_integration_fails_the_check_and_is_named(
    name: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = extras_check.MODULES[name]
    _fake_imports(monkeypatch, missing=module)
    assert extras_check.main() == 1
    assert f"{name}: `import {module}` failed: ModuleNotFoundError" in capsys.readouterr().out


def test_a_requirement_neither_table_knows_fails_the_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_imports(monkeypatch)
    declared = [*extras_check.requirements(), "new-integration"]
    monkeypatch.setattr(extras_check, "requirements", lambda: declared)
    assert extras_check.main() == 1
    assert "new-integration: add its module to MODULES" in capsys.readouterr().out


def test_each_extra_of_a_requirement_is_its_own_entry() -> None:
    entries = [
        'Some-Pkg [Binary, pool] >=3.3,<4; python_version >= "3.12"',
        "some-pkg>=3",
        "other; sys_platform == 'linux'",
    ]
    assert extras_check.names_of(entries) == ["other", "some-pkg", "some-pkg[binary]", "some-pkg[pool]"]


def test_the_binary_extra_of_psycopg_is_checked_after_psycopg_itself() -> None:
    names = extras_check.requirements()
    assert names.index("psycopg") < names.index("psycopg[binary]")
