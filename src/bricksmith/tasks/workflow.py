"""Databricks workflow bases: job tasks that are not bricksmith graph runs, ordered by ``after``.

Standard library only. Each base translates its typed attributes into the payload of its
``databricks-bundles`` job task field, so :mod:`bricksmith.dab` only copies it. A workflow task
writes nothing (``outputs = ()``) and runs only in a deployed job: the local runner plans it as
skipped. ``after`` names the task ids it waits for; ``"<id>:true"`` or ``"<id>:false"`` waits for
one branch of a :class:`Condition`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, ClassVar

from bricksmith.errors import ValidationError
from bricksmith.tasks.base import Task, kind_of
from bricksmith.tasks.declaration import FIELDS, TaskDeclaration, make_declaration

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.runner.context import TaskContext

#: Attributes every workflow task translates into job task settings.
WORKFLOW_FIELDS = ("timeout_seconds", "max_retries")
CONDITION_OPS = ("EQUAL_TO", "GREATER_THAN", "GREATER_THAN_OR_EQUAL", "LESS_THAN", "LESS_THAN_OR_EQUAL", "NOT_EQUAL")

TEXT = "text"
TEXTS = "texts"
TEXT_MAP = "text_map"
FLAG = "flag"
COUNT = "count"
DATA = "data"


def _fail(subject: str, message: str) -> ValidationError:
    return ValidationError(f"{subject}: {message}")


def _checked(value: object, tag: str, what: str, subject: str) -> object:
    if tag == TEXT and not isinstance(value, str):
        raise _fail(subject, f"{what} must be text, got {value!r}")
    if tag == TEXTS:
        if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
            raise _fail(subject, f"{what} must be a list of text, got {value!r}")
        return list(value)
    if tag == TEXT_MAP and (
        not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())
    ):
        raise _fail(subject, f"{what} must be a mapping of text to text, got {value!r}")
    if tag == FLAG and not isinstance(value, bool):
        raise _fail(subject, f"{what} must be True or False, got {value!r}")
    if tag == COUNT and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
        raise _fail(subject, f"{what} must be a non-negative integer, got {value!r}")
    return value


def _libraries(values: Mapping[str, object], subject: str) -> dict[str, object]:
    """Return ``{"libraries": [...]}`` when the task declares any, checked as a list of text."""
    value = values.get("libraries")
    if value is None:
        return {}
    return {"libraries": _checked(value, TEXTS, "libraries", subject)}


class _Workflow(Task):
    """A job task of the bundles field ``job_field``, built from the typed ``attributes``.

    ``attributes`` lists each attribute with its key in the field's payload and its type; ``required``
    lists the attributes that must be set. ``timeout_seconds`` and ``max_retries`` apply to the job task.
    """

    abstract = True
    declaration_fields: ClassVar[tuple[str, ...]] = (*FIELDS, *WORKFLOW_FIELDS)
    job_field: ClassVar[str] = ""
    attributes: ClassVar[tuple[tuple[str, str, str], ...]] = ()
    required: ClassVar[tuple[str, ...]] = ()

    outputs = ()
    timeout_seconds: ClassVar[int] = 0
    max_retries: ClassVar[int] = 0

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the task fields and translate the attributes into the job task payload."""
        subject = str(values.get("name") or default_name)
        missing = [item for item in cls.required if values.get(item) is None]
        if missing:
            raise _fail(subject, f"a {kind_of(cls)} task declares {', '.join(missing)}")
        options: dict[str, object] = {"task": cls.payload(values, subject), **cls.settings(values, subject)}
        for item in WORKFLOW_FIELDS:
            value = _checked(values.get(item, 0), COUNT, item, subject)
            if value:
                options[item] = value
        declaration = make_declaration(
            kind_of(cls), default_name, {k: v for k, v in values.items() if k in FIELDS}, options=options
        )
        if declaration.outputs:
            raise _fail(declaration.name, f"a workflow task writes no outputs, got {list(declaration.outputs)}")
        return declaration

    @classmethod
    def settings(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:  # noqa: ARG003 - a hook
        """Return the options a base keeps beside the payload for job assembly (none by default)."""
        return {}

    @classmethod
    def payload(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Return the job task field's payload: every set attribute under its bundles key."""
        payload: dict[str, object] = {}
        for item, key, tag in cls.attributes:
            value = values.get(item)
            if value is not None:
                payload[key] = _checked(value, tag, item, subject)
        return payload

    def run(self, ctx: TaskContext) -> object:  # noqa: ARG002 - nothing to run locally
        """Refuse a local run: a workflow task runs only in a deployed job."""
        msg = f"{self.declaration.name} is a {self.declaration.kind} workflow task; it runs only in a deployed job"
        raise ValidationError(msg)


class Notebook(_Workflow, builtin=True):
    """Run the notebook at ``path`` (relative to the bundle root) with ``base_parameters``."""

    declaration_fields = (*_Workflow.declaration_fields, "path", "base_parameters")
    job_field = "notebook_task"
    attributes = (("path", "notebook_path", TEXT), ("base_parameters", "base_parameters", TEXT_MAP))
    required = ("path",)
    path: ClassVar[str | None] = None
    base_parameters: ClassVar[Mapping[str, str] | None] = None


class PythonScript(_Workflow, builtin=True):
    """Run the Python file at ``path`` (relative to the bundle root) with command-line ``parameters``."""

    declaration_fields = (*_Workflow.declaration_fields, "path", "parameters")
    job_field = "spark_python_task"
    attributes = (("path", "python_file", TEXT), ("parameters", "parameters", TEXTS))
    required = ("path",)
    path: ClassVar[str | None] = None
    parameters: ClassVar[Sequence[str] | None] = None


class PythonWheel(_Workflow, builtin=True):
    """Run ``entry_point`` of the wheel ``package_name`` (installed in the job environment)."""

    declaration_fields = (*_Workflow.declaration_fields, "package_name", "entry_point", "parameters", "libraries")
    job_field = "python_wheel_task"
    attributes = (
        ("package_name", "package_name", TEXT),
        ("entry_point", "entry_point", TEXT),
        ("parameters", "parameters", TEXTS),
    )
    required = ("package_name", "entry_point")
    package_name: ClassVar[str | None] = None
    entry_point: ClassVar[str | None] = None
    parameters: ClassVar[Sequence[str] | None] = None
    libraries: ClassVar[Sequence[str] | None] = None

    @classmethod
    def settings(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Keep ``libraries`` (wheel paths or pip requirements for the job environment) beside the payload."""
        return _libraries(values, subject)


class SparkJar(_Workflow, builtin=True):
    """Run the JVM class ``main_class_name`` with ``parameters``."""

    declaration_fields = (*_Workflow.declaration_fields, "main_class_name", "parameters", "libraries")
    job_field = "spark_jar_task"
    attributes = (("main_class_name", "main_class_name", TEXT), ("parameters", "parameters", TEXTS))
    required = ("main_class_name",)
    main_class_name: ClassVar[str | None] = None
    parameters: ClassVar[Sequence[str] | None] = None
    libraries: ClassVar[Sequence[str] | None] = None

    @classmethod
    def settings(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Keep ``libraries`` (jar paths for the job environment) beside the payload."""
        return _libraries(values, subject)


class SparkSubmit(_Workflow, builtin=True):
    """Run ``spark-submit`` with ``parameters`` (refused when a job is assembled: jobs run on serverless)."""

    declaration_fields = (*_Workflow.declaration_fields, "parameters")
    job_field = "spark_submit_task"
    attributes = (("parameters", "parameters", TEXTS),)
    required = ("parameters",)
    parameters: ClassVar[Sequence[str] | None] = None


class Sql(_Workflow, builtin=True):
    """Run one saved query (``query_id``), SQL file (``file``) or alert (``alert_id``) on ``warehouse_id``."""

    declaration_fields = (*_Workflow.declaration_fields, "warehouse_id", "query_id", "file", "alert_id", "parameters")
    job_field = "sql_task"
    attributes = (("warehouse_id", "warehouse_id", TEXT), ("parameters", "parameters", TEXT_MAP))
    required = ("warehouse_id",)
    warehouse_id: ClassVar[str | None] = None
    query_id: ClassVar[str | None] = None
    file: ClassVar[str | None] = None
    alert_id: ClassVar[str | None] = None
    parameters: ClassVar[Mapping[str, str] | None] = None

    @classmethod
    def payload(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Add exactly one of the query, file or alert."""
        sources = {"query_id": ("query", "query_id"), "file": ("file", "path"), "alert_id": ("alert", "alert_id")}
        chosen = [item for item in sources if values.get(item) is not None]
        if len(chosen) != 1:
            raise _fail(subject, f"a sql task declares exactly one of query_id, file or alert_id, got {chosen}")
        key, inner = sources[chosen[0]]
        return {**super().payload(values, subject), key: {inner: _checked(values[chosen[0]], TEXT, key, subject)}}


class Dbt(_Workflow, builtin=True):
    """Run dbt ``commands`` in ``project_directory``, against ``catalog``/``schema`` on ``warehouse_id``."""

    declaration_fields = (
        *_Workflow.declaration_fields,
        "commands",
        "project_directory",
        "profiles_directory",
        "catalog",
        "schema",
        "warehouse_id",
    )
    job_field = "dbt_task"
    attributes = (
        ("commands", "commands", TEXTS),
        ("project_directory", "project_directory", TEXT),
        ("profiles_directory", "profiles_directory", TEXT),
        ("catalog", "catalog", TEXT),
        ("schema", "schema", TEXT),
        ("warehouse_id", "warehouse_id", TEXT),
    )
    required = ("commands",)
    commands: ClassVar[Sequence[str] | None] = None
    project_directory: ClassVar[str | None] = None
    profiles_directory: ClassVar[str | None] = None
    catalog: ClassVar[str | None] = None
    schema: ClassVar[str | None] = None
    warehouse_id: ClassVar[str | None] = None


class Pipeline(_Workflow, builtin=True):
    """Update the pipeline ``pipeline_id``; ``full_refresh = True`` recomputes it from scratch."""

    declaration_fields = (*_Workflow.declaration_fields, "pipeline_id", "full_refresh")
    job_field = "pipeline_task"
    attributes = (("pipeline_id", "pipeline_id", TEXT), ("full_refresh", "full_refresh", FLAG))
    required = ("pipeline_id",)
    pipeline_id: ClassVar[str | None] = None
    full_refresh: ClassVar[bool | None] = None


class Condition(_Workflow, builtin=True):
    """Compare ``left`` and ``right`` with ``op``; dependents wait for ``"<id>:true"`` or ``"<id>:false"``."""

    declaration_fields = (*_Workflow.declaration_fields, "op", "left", "right")
    job_field = "condition_task"
    attributes = (("op", "op", TEXT), ("left", "left", TEXT), ("right", "right", TEXT))
    required = ("left", "right")
    op: ClassVar[str] = "EQUAL_TO"
    left: ClassVar[str | None] = None
    right: ClassVar[str | None] = None

    @classmethod
    def payload(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Check ``op`` against the operators a condition task accepts."""
        if values.get("op") not in CONDITION_OPS:
            raise _fail(subject, f"condition op {values.get('op')!r} must be one of {', '.join(CONDITION_OPS)}")
        return super().payload(values, subject)


class ForEach(_Workflow, builtin=True):
    """Run the workflow task class ``iterate`` (same module) once per item of ``inputs``.

    ``inputs`` is a literal list or a task value reference such as ``"{{tasks.x.values.items}}"``;
    ``concurrency`` caps the parallel iterations.
    """

    declaration_fields = (*_Workflow.declaration_fields, "iterate", "inputs", "concurrency")
    job_field = "for_each_task"
    attributes = (("concurrency", "concurrency", COUNT),)
    required = ("iterate", "inputs")
    iterate: ClassVar[str | None] = None
    inputs: ClassVar[str | Sequence[object] | None] = None
    concurrency: ClassVar[int | None] = None

    @classmethod
    def settings(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Keep the iterated class name; job assembly embeds that task."""
        iterate = values["iterate"]
        if not isinstance(iterate, str) or not iterate.isidentifier():
            raise _fail(subject, f"iterate must name a class of the same module, got {iterate!r}")
        return {"iterate": iterate}

    @classmethod
    def payload(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Render ``inputs`` as the JSON text the job task reads."""
        inputs = values.get("inputs")
        if isinstance(inputs, (list, tuple)):
            inputs = json.dumps(list(inputs))
        return {**super().payload(values, subject), "inputs": _checked(inputs, TEXT, "inputs", subject)}


class RunJob(_Workflow, builtin=True):
    """Start the bricksmith job ``job`` (its key in ``[jobs]``) and wait for it."""

    declaration_fields = (*_Workflow.declaration_fields, "job")
    job_field = "run_job_task"
    required = ("job",)
    job: ClassVar[str | None] = None

    @classmethod
    def settings(cls, values: Mapping[str, object], subject: str) -> dict[str, object]:
        """Keep the job key; the bundle adapter renders it as the job's id reference."""
        return {"job": _checked(values["job"], TEXT, "job", subject)}


class Dashboard(_Workflow, builtin=True):
    """Refresh the dashboard ``dashboard_id`` on ``warehouse_id``."""

    declaration_fields = (*_Workflow.declaration_fields, "dashboard_id", "warehouse_id")
    job_field = "dashboard_task"
    attributes = (("dashboard_id", "dashboard_id", TEXT), ("warehouse_id", "warehouse_id", TEXT))
    required = ("dashboard_id",)
    dashboard_id: ClassVar[str | None] = None
    warehouse_id: ClassVar[str | None] = None


class PowerBi(_Workflow, builtin=True):
    """Publish ``tables`` to the Power BI ``power_bi_model`` through ``connection_resource_name``."""

    declaration_fields = (
        *_Workflow.declaration_fields,
        "connection_resource_name",
        "power_bi_model",
        "tables",
        "warehouse_id",
        "refresh_after_update",
    )
    job_field = "power_bi_task"
    attributes = (
        ("connection_resource_name", "connection_resource_name", TEXT),
        ("power_bi_model", "power_bi_model", DATA),
        ("tables", "tables", DATA),
        ("warehouse_id", "warehouse_id", TEXT),
        ("refresh_after_update", "refresh_after_update", FLAG),
    )
    required = ("connection_resource_name", "power_bi_model", "tables")
    connection_resource_name: ClassVar[str | None] = None
    power_bi_model: ClassVar[Mapping[str, object] | None] = None
    tables: ClassVar[Sequence[Mapping[str, object]] | None] = None
    warehouse_id: ClassVar[str | None] = None
    refresh_after_update: ClassVar[bool | None] = None


class CleanRoomNotebook(_Workflow, builtin=True):
    """Run ``notebook_name`` in the clean room ``clean_room_name`` with ``notebook_base_parameters``."""

    declaration_fields = (
        *_Workflow.declaration_fields,
        "clean_room_name",
        "notebook_name",
        "notebook_base_parameters",
    )
    job_field = "clean_rooms_notebook_task"
    attributes = (
        ("clean_room_name", "clean_room_name", TEXT),
        ("notebook_name", "notebook_name", TEXT),
        ("notebook_base_parameters", "notebook_base_parameters", TEXT_MAP),
    )
    required = ("clean_room_name", "notebook_name")
    clean_room_name: ClassVar[str | None] = None
    notebook_name: ClassVar[str | None] = None
    notebook_base_parameters: ClassVar[Mapping[str, str] | None] = None


WORKFLOW_BASES: tuple[type[_Workflow], ...] = (
    Notebook,
    PythonScript,
    PythonWheel,
    SparkJar,
    SparkSubmit,
    Sql,
    Dbt,
    Pipeline,
    Condition,
    ForEach,
    RunJob,
    Dashboard,
    PowerBi,
    CleanRoomNotebook,
)
#: The bundles job task field each workflow kind emits.
JOB_FIELDS: dict[str, str] = {kind_of(base): base.job_field for base in WORKFLOW_BASES}
