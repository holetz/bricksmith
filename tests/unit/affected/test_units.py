"""A diff names the deployment units it reaches: task code without the downstream closure, unit roots, pins."""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.affected import select_units
from bricksmith.affected.units import pin_changes
from bricksmith.cli.main import main
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from pathlib import Path

ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}

PROJECT = """
    [bundle]
    genie_spaces = ["spaces/questions.py"]

    [bundle.artifact]
    package = "shop"
    source = "shop=={version}"

    [jobs.load]
    select = ["main.raw.*"]

    [jobs.report]
    select = ["main.sales.*"]
    contracts = { "main.raw.*" = "trigger" }

    [units.ingest]
    select = ["main.raw.*"]
    version = "1.0.0"

    [units.serve]
    select = ["main.sales.*"]
    version = "1.0.0"
    owns = { "genie_spaces.sales" = "answers questions on the sales tables" }
"""

FILES = {
    ".gitignore": "__pycache__/\n",
    "lib/__init__.py": "",
    "lib/clean.py": "def tidy(value):\n    return value\n",
    "lib/money.py": "def cents(value):\n    return value\n",
    "catalogs/main/raw/pull.py": """
        from bricksmith.tasks import Task

        class Pull(Task):
            outputs = "pulled"

            def run(self, ctx):
                from lib.clean import tidy

                ctx.write("pulled", tidy(1))
    """,
    "catalogs/main/sales/orders.py": """
        from bricksmith.tasks import Task

        class Orders(Task):
            outputs = "orders"
            reads = "raw.pulled"

            def run(self, ctx):
                from lib.money import cents

                ctx.write("orders", cents(ctx.read("raw.pulled")))
    """,
    "spaces/questions.py": """
        from bricksmith.dab.genie import GenieSpaceSpec, TableSource

        SALES = GenieSpaceSpec("sales", "Sales", "w", sources=(TableSource(task="main.sales.orders"),))
    """,
    "units/ingest/databricks.yml": "bundle:\n  name: shop_ingest\n",
    "units/serve/databricks.yml": "bundle:\n  name: shop_serve\n",
}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env={**os.environ, **ENV})


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def touch(root: Path, relative: str, extra: str = "\n# changed\n") -> None:
    path = root / relative
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")


@pytest.fixture
def units_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root, "bricksmith.toml", PROJECT)
    for relative, text in FILES.items():
        write(root, relative, text)
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "base")
    return root


def test_a_change_in_one_units_task_code_selects_only_that_unit(units_repo: Path) -> None:
    touch(units_repo, "catalogs/main/raw/pull.py")
    report = select_units(units_repo, "HEAD")
    assert not report.everything
    assert report.names == ("ingest",)
    assert report.units[0].reasons == ("task code: main.raw.pull (catalogs/main/raw/pull.py)",)


def test_shared_code_selects_the_units_that_import_it(units_repo: Path) -> None:
    touch(units_repo, "lib/money.py")
    report = select_units(units_repo, "HEAD")
    assert report.names == ("serve",)
    assert report.units[0].reasons == ("task code: main.sales.orders (catalogs/main/sales/orders.py)",)


def test_a_unit_root_and_an_owned_genie_space_select_their_unit(units_repo: Path) -> None:
    touch(units_repo, "units/ingest/databricks.yml")
    assert select_units(units_repo, "HEAD").units[0].reasons == ("unit root: units/ingest/databricks.yml",)
    touch(units_repo, "spaces/questions.py")
    report = select_units(units_repo, "HEAD")
    assert report.names == ("ingest", "serve")
    assert report.units[1].reasons == ("Genie space: sales (spaces/questions.py)",)


def test_a_version_bump_selects_only_the_unit_it_pins(units_repo: Path) -> None:
    project = units_repo / "bricksmith.toml"
    text = project.read_text(encoding="utf-8")
    project.write_text(
        text.replace('select = ["main.sales.*"]\nversion = "1.0.0"', 'select = ["main.sales.*"]\nversion = "1.1.0"'),
        encoding="utf-8",
    )
    report = select_units(units_repo, "HEAD")
    assert not report.everything
    assert [(hit.name, hit.reasons) for hit in report.units] == [("serve", ("version pin: 1.0.0 -> 1.1.0",))]


def test_any_other_project_file_change_selects_every_unit(units_repo: Path) -> None:
    touch(units_repo, "bricksmith.toml", '\n[jobs.extra]\nselect = ["main.raw.*"]\n')
    report = select_units(units_repo, "HEAD")
    assert report.everything
    assert report.reasons[0].startswith("bricksmith.toml")
    assert report.names == ("ingest", "serve")


def test_pin_changes_reads_only_unit_versions() -> None:
    old = '[units.a]\nselect = ["x"]\nversion = "1"\n'
    assert pin_changes(old, old.replace('"1"', '"2"')) == {"a": ("1", "2")}
    assert pin_changes(old, old.replace('"x"', '"y"')) is None
    assert pin_changes(old, "not = [toml") is None
    assert pin_changes(old, old) == {}


def test_a_project_without_units_is_refused(units_repo: Path) -> None:
    write(units_repo, "bricksmith.toml", '[tasks]\nroot = "catalogs"\n')
    with pytest.raises(ValidationError, match="one bundle"):
        select_units(units_repo, "HEAD")


def test_the_cli_prints_the_reached_units(units_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    touch(units_repo, "lib/clean.py")
    assert main(["--json", "tasks", "affected", "--project", str(units_repo), "--base", "HEAD", "--units"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [unit["name"] for unit in payload["units"]] == ["ingest"]
    assert main(["tasks", "affected", "--project", str(units_repo), "--base", "HEAD", "--units"]) == 0
    assert "  ingest\n    task code: main.raw.pull" in capsys.readouterr().out
