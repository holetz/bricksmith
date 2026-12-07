"""``bricksmith bundle adopt``: adoption binds instead of creating, with a fake workspace and a fake CLI."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import adopt, deploy
from bricksmith.dab import genie_preflight as preflight
from bricksmith.dab.model import GenieSpaceResource

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

ORDERS = 'from bricksmith.tasks import Task\nclass Orders(Task):\n    outputs = "orders"\n    def run(self, ctx): ...\n'

SPACES = """
    from bricksmith.dab.genie import GenieSpaceSpec, TableSource

    SALES = GenieSpaceSpec(
        key="sales", title="Sales questions", warehouse_id="w1",
        sources=(TableSource(task="main.sales.orders"),),
    )
    STOCK = GenieSpaceSpec(
        key="stock", title="Stock questions", warehouse_id="w1",
        sources=(TableSource(task="main.sales.orders"),),
    )
"""


class FakeWorkspace:
    def __init__(self, remote: Sequence[tuple[str, str]]) -> None:
        self.remote = list(remote)
        self.writes: list[str] = []

    def spaces(self) -> list[tuple[str, str]]:
        return list(self.remote)


class FakeCli:
    def __init__(self, returncode: int = 0) -> None:
        self.returncode = returncode
        self.calls: list[tuple[list[str], Path]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:
        del env
        self.calls.append((list(args), cwd))
        return deploy.CliResult(self.returncode, "", "no such space" if self.returncode else "")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def project(root: Path, extra: str = "") -> Path:
    (root / "catalogs/main/sales").mkdir(parents=True)
    (root / "catalogs/main/sales/orders.py").write_text(ORDERS, encoding="utf-8")
    (root / "spaces.py").write_text(textwrap.dedent(SPACES), encoding="utf-8")
    (root / "bricksmith.toml").write_text('[bundle]\ngenie_spaces = ["spaces.py"]\n' + extra, encoding="utf-8")
    return root


def run(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    remote: Sequence[tuple[str, str]],
    cli: FakeCli,
    *flags: str,
) -> tuple[int, dict[str, Any], str]:
    monkeypatch.setattr(preflight, "connect", lambda context: FakeWorkspace(remote))  # noqa: ARG005
    monkeypatch.setattr(deploy, "run_cli", cli)
    code = main(["--profile", "p", "bundle", "adopt", "--project", str(root), *flags])
    out = capsys.readouterr().out
    return code, json.loads(out) if "--json" in flags else {}, out


REMOTE = [("s-1", "Sales questions"), ("s-2", "Other")]


def test_the_preview_binds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli()
    code, _, out = run(project(tmp_path), monkeypatch, capsys, REMOTE, cli)
    assert code == 0
    assert "bind genie_spaces.sales -> s-1 (title)" in out
    assert "create genie_spaces.stock" in out
    assert "preview: nothing bound" in out
    assert cli.calls == []


def test_apply_binds_the_match_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli()
    code, payload, _ = run(project(tmp_path), monkeypatch, capsys, REMOTE, cli, "--apply", "--json")
    assert code == 0
    assert payload["applied"] is True
    assert payload["bound"] == {"genie_spaces.sales": "bound"}
    assert cli.calls == [(["bundle", "deployment", "bind", "sales", "s-1", "--auto-approve", "-p", "p"], tmp_path)]


def test_a_declared_id_wins_over_the_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path, '[adopt]\n"genie_spaces.stock" = "s-9"\n')
    code, payload, _ = run(root, monkeypatch, capsys, REMOTE, FakeCli(), "--json")
    assert code == 0
    assert {m["address"]: (m["how"], m["ids"]) for m in payload["matches"]} == {
        "genie_spaces.sales": ("title", ["s-1"]),
        "genie_spaces.stock": ("declared", ["s-9"]),
    }


def test_two_remote_spaces_with_one_title_are_never_guessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli()
    remote = [*REMOTE, ("s-3", "Sales questions")]
    code, _, out = run(project(tmp_path), monkeypatch, capsys, remote, cli, "--apply")
    assert code == 4
    assert "ambiguous genie_spaces.sales: 2 remote spaces" in out
    assert cli.calls == []


def test_a_refused_bind_is_reported_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, _ = run(project(tmp_path), monkeypatch, capsys, REMOTE, FakeCli(1), "--apply", "--json")
    assert code == 4
    assert payload["bound"] == {"genie_spaces.sales": "failed (exit 1): no such space"}


def test_match_is_pure() -> None:
    spaces = [GenieSpaceResource("a", "A", "w", "{}")]
    (found,) = adopt.match(spaces, {}, [])
    assert (found.how, found.ids, found.bindable) == (adopt.CREATE, (), False)
