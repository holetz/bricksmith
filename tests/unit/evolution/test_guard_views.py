"""The guard follows views and their consumers between a git base ref and the working tree."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.dashboards import Counter, Dashboard, Dataset, Page, Place, reads
from bricksmith.evolution import guard

from .test_guard import git

if TYPE_CHECKING:
    from pathlib import Path

VIEW = """
    from bricksmith.tasks import View

    class {name}(View):
        def build(self, ctx):
            return "SELECT 1 AS id"
"""
READER = """
    from bricksmith.tasks import Task

    class Report(Task):
        reads = "{read}"

        def run(self, ctx):
            pass
"""


def write(root: Path, name: str, body: str) -> None:
    path = root / "catalogs/main/sales" / f"{name}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body), encoding="utf-8")


def commit(root: Path, message: str) -> None:
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", message)


def project(tmp_path: Path, *, reader: bool) -> Path:
    git(tmp_path, "init", "-q")
    write(tmp_path, "orders_view", VIEW.format(name="OrdersView"))
    if reader:
        write(tmp_path, "report", READER.format(read="orders_view"))
    commit(tmp_path, "one")
    return tmp_path


def rename(root: Path) -> None:
    (root / "catalogs/main/sales/orders_view.py").unlink()
    write(root, "orders_current", VIEW.format(name="OrdersCurrent"))


def test_a_renamed_view_with_a_task_consumer_fails(tmp_path: Path) -> None:
    root = project(tmp_path, reader=True)
    rename(root)
    report = guard(root, "HEAD")
    assert not report.ok
    assert [(v.task, v.kind, v.path) for v in report.violations] == [
        ("main.sales.report", "renamed_view", "main.sales.orders_view")
    ]


def test_a_renamed_view_with_a_declared_consumer_fails(tmp_path: Path) -> None:
    root = project(tmp_path, reader=False)
    rename(root)
    dashboard = Dashboard(
        (Dataset("d", "SELECT id FROM {{orders_view}}"),),
        (Page("p", "P", (Place(Counter("d", "id", "N", "COUNT"), 0, 0, 3, 2),)),),
        display_name="Sales",
    )
    report = guard(root, "HEAD", {"dashboard:sales": reads(dashboard)})
    assert [(v.task, v.kind) for v in report.violations] == [("dashboard:sales", "renamed_view")]


def test_a_removed_view_nobody_reads_is_informational(tmp_path: Path) -> None:
    root = project(tmp_path, reader=False)
    rename(root)
    report = guard(root, "HEAD")
    assert report.ok
    assert report.removed_views == ("main.sales.orders_view",)


def test_an_unchanged_view_passes(tmp_path: Path) -> None:
    root = project(tmp_path, reader=True)
    report = guard(root, "HEAD", {"dashboard:sales": ["orders_view"]})
    assert report.ok
    assert report.removed_views == ()


def test_updating_the_consumer_clears_the_violation(tmp_path: Path) -> None:
    root = project(tmp_path, reader=True)
    rename(root)
    write(root, "report", READER.format(read="orders_current"))
    assert guard(root, "HEAD").ok
