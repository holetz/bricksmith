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


def commit(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        write(root, relative, text)
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "more")


NESTED = {
    "lib/kit.py": "KIT = 1\n",
    "tests/web/conftest.py": "from lib.kit import KIT\n",
    "tests/web/test_page.py": "def test_page():\n    assert True\n",
}


def test_a_module_a_nested_conftest_imports_selects_the_tests_of_its_directory(select_repo: Path) -> None:
    commit(select_repo, NESTED)
    touch(select_repo, "lib/kit.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.tests == ("tests/web/test_page.py",)


def _nested(extra: str) -> dict[str, str]:
    return {**NESTED, "tests/web/conftest.py": NESTED["tests/web/conftest.py"] + extra}


@pytest.mark.parametrize(
    "hook",
    [
        "\n\ndef pytest_collection_modifyitems(items):\n    del items\n    print(KIT)\n",
        "\n\nLABEL = str(KIT)\n\n\ndef pytest_configure(config):\n    del config\n    print(LABEL)\n",
        "\n\ndef pytest_configure(config):\n    del config\n    from lib.kit import KIT as inner\n    print(inner)\n",
        "\n\ndef pytest_configure(config):\n    del config\n    __import__('lib.kit')\n",
    ],
)
def test_a_nested_conftest_with_a_hook_that_uses_the_changed_module_still_selects_everything(
    select_repo: Path, hook: str
) -> None:
    commit(select_repo, _nested(hook))
    touch(select_repo, "lib/kit.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert report.reasons == ("tests/web/conftest.py imports a changed module",)


def test_a_nested_conftest_with_a_hook_that_uses_no_changed_module_selects_its_directory(select_repo: Path) -> None:
    hook = "\n\ndef pytest_collection_modifyitems(items):\n    del items\n"
    hook += "\n\ndef pytest_configure(config):\n    del config\n"
    commit(select_repo, _nested(hook))
    touch(select_repo, "lib/kit.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.tests == ("tests/web/test_page.py",)


SCOPED = """
from pathlib import Path

import pytest


def pytest_collection_modifyitems(items):
    \"\"\"Skip the tests here unless enabled.\"\"\"
    enabled = bool(KIT)
    skip = pytest.mark.skip(reason="off")
    here = Path(__file__).parent
    for item in items:
        if Path(str(item.fspath)).is_relative_to(here):
            if not enabled:
                item.add_marker(skip)
"""


def test_a_directory_scoped_collection_hook_selects_only_its_directory(select_repo: Path) -> None:
    commit(select_repo, {**_nested(SCOPED), "tests/other/test_other.py": "def test_other():\n    assert True\n"})
    touch(select_repo, "lib/kit.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.tests == ("tests/web/test_page.py",)


def test_a_collection_hook_that_marks_every_item_through_the_session_selects_everything(select_repo: Path) -> None:
    hook = SCOPED.replace(
        "def pytest_collection_modifyitems(items):", "def pytest_collection_modifyitems(session, items):"
    )
    hook = hook.replace(
        "                item.add_marker(skip)\n",
        "                for other in session.items:\n                    other.add_marker(skip)\n",
    )
    commit(select_repo, _nested(hook))
    touch(select_repo, "lib/kit.py")
    assert select_affected(select_repo, "HEAD").everything


def test_a_directory_hook_scoped_to_the_resolved_file_directory_stays_scoped(select_repo: Path) -> None:
    commit(select_repo, _nested(SCOPED.replace("Path(__file__).parent", "Path(__file__).resolve().parent")))
    touch(select_repo, "lib/kit.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.tests == ("tests/web/test_page.py",)


def test_a_root_conftest_that_star_imports_an_autouse_override_selects_everything(select_repo: Path) -> None:
    conftest = "from tests.helpers.autos import *\n# remote_table is overridden there\n" + PLUGGED["tests/conftest.py"]
    files = {**PLUGGED, "tests/conftest.py": conftest, "tests/helpers/autos.py": OVERRIDE}
    commit(select_repo, files)
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything or "tests/deep/test_plain.py" in report.tests


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("        if Path(str(item.fspath)).is_relative_to(here):\n", "        if enabled:\n"),
        ("                item.add_marker(skip)\n", "                items.sort(key=str)\n"),
        ("    here = Path(__file__).parent\n", "    here = Path(str(KIT))\n"),
        (
            "                item.add_marker(skip)\n",
            "                item.add_marker(skip)\n        else:\n            items.clear()\n",
        ),
        ("def pytest_collection_modifyitems(items):", "def pytest_sessionfinish(items):"),
        ("    for item in items:\n", "    items.clear()\n    for item in items:\n"),
        ("    here = Path(__file__).parent\n", "    here = Path(__file__).parent.parent\n"),
        ("    here = Path(__file__).parent\n", "    here = Path(__file__).resolve().parent.parent\n"),
        ("                item.add_marker(skip)\n", "                item.session.items[0].add_marker(skip)\n"),
        (
            "                item.add_marker(skip)\n",
            "                every = item\n                every.session.items[0].add_marker(skip)\n",
        ),
    ],
)
def test_a_collection_hook_that_may_act_on_other_items_selects_everything(
    select_repo: Path, old: str, new: str
) -> None:
    assert old in SCOPED
    commit(select_repo, _nested(SCOPED.replace(old, new)))
    touch(select_repo, "lib/kit.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything


PLUGIN = """
    import pytest

    from lib.remote import connect


    @pytest.fixture
    def remote_link():
        return connect()


    @pytest.fixture(name="remote_table")
    def make_table(remote_link):
        return remote_link
"""

PLUGGED = {
    "lib/remote.py": "def connect():\n    return 1\n",
    "tests/conftest.py": 'pytest_plugins = ["tests.fixtures.remote"]\n',
    "tests/fixtures/remote.py": PLUGIN,
    "tests/deep/conftest.py": (
        "import pytest\n\n\n@pytest.fixture\ndef deep_user(remote_table):\n    return remote_table\n"
    ),
    "tests/deep/test_deep.py": "def test_deep(deep_user):\n    assert deep_user\n",
    "tests/deep/test_plain.py": "def test_plain():\n    assert True\n",
    "tests/test_remote.py": "def test_link(remote_link):\n    assert remote_link\n",
    "tests/test_marked.py": (
        'import pytest\n\n\n@pytest.mark.usefixtures("remote_table")\ndef test_marked():\n    assert True\n'
    ),
    "tests/test_dynamic.py": "def test_dynamic(request):\n    name = 'x'\n    assert request.getfixturevalue(name)\n",
}


def test_a_module_reached_through_a_root_plugin_selects_the_users_of_its_fixtures(select_repo: Path) -> None:
    commit(select_repo, PLUGGED)
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert report.tests == (
        "tests/deep/test_deep.py",
        "tests/test_dynamic.py",
        "tests/test_marked.py",
        "tests/test_remote.py",
    )


@pytest.mark.parametrize(
    ("extra", "why"),
    [
        ("\n\n@pytest.fixture(autouse=True)\ndef always():\n    return 1\n", "fixture always is autouse"),
        ("\n\ndef pytest_configure(config):\n    connect()\n", "it has a pytest hook that uses a changed module"),
        ("\n\n@pytest.fixture(name=NAME)\ndef named():\n    return 1\n", "fixture named has a computed name"),
        ('\n\npytest_plugins = ["tests.fixtures.more"]\n', "it declares its own pytest_plugins"),
    ],
)
def test_a_plugin_that_cannot_be_read_statically_still_selects_everything(
    select_repo: Path, extra: str, why: str
) -> None:
    commit(select_repo, {**PLUGGED, "tests/fixtures/remote.py": textwrap.dedent(PLUGIN) + extra})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert report.reasons == (
        f"tests/conftest.py imports a changed module through plugin tests/fixtures/remote.py: {why}",
    )


AUTOUSE = "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef deep_auto(remote_table):\n    return remote_table\n"


def test_an_autouse_fixture_on_a_plugin_fixture_selects_every_test_of_its_directory(select_repo: Path) -> None:
    commit(select_repo, {**PLUGGED, "tests/deep/conftest.py": AUTOUSE})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert "tests/deep/test_plain.py" in report.tests
    assert "tests/test_cleaning.py" not in report.tests


OVERRIDE = (
    "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef remote_table(remote_table):\n    return remote_table\n"
)


def test_an_autouse_override_of_a_plugin_fixture_selects_every_test_of_its_directory(select_repo: Path) -> None:
    commit(select_repo, {**PLUGGED, "tests/deep/conftest.py": OVERRIDE})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert "tests/deep/test_plain.py" in report.tests
    assert "tests/test_cleaning.py" not in report.tests


def test_an_autouse_override_at_a_tests_root_selects_everything(select_repo: Path) -> None:
    commit(select_repo, {**PLUGGED, "tests/autos.py": OVERRIDE})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything


def test_an_autouse_host_at_a_tests_root_selects_everything(select_repo: Path) -> None:
    commit(select_repo, {**PLUGGED, "tests/autos.py": AUTOUSE})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert report.reasons == (
        "tests/conftest.py imports a changed module: an undecidable fixture host in tests uses it",
    )


def test_a_root_conftest_that_only_names_plugins_adds_no_directory_when_it_mentions_a_fixture(
    select_repo: Path,
) -> None:
    conftest = "# remote_table comes from the plugin\n" + PLUGGED["tests/conftest.py"]
    commit(select_repo, {**PLUGGED, "tests/conftest.py": conftest})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert "tests/deep/test_plain.py" not in report.tests


def test_a_root_conftest_with_a_hook_that_uses_a_changed_module_selects_everything_on_the_plugin_path(
    select_repo: Path,
) -> None:
    conftest = "import importlib\n\n" + PLUGGED["tests/conftest.py"]
    conftest += (
        "\n\ndef pytest_configure(config):\n    del config\n    importlib.import_module('tests.fixtures.remote')\n"
    )
    commit(select_repo, {**PLUGGED, "tests/conftest.py": conftest})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    why = "the conftest has a pytest hook that uses a changed module"
    assert report.reasons == (f"tests/conftest.py imports a changed module through pytest_plugins: {why}",)


def test_a_root_conftest_with_hooks_that_use_no_changed_module_keeps_the_plugin_narrowing(select_repo: Path) -> None:
    conftest = PLUGGED["tests/conftest.py"] + "\n\ndef pytest_configure(config):\n    del config\n"
    commit(select_repo, {**PLUGGED, "tests/conftest.py": conftest})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert not report.everything
    assert "tests/deep/test_plain.py" not in report.tests
    assert "tests/test_remote.py" in report.tests


def test_a_plugin_outside_the_tests_roots_selects_everything(select_repo: Path) -> None:
    conftest = 'pytest_plugins = ["tests.fixtures.remote", "lib.plugin"]\n'
    commit(select_repo, {**PLUGGED, "tests/conftest.py": conftest, "lib/plugin.py": "VALUE = 1\n"})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    why = "tests/conftest.py names the plugin lib/plugin.py outside the tests roots"
    assert report.reasons == (f"tests/conftest.py imports a changed module through pytest_plugins: {why}",)


def test_a_root_conftest_importing_beside_its_plugins_still_selects_everything(select_repo: Path) -> None:
    conftest = 'from lib.remote import connect\n\npytest_plugins = ["tests.fixtures.remote"]\n'
    commit(select_repo, {**PLUGGED, "tests/conftest.py": conftest})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert report.reasons == ("tests/conftest.py imports a changed module",)


def test_computed_plugin_names_still_select_everything(select_repo: Path) -> None:
    conftest = 'NAMES = ["tests.fixtures.remote"]\npytest_plugins = NAMES\n'
    commit(select_repo, {**PLUGGED, "tests/conftest.py": conftest})
    touch(select_repo, "lib/remote.py")
    report = select_affected(select_repo, "HEAD")
    assert report.everything
    assert report.reasons == ("tests/conftest.py imports a changed module and its pytest_plugins cannot be read",)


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
