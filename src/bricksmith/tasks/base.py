"""The task base: a task is a concrete subclass of a bricksmith base with literal class attributes.

Standard library only. Attributes are merged along the inheritance chain (nearest class wins) and
validated by :func:`~bricksmith.tasks.declaration.make_declaration` when the class is created, the
same validation static discovery applies to the literals it parses.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, ClassVar

from bricksmith.errors import ValidationError
from bricksmith.tasks.declaration import (
    FIELDS,
    TaskDeclaration,
    VariantValue,
    make_declaration,
    plain_mapping,
    snake_case,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.runner.context import TaskContext

#: Built-in bases by class name. Discovery resolves ``from bricksmith.tasks import <name>`` here;
#: a base joins it by being defined as ``class Name(Parent, builtin=True)``, a mixin base by
#: ``class Name(Task, builtin=True, mixin=True)``.
BUILTIN_BASES: dict[str, type[Task]] = {}


class Task:
    """The root base: ``run(self, ctx)`` plus the declaration as literal class attributes.

    ``name`` defaults to the class name in snake case and ``outputs`` to the task name. ``reads``
    are other tasks' outputs, ``external`` resources the project does not produce and ``state``
    earlier windows or versions of an output; ``variants`` expands the task once per parameter
    mapping. ``after`` orders the task after other tasks, ``ops`` declares its sizes for budgets,
    ``external_sinks`` the external resources it writes, ``protected`` requires an explicit grant
    ``operations`` overrides the write operations it performs and ``slice_mode`` declares how it behaves under an
    execution slice (``sliceable``, ``combines-partitions`` or ``not-applicable``). ``abstract = True`` keeps a
    project base out of the graph and is not inherited. The kind is the nearest built-in base.
    """

    declaration_fields: ClassVar[tuple[str, ...]] = FIELDS
    declaration: ClassVar[TaskDeclaration]
    #: A mixin base's attributes (each ``mixin_prefix`` plus a key), set ones go to ``options[mixin_key]``.
    mixin_fields: ClassVar[tuple[str, ...]] = ()
    mixin_prefix: ClassVar[str] = ""
    mixin_key: ClassVar[str] = ""

    name: ClassVar[str | None] = None
    outputs: ClassVar[str | Sequence[str] | None] = None
    reads: ClassVar[str | Sequence[str]] = ()
    external: ClassVar[str | Sequence[str]] = ()
    state: ClassVar[str | Sequence[str]] = ()
    variants: ClassVar[Sequence[Mapping[str, VariantValue]]] = ()
    enabled: ClassVar[bool] = True
    static: ClassVar[bool] = False
    after: ClassVar[str | Sequence[str]] = ()
    ops: ClassVar[Mapping[str, int] | None] = None
    external_sinks: ClassVar[str | Sequence[str]] = ()
    protected: ClassVar[bool] = False
    operations: ClassVar[str | Sequence[str]] = ()
    slice_mode: ClassVar[str | None] = None
    abstract: ClassVar[bool] = False

    def __init_subclass__(cls, *, builtin: bool = False, mixin: bool = False) -> None:
        """Register a built-in base, or validate a concrete task's merged declaration."""
        super().__init_subclass__()
        if builtin:
            BUILTIN_BASES[cls.__name__] = cls
            if mixin:
                MIXINS.add(cls)
            return
        abstract = cls.__dict__.get("abstract", False)
        if not isinstance(abstract, bool):
            msg = f"{cls.__name__}: abstract must be True or False, got {abstract!r}"
            raise ValidationError(msg)
        if not abstract:
            base, mixins = builtin_base(cls), mixins_of(cls)
            fields = (*base.declaration_fields, *(item for m in mixins for item in m.mixin_fields))
            values = {item: getattr(cls, item) for item in fields}
            cls.declaration = declare(base, mixins, snake_case(cls.__name__), values)

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate merged attribute values for a task whose nearest built-in base is ``cls``.

        Bases with typed attributes of their own extend ``declaration_fields`` and override this to
        translate them into the declaration's ``options``.
        """
        return make_declaration(kind_of(cls), default_name, {k: v for k, v in values.items() if k in FIELDS})

    @classmethod
    def expand(cls, declaration: TaskDeclaration, root: Path) -> TaskDeclaration:  # noqa: ARG003 - the hook's contract
        """Return the declaration as discovery records it, given the project ``root``.

        Discovery calls this on the nearest built-in base after validating the literals, so a base whose
        declaration depends on a project file (for example one variant per declared segment) can complete
        it there. The default returns ``declaration`` unchanged; a refusal is a ``ValidationError``.
        """
        return declaration

    @classmethod
    def mixin_options(cls, values: Mapping[str, object]) -> dict[str, object]:
        """Return the set mixin attributes of ``values`` by key (``stability_period`` -> ``period``)."""
        return {
            item.removeprefix(cls.mixin_prefix): values[item]
            for item in cls.mixin_fields
            if values.get(item) is not None
        }

    def run(self, ctx: TaskContext) -> object:
        """Do the task's work; every concrete task overrides this."""
        raise NotImplementedError(type(self).__name__)


BUILTIN_BASES[Task.__name__] = Task
#: The built-in mixin bases: they add attributes beside a kind base and never set the kind.
MIXINS: set[type[Task]] = set()


def builtin_base(cls: type[Task]) -> type[Task]:
    """Return the nearest built-in base of ``cls`` that is not a mixin (``cls`` itself when it is one)."""
    return next(item for item in cls.__mro__ if BUILTIN_BASES.get(item.__name__) is item and item not in MIXINS)


def mixins_of(cls: type[Task]) -> tuple[type[Task], ...]:
    """Return the mixin bases of ``cls`` in method resolution order."""
    return tuple(item for item in cls.__mro__ if item in MIXINS)


def declare(
    base: type[Task], mixins: Sequence[type[Task]], default_name: str, values: Mapping[str, object]
) -> TaskDeclaration:
    """Declare a task of kind base ``base`` with ``mixins``; each mixin adds ``options[mixin_key]``.

    Live class attributes and the literals discovery parses both go through here.
    """
    declaration = base.declare(default_name, {k: v for k, v in values.items() if k in base.declaration_fields})
    if not mixins:
        return declaration
    extra = {mixin.mixin_key: mixin.mixin_options(values) for mixin in mixins}
    return replace(declaration, options={**declaration.options, **plain_mapping(extra, "mixin attributes")})


def kind_of(cls: type[Task]) -> str:
    """Return the task kind: the snake-case name of the nearest built-in base."""
    return snake_case(builtin_base(cls).__name__)
