"""A diff selects the tasks downstream of the changed code, then the spaces, dashboards, docs and tests reading them."""

from __future__ import annotations

import os
import subprocess
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.affected import AffectedSettings, changed_paths, load_affected_settings, select_affected
from bricksmith.errors import ConfigError, ValidationError

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.affected import AffectedReport

ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}

PROJECT = """
    [tasks]
    root = "catalogs"

    [bundle]
    genie_spaces = ["spaces/questions.py"]

    [affected]
    dashboards = ["boards/overview.py"]
    ignore = ["notes/*.txt"]
"""

FILES = {
    "lib/__init__.py": "",
    "lib/cleaning.py": "def tidy(value):\n    return value\n",
    "lib/helpers.py": "SHARED = 1\n",
    "catalogs/main/shop/raw.py": """
        from bricksmith.tasks import Task

        class Raw(Task):
            def run(self, ctx):
                ctx.write("raw", 1)
    """,
    "catalogs/main/shop/clean.py": """
        from bricksmith.tasks import Task

        class Clean(Task):
            def run(self, ctx):
                from lib.cleaning import tidy

                ctx.write("clean", tidy(ctx.read("raw")))
    """,
    "catalogs/main/shop/summary.py": """
        from bricksmith.tasks import Task

        class Summary(Task):
            def run(self, ctx):
                ctx.write("summary", ctx.read("clean"))
    """,
    "catalogs/main/side/other.py": """
        from bricksmith.tasks import Task

        class Other(Task):
            def run(self, ctx):
                ctx.write("other", 1)
    """,
    "spaces/questions.py": """
        from bricksmith.dab.genie import GenieSpaceSpec, TableSource

        SHOP = GenieSpaceSpec("shop", "Shop", "w", sources=(TableSource(task="main.shop.summary"),))
        SIDE = GenieSpaceSpec("side", "Side", "w", sources=(TableSource(task="main.side.other"),))
    """,
    "boards/overview.py": """
        from bricksmith.dashboards import Dashboard, Dataset

        OVERVIEW = Dashboard((Dataset("rows", "SELECT total FROM {{summary}}"),), (), display_name="Overview")
        SIDE = Dashboard((Dataset("rows", "SELECT n FROM {{main.side.other}}"),), (), display_name="Side")
    """,
    "docs/shop.md": "# Shop\n\nThe table `main.shop.summary` totals the cleaned rows.\n",
    "docs/side.md": "# Side\n\nReads `main.side.other`.\n",
    "docs/lib.md": '---\ntitle: "Library"\nresource: "lib/**"\n---\n\n# Library\n',
    "docs/plain.md": "# Plain\n",
    "tests/conftest.py": "from lib.helpers import SHARED\n",
    "tests/test_cleaning.py": "from lib.cleaning import tidy\n\ndef test_tidy():\n    assert tidy(1) == 1\n",
    "tests/test_summary.py": 'TASK = "main.shop.summary"\n\ndef test_name():\n    assert TASK\n',
    "tests/test_side.py": 'TASK = "main.side.other"\n\ndef test_name():\n    assert TASK\n',
    "tests/test_assets.py": 'from pathlib import Path\n\ndef test_assets():\n    assert Path("assets").name\n',
    "tests/data/sample.csv": "a,b\n1,2\n",
    "tests/data/test_sample.py": "def test_sample():\n    assert True\n",
    "assets/readme.txt": "assets\n",
    "notes/todo.txt": "later\n",
}

ALL_TESTS = (
    "tests/data/test_sample.py",
    "tests/test_assets.py",
    "tests/test_cleaning.py",
    "tests/test_side.py",
    "tests/test_summary.py",
)


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env={**os.environ, **ENV})


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


@pytest.fixture
def select_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root, "bricksmith.toml", PROJECT)
    for relative, text in FILES.items():
        write(root, relative, text)
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "base")
    return root


def touch(root: Path, relative: str, extra: str = "\n# changed\n") -> None:
    path = root / relative
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")


def selected(report: AffectedReport) -> dict[str, tuple[str, ...]]:
    return {
        "tasks": report.tasks,
        "genie_spaces": report.genie_spaces,
        "dashboards": report.dashboards,
        "docs": report.docs,
        "tests": report.tests,
    }


def test_a_helper_change_selects_its_tasks_downstream_and_what_reads_them(select_repo: Path) -> None:
    touch(select_repo, "lib/cleaning.py")
    report = select_affected(select_repo, "HEAD")
    assert report.changed == ("lib/cleaning.py",)
    assert not report.everything
    assert selected(report) == {
        "tasks": ("main.shop.clean", "main.shop.summary"),
        "genie_spaces": ("shop",),
        "dashboards": ("boards/overview.py:OVERVIEW",),
        "docs": ("docs/lib.md", "docs/shop.md"),
        "tests": ("tests/test_cleaning.py", "tests/test_summary.py"),
    }
    assert report.findings == ()


def test_a_leaf_task_change_selects_only_that_task_and_its_readers(select_repo: Path) -> None:
    touch(select_repo, "catalogs/main/side/other.py")
    assert selected(select_affected(select_repo, "HEAD")) == {
        "tasks": ("main.side.other",),
        "genie_spaces": ("side",),
        "dashboards": ("boards/overview.py:SIDE",),
        "docs": ("docs/side.md",),
        "tests": ("tests/test_side.py",),
    }


def test_a_committed_change_is_read_against_the_merge_base(select_repo: Path) -> None:
    touch(select_repo, "catalogs/main/shop/summary.py")
    git(select_repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-am", "change")
    report = select_affected(select_repo, "HEAD~1")
    assert report.tasks == ("main.shop.summary",)
    assert report.tests == ("tests/test_summary.py",)


@pytest.mark.parametrize("relative", ["mystery.bin", "bricksmith.toml"])
def test_an_unknown_path_or_the_project_file_selects_everything(select_repo: Path, relative: str) -> None:
    if relative == "bricksmith.toml":
        touch(select_repo, relative)
    else:
        write(select_repo, relative, "?")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert len(report.reasons) == 1
    assert report.reasons[0].startswith(relative)
    assert report.tasks == ("main.shop.clean", "main.shop.raw", "main.shop.summary", "main.side.other")
    assert report.genie_spaces == ("shop", "side")
    assert report.dashboards == ("boards/overview.py:OVERVIEW", "boards/overview.py:SIDE")
    assert report.docs == ("docs/lib.md", "docs/plain.md", "docs/shop.md", "docs/side.md")
    assert report.tests == ALL_TESTS


def test_an_ignored_path_selects_nothing(select_repo: Path) -> None:
    touch(select_repo, "notes/todo.txt")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert selected(report) == dict.fromkeys(selected(report), ())


def test_a_deleted_module_falls_back_to_everything(select_repo: Path) -> None:
    (select_repo / "lib/cleaning.py").unlink()
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert "deleted module" in report.reasons[0]


def test_a_module_the_conftest_imports_selects_everything(select_repo: Path) -> None:
    touch(select_repo, "lib/helpers.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert report.reasons == ("tests/conftest.py imports a changed module",)


def test_a_changed_test_selects_only_itself(select_repo: Path) -> None:
    touch(select_repo, "tests/test_side.py")
    assert selected(select_affected(select_repo, "HEAD")) == {
        "tasks": (),
        "genie_spaces": (),
        "dashboards": (),
        "docs": (),
        "tests": ("tests/test_side.py",),
    }


def test_test_data_selects_the_tests_of_its_folder(select_repo: Path) -> None:
    touch(select_repo, "tests/data/sample.csv", "3,4\n")
    assert select_affected(select_repo, "HEAD").tests == ("tests/data/test_sample.py",)


def test_a_file_a_test_names_selects_that_test(select_repo: Path) -> None:
    touch(select_repo, "assets/readme.txt")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.tests == ("tests/test_assets.py",)


def test_a_doc_change_selects_that_doc(select_repo: Path) -> None:
    touch(select_repo, "docs/plain.md")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.docs == ("docs/plain.md",)
    assert report.tasks == ()


def test_an_untracked_module_counts_as_a_change(select_repo: Path) -> None:
    write(select_repo, "lib/extra.py", "from lib.cleaning import tidy\n")
    report = select_affected(select_repo, "HEAD")
    assert report.changed == ("lib/extra.py",)
    assert not report.everything


def test_a_bad_base_ref_is_a_validation_error(select_repo: Path) -> None:
    with pytest.raises(ValidationError, match="git rev-parse failed"):
        select_affected(select_repo, "no-such-ref")
    with pytest.raises(ValidationError, match="invalid base ref"):
        select_affected(select_repo, "--all")


def test_paths_outside_a_project_subdirectory_select_nothing(tmp_path: Path) -> None:
    root = tmp_path / "mono"
    root.mkdir()
    git(root, "init", "-q")
    write(root, "proj/notes.md", "a\n")
    write(root, "elsewhere/data.txt", "a\n")
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "base")
    touch(root, "elsewhere/data.txt")
    touch(root, "proj/notes.md")
    changes = changed_paths(root / "proj", "HEAD")
    assert changes.paths == ("notes.md",)
    assert changes.outside == ("elsewhere/data.txt",)


def test_the_affected_table_is_read_and_checked(tmp_path: Path) -> None:
    assert load_affected_settings(tmp_path) == AffectedSettings()
    write(tmp_path, "bricksmith.toml", '[affected]\ndocs = ["guide"]\nglobal = ["ci/**"]\n')
    settings = load_affected_settings(tmp_path)
    assert settings.docs == ("guide",)
    assert settings.always == ("ci/**",)
    assert settings.tests == ("tests",)
    write(tmp_path, "bricksmith.toml", '[affected]\nunknown = ["x"]\n')
    with pytest.raises(ConfigError, match="unknown"):
        load_affected_settings(tmp_path)
    write(tmp_path, "bricksmith.toml", '[affected]\ndocs = "guide"\n')
    with pytest.raises(ConfigError, match="list of strings"):
        load_affected_settings(tmp_path)


def test_a_global_glob_selects_everything(select_repo: Path) -> None:
    write(select_repo, "ci/run.txt", "x")
    report = select_affected(
        select_repo, "HEAD", AffectedSettings(always=("ci/**",), dashboards=("boards/overview.py",))
    )
    assert report.everything
    assert report.reasons == ("ci/run.txt: changes the whole project",)
