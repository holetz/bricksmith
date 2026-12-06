"""Model bases: dataset tasks and the train, evaluate and predict tasks of one explicit model identity.

Standard library only at import time. Each base translates its typed attributes into the option
mapping the :mod:`bricksmith.mlops` validators own (``model_dataset`` and ``model_task``), so a
declaration fails the same way at discovery and at import. Every model base replaces its outputs
(``operations = ("overwrite",)``) unless the task declares other operations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from bricksmith.errors import ValidationError
from bricksmith.tasks.base import Task, kind_of
from bricksmith.tasks.declaration import FIELDS, TaskDeclaration, make_declaration

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

#: The attributes a train, evaluate or predict task translates into its ``model_task`` options.
MODEL_TASK_FIELDS = ("model", "spec", "adapter", "alias", "version", "params", "card", "scope", "segmented")


def _declare(
    base: type[Task], default_name: str, values: Mapping[str, object], key: str, extra: Mapping[str, object]
) -> TaskDeclaration:
    """Validate the task fields; ``options[key]`` holds the set model attributes of ``base`` plus ``extra``."""
    fields = [item for item in base.declaration_fields if item not in FIELDS]
    raw = {**{item: values[item] for item in fields if values.get(item) is not None}, **extra}
    return make_declaration(
        kind_of(base), default_name, {k: v for k, v in values.items() if k in FIELDS}, options={key: raw}
    )


def _validated(declaration: TaskDeclaration, parse: Callable[[Mapping[str, object]], object]) -> TaskDeclaration:
    try:
        parse(declaration.options)
    except ValidationError as error:
        msg = f"{declaration.name}: {error.message}"
        raise ValidationError(msg) from error
    return declaration


class ModelDataset(Task, builtin=True):
    """A dataset task of one model: ``model`` (explicit identity), ``role`` and ``spec``.

    ``role`` is ``population``, ``features``, ``labels``, ``training`` or ``prediction``; ``spec`` is
    a path relative to the project root or an inline mapping. Read the resolved spec in ``run`` with
    :func:`bricksmith.mlops.dataset_spec` (``dataset_spec(self)``).
    """

    declaration_fields: ClassVar[tuple[str, ...]] = (*FIELDS, "model", "role", "spec")
    operations = ("overwrite",)
    model: ClassVar[str | None] = None
    role: ClassVar[str | None] = None
    spec: ClassVar[str | Mapping[str, object] | None] = None

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the task fields and the dataset declaration."""
        from bricksmith.mlops.spec import METADATA_KEY, parse_declaration  # noqa: PLC0415 - keep the tasks import light

        return _validated(_declare(cls, default_name, values, METADATA_KEY, {}), parse_declaration)


class _ModelTask(Task):
    """A task of one model identity whose kind is its role: ``train``, ``evaluate`` or ``predict``.

    ``spec`` is the model's dataset spec (a path relative to the project root or an inline mapping),
    ``adapter`` the model adapter (default ``sklearn``), ``params`` and ``card`` the training
    parameters and model card fields, and ``scope`` the logical ``catalog.schema`` the model is
    registered in (default: the output's scope). Evaluate and predict pin ``alias`` or ``version``.
    ``segmented = True`` expands the task into one node per segment of the spec (variant ``segment``):
    train and evaluate per segment with a model, predict per segment, pass-through segments included.
    """

    abstract = True
    declaration_fields: ClassVar[tuple[str, ...]] = (*FIELDS, *MODEL_TASK_FIELDS)
    operations = ("overwrite",)
    model: ClassVar[str | None] = None
    spec: ClassVar[str | Mapping[str, object] | None] = None
    adapter: ClassVar[str | None] = None
    alias: ClassVar[str | None] = None
    version: ClassVar[int | None] = None
    params: ClassVar[Mapping[str, object] | None] = None
    card: ClassVar[Mapping[str, str] | None] = None
    scope: ClassVar[str | None] = None
    segmented: ClassVar[bool | None] = None

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the task fields and the model task declaration; the role is the kind."""
        from bricksmith.mlops.tasks import MODEL_TASK_KEY, parse_model_task  # noqa: PLC0415 - keep the tasks import light

        declaration = _declare(cls, default_name, values, MODEL_TASK_KEY, {"role": kind_of(cls)})
        return _validated(declaration, parse_model_task)

    @classmethod
    def expand(cls, declaration: TaskDeclaration, root: Path) -> TaskDeclaration:
        """Expand a ``segmented`` task into one variant per segment of its spec (resolved under ``root``)."""
        from bricksmith.mlops.tasks import expand_segments  # noqa: PLC0415 - keep the tasks import light

        try:
            return expand_segments(declaration, root)
        except ValidationError as error:
            msg = f"{declaration.name}: {error.message}"
            raise ValidationError(msg) from error


class Train(_ModelTask, builtin=True):
    """Train the model on its training dataset and record the run (never registered here)."""


class Evaluate(_ModelTask, builtin=True):
    """Evaluate the pinned model (``alias`` or ``version``, never latest) on labelled rows."""


class Predict(_ModelTask, builtin=True):
    """Score rows with the pinned model (``alias`` or ``version``, never latest)."""
