"""Task classes: literal attributes merged along the inheritance chain, one validator, derived kind."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, ClassVar

import pytest

import bricksmith.tasks
from bricksmith.errors import ValidationError
from bricksmith.tasks import Task
from bricksmith.tasks import base as task_base
from bricksmith.tasks.base import BUILTIN_BASES, builtin_base, kind_of
from bricksmith.tasks.declaration import make_declaration, snake_case

if TYPE_CHECKING:
    from collections.abc import Mapping


def test_a_plain_task_defaults_its_name_outputs_and_kind() -> None:
    class BuildFeatures(Task):
        reads = ("a", "main.sales.b")
        variants: ClassVar = ({"window": 7},)

        def run(self, ctx: object) -> object:
            return ctx

    declaration = BuildFeatures.declaration
    assert (declaration.kind, declaration.name, declaration.outputs) == ("task", "build_features", ("build_features",))
    assert declaration.reads == ("a", "main.sales.b")
    assert declaration.variants == ({"window": 7},)
    assert BuildFeatures().run(1) == 1  # type: ignore[arg-type]


def test_typed_attributes_are_validated_into_the_declaration() -> None:
    class Copy(Task):
        name = "copy_orders"
        outputs = "orders_copy"
        external = "orders_src"
        after = ("main.sales.load",)
        ops: ClassVar = {"scan_bytes": 10}
        external_sinks = ("orders_dst",)
        protected = True
        operations = ("merge",)
        enabled = False
        static = True

    declaration = Copy.declaration
    assert declaration.name == "copy_orders"
    assert declaration.outputs == ("orders_copy",)
    assert declaration.external == ("orders_src",)
    assert declaration.after == ("main.sales.load",)
    assert declaration.ops == {"scan_bytes": 10}
    assert declaration.external_sinks == ("orders_dst",)
    assert (declaration.protected, declaration.operations) == (True, ("merge",))
    assert (declaration.enabled, declaration.static, declaration.options) == (False, True, {})


def test_subclasses_inherit_attributes_and_the_nearest_class_wins() -> None:
    class Shared(Task):
        abstract = True
        reads = "orders"
        protected = True

    class Daily(Shared):
        reads = "daily_orders"

    assert not hasattr(Shared, "declaration")
    assert (Daily.declaration.reads, Daily.declaration.protected) == (("daily_orders",), True)
    assert Daily.declaration.name == "daily"


def test_abstract_is_not_inherited() -> None:
    class Base(Task):
        abstract = True

    class Concrete(Base):
        pass

    assert Concrete.declaration.name == "concrete"
    with pytest.raises(ValidationError, match="abstract"):

        class Broken(Task):  # pyright: ignore[reportUnusedClass]
            abstract = "yes"  # type: ignore[assignment]


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"reads": "a.b.c.d"}, "reads"),
        ({"outputs": "other.name"}, "output name"),
        ({"ops": {"x": {1, 2}}}, "ops"),
        ({"enabled": 1}, "enabled"),
        ({"name": "not valid"}, "task name"),
        ({"after": ("a", "a")}, "after repeats"),
    ],
)
def test_import_and_discovery_fail_with_the_same_message(attributes: Mapping[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message) as at_import:
        type("Bad", (Task,), dict(attributes))
    with pytest.raises(ValidationError, match=message) as parsed:
        make_declaration("task", "bad", attributes)
    assert str(at_import.value) == str(parsed.value)


def test_a_built_in_base_sets_the_kind_and_may_declare_no_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_base, "BUILTIN_BASES", dict(BUILTIN_BASES))

    class ProbeStep(Task, builtin=True):
        outputs = ()

    class SharedStep(ProbeStep):
        abstract = True

    class Notify(SharedStep):
        after = ("main.sales.load",)

    assert task_base.BUILTIN_BASES["ProbeStep"] is ProbeStep
    assert not hasattr(ProbeStep, "declaration")
    assert builtin_base(Notify) is ProbeStep
    assert (kind_of(Notify), Notify.declaration.kind, Notify.declaration.outputs) == ("probe_step", "probe_step", ())
    assert kind_of(Task) == "task"


def test_run_must_be_overridden() -> None:
    class Idle(Task):
        pass

    with pytest.raises(NotImplementedError):
        Idle().run(None)  # type: ignore[arg-type]


def test_the_decorator_is_gone() -> None:
    assert not hasattr(bricksmith.tasks, "task")
    functions = {name for name in dir(bricksmith.tasks) if inspect.isfunction(getattr(bricksmith.tasks, name))}
    assert functions == {"variant_key"}
    assert not hasattr(bricksmith.tasks, "make_declaration")
    assert not hasattr(bricksmith.tasks, "BUILTIN_BASES")
    assert BUILTIN_BASES["Task"] is Task


@pytest.mark.parametrize(
    ("name", "expected"),
    [("BuildFeatures", "build_features"), ("HTTPLoad", "http_load"), ("Train2Model", "train2_model"), ("x", "x")],
)
def test_snake_case(name: str, expected: str) -> None:
    assert snake_case(name) == expected
