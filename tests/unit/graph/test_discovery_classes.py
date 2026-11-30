"""Static discovery of task classes: base resolution, inherited attributes and method read inference."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.tasks import base as task_base
from bricksmith.tasks.base import BUILTIN_BASES, Task
from bricksmith.tasks.discovery import Discovery, discover
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from bricksmith.tasks.discovery import TaskDefinition


def found(root: Path, files: dict[str, str]) -> Discovery:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return discover(load_project(root))


def by_name(discovery: Discovery) -> dict[str, TaskDefinition]:
    return {item.declaration.name: item for item in discovery.definitions}


def reads(definition: TaskDefinition) -> set[tuple[str, str, str]]:
    return {(site.reference, site.kind, site.provenance) for site in definition.reads}


def test_every_bricksmith_import_form_resolves_the_base(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": "from bricksmith.tasks import Task\nclass A(Task):\n    pass\n",
        "catalogs/main/s/b.py": "from bricksmith.tasks import Task as Base\nclass B(Base):\n    pass\n",
        "catalogs/main/s/c.py": "import bricksmith.tasks as t\nclass C(t.Task):\n    pass\n",
        "catalogs/main/s/d.py": "import bricksmith.tasks\nclass D(bricksmith.tasks.Task):\n    pass\n",
        "catalogs/main/s/e.py": "from bricksmith import tasks\nclass E(tasks.Task):\n    pass\n",
        "catalogs/main/s/f.py": "from bricksmith.tasks.base import Task\nclass F(Task):\n    pass\n",
        "catalogs/main/s/g.py": "class G:\n    def run(self, ctx):\n        return ctx.read('a')\n",
    }
    discovery = found(tmp_path, files)
    assert [(item.declaration.name, item.cls, item.declaration.kind) for item in discovery.definitions] == [
        (name, name.upper(), "task") for name in "abcdef"
    ]
    assert discovery.diagnostics == ()


def test_project_bases_are_followed_and_the_nearest_class_wins(tmp_path: Path) -> None:
    files = {
        "lib/__init__.py": "",
        "lib/shared.py": """
            from bricksmith.tasks import Task

            class Audited(Task):
                abstract = True
                protected = True
                external_sinks = ("audit.log",)
        """,
        "catalogs/main/s/bases.py": """
            from lib.shared import Audited

            class Silver(Audited):
                abstract = True
                reads = "raw"
                static = True
        """,
        "catalogs/main/s/orders.py": """
            from .bases import Silver

            class Local(Silver):
                abstract = True
                reads = "raw_orders"

            class Orders(Local):
                outputs = ("orders",)
        """,
        "catalogs/main/s/raw.py": "from bricksmith.tasks import Task\nclass RawOrders(Task):\n    pass\n",
    }
    discovery = found(tmp_path, files)
    tasks = by_name(discovery)
    assert sorted(tasks) == ["orders", "raw_orders"]
    orders = tasks["orders"].declaration
    assert (orders.reads, orders.static, orders.protected, orders.external_sinks) == (
        ("raw_orders",),
        True,
        True,
        ("audit.log",),
    )
    assert (tasks["orders"].cls, tasks["orders"].path) == ("Orders", "catalogs/main/s/orders.py")
    assert discovery.diagnostics == ()


def test_abstract_is_not_inherited_and_must_be_literal(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            from bricksmith.tasks import Task

            class Base(Task):
                abstract = True

            class Child(Base):
                pass

            FLAG = True

            class Odd(Task):
                abstract = FLAG
        """,
    }
    discovery = found(tmp_path, files)
    assert [item.declaration.name for item in discovery.definitions] == ["child"]
    assert [(d.code, d.subject, d.line) for d in discovery.diagnostics] == [
        ("invalid_declaration", "catalogs/main/s/a.py:Odd", 13)
    ]


def test_a_base_that_cannot_be_followed_is_reported(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            import threading

            from bricksmith.tasks import Task
            from bricksmith.tasks.experimental import Hidden
            from thirdparty.tasks import VendorTask
            from pydantic import BaseModel

            class Settings(BaseModel):
                name: str = "x"

            class Worker(threading.Thread):
                def run(self):
                    pass

            class Mixed(Task, VendorTask):
                pass

            class Vendor(VendorTask):
                outputs = "vendor_rows"

            class Leaf(Vendor):
                reads = "vendor_rows"

            class Child(Mixed):
                pass

            class Odd(Hidden):
                pass
        """,
    }
    discovery = found(tmp_path, files)
    assert discovery.definitions == ()
    assert [(d.code, d.severity, d.subject, d.line) for d in discovery.diagnostics] == [
        ("unfollowed_base", "error", "catalogs/main/s/a.py:Child", 16),
        ("unfollowed_base", "error", "catalogs/main/s/a.py:Leaf", 19),
        ("unfollowed_base", "error", "catalogs/main/s/a.py:Mixed", 16),
        ("unfollowed_base", "error", "catalogs/main/s/a.py:Odd", 28),
    ]
    assert "VendorTask cannot be followed" in discovery.diagnostics[0].message


def test_helper_classes_over_third_party_bases_are_not_tasks(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            import threading

            from pydantic import BaseModel
            from thirdparty.tasks import VendorTask

            class Settings(BaseModel):
                name: str = "x"

            class Worker(threading.Thread):
                def run(self):
                    pass

            class Vendor(VendorTask):
                outputs = "vendor_rows"

            class Plain(Settings):
                region: str = "north"
        """,
    }
    discovery = found(tmp_path, files)
    assert (discovery.definitions, discovery.diagnostics) == ((), ())


def test_reads_are_inferred_from_run_build_and_self_methods(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/helpers.py": "def enrich(context):\n    return context.read_external('crm.accounts')\n",
        "catalogs/main/s/a.py": """
            from bricksmith.tasks import Task
            from .helpers import enrich

            class Base(Task):
                abstract = True

                def run(self, ctx):
                    return self.build(ctx)

            class Report(Base):
                def build(self, context):
                    rows = context.read("orders")
                    return self.combine(rows, context), self.other()

                def combine(self, rows, handle):
                    enrich(handle)
                    return handle.read_state("report")

                def other(self):
                    return self.missing(None)

                def unrelated(self, ctx):
                    return ctx.read("never")
        """,
    }
    (report,) = found(tmp_path, files).definitions
    assert reads(report) == {
        ("orders", "data", "inferred"),
        ("report", "temporal", "inferred"),
        ("crm.accounts", "external", "inferred"),
    }


def test_an_unknown_self_method_given_the_context_is_unfollowed(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            from bricksmith.tasks import Task

            class A(Task):
                def run(self, ctx):
                    return self.inherited(ctx)
        """,
    }
    discovery = found(tmp_path, files)
    assert [(d.code, d.severity, d.subject) for d in discovery.diagnostics] == [
        ("unfollowed_helper", "warning", "main.s.a")
    ]


def test_super_calls_are_followed_to_the_next_class_that_defines_the_method(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            from bricksmith.tasks import Task

            class Grand(Task):
                abstract = True

                def build(self, ctx):
                    return ctx.read_external("crm.accounts")

            class Parent(Grand):
                abstract = True

                def build(self, ctx):
                    ctx.read("orders")
                    return super().build(ctx)

            class Child(Parent):
                def build(self, context):
                    context.read_state("child")
                    return super().build(context)
        """,
    }
    discovery = found(tmp_path, files)
    (child,) = discovery.definitions
    assert reads(child) == {
        ("orders", "data", "inferred"),
        ("child", "temporal", "inferred"),
        ("crm.accounts", "external", "inferred"),
    }
    assert discovery.diagnostics == ()


def test_a_super_call_with_no_project_class_to_follow_stays_unfollowed(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            from bricksmith.tasks import Task

            class A(Task):
                def run(self, ctx):
                    return super().run(ctx)
        """,
    }
    discovery = found(tmp_path, files)
    assert [(d.code, d.subject) for d in discovery.diagnostics] == [("unfollowed_helper", "main.s.a")]


def test_a_non_literal_attribute_in_a_base_is_reported_where_it_is_assigned(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/bases.py": """
            from bricksmith.tasks import Task
            SOURCES = ["x"]

            class Shared(Task):
                abstract = True
                reads = SOURCES
        """,
        "catalogs/main/s/a.py": "from .bases import Shared\nclass A(Shared):\n    pass\n",
    }
    discovery = found(tmp_path, files)
    assert [item.declaration.name for item in discovery.definitions] == ["a"]
    assert [(d.code, d.subject, d.path, d.line) for d in discovery.diagnostics] == [
        ("non_literal_declaration", "catalogs/main/s/a.py:A", "catalogs/main/s/bases.py", 7)
    ]


def test_a_built_in_base_is_resolved_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_base, "BUILTIN_BASES", dict(BUILTIN_BASES))
    monkeypatch.setattr("bricksmith.tasks.discovery.BUILTIN_BASES", task_base.BUILTIN_BASES)

    class ProbeStep(Task, builtin=True):
        outputs = ()

    assert task_base.BUILTIN_BASES["ProbeStep"] is ProbeStep
    files = {"catalogs/main/s/a.py": "from bricksmith.tasks import ProbeStep\nclass Notify(ProbeStep):\n    pass\n"}
    (notify,) = found(tmp_path, files).definitions
    assert (notify.declaration.kind, notify.declaration.outputs) == ("probe_step", ())


def test_attributes_follow_the_c3_linearization_like_the_imported_class(tmp_path: Path) -> None:
    source = """
        from bricksmith.tasks import MergeTable, Task

        class Base(Task):
            abstract = True
            static = False
            reads = "raw"

        class A(Base):
            abstract = True

        class B(Base):
            abstract = True
            static = True

        class C(A, B):
            pass

        class Keyed(Task):
            abstract = True
            enabled = False

        class D(MergeTable, Keyed):
            schema = {"id": "bigint"}
            keys = "id"
    """
    discovery = found(tmp_path, {"catalogs/main/s/a.py": source})
    tasks = by_name(discovery)
    namespace: dict[str, object] = {}
    exec(textwrap.dedent(source), namespace)  # noqa: S102 - the same synthetic source, imported
    imported = {name: namespace[name].declaration for name in ("C", "D")}  # type: ignore[attr-defined]
    assert tasks["c"].declaration == imported["C"]
    assert tasks["c"].declaration.static
    assert tasks["d"].declaration == imported["D"]
    assert not tasks["d"].declaration.enabled
    assert discovery.diagnostics == ()


def test_bases_without_a_consistent_order_are_reported(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/a.py": """
            from bricksmith.tasks import Task

            class X(Task):
                abstract = True

            class Y(X):
                abstract = True

            class Z(X, Y):
                pass
        """,
    }
    discovery = found(tmp_path, files)
    assert discovery.definitions == ()
    assert [(d.code, d.subject) for d in discovery.diagnostics] == [("invalid_declaration", "catalogs/main/s/a.py:Z")]
