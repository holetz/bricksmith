"""Workflow task classes: typed attributes, job assembly, the bundles payload and the local skip."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from bricksmith.dab import build_resources, job_dict
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan.build import build_plan
from bricksmith.plan.model import SKIP
from bricksmith.tasks import Condition, ForEach, Notebook, PythonWheel, Sql, Task
from bricksmith.tasks.workflow import JOB_FIELDS

if TYPE_CHECKING:
    from pathlib import Path

HEADER = (
    "from bricksmith.tasks import CleanRoomNotebook, Condition, Dashboard, Dbt, ForEach, Notebook, Pipeline, PowerBi\n"
    "from bricksmith.tasks import PythonScript, PythonWheel, RunJob, SparkJar, SparkSubmit, Sql, Task\n"
)
TOML = '[bundle]\nwheel = "dist/bricksmith-0.0.0-py3-none-any.whl"\nenvironment_version = "4"\n'
LOAD = """
class Load(Task):
    outputs = "orders"
    def run(self, ctx): ...
"""
EVERY_KIND = """
class Gate(Condition):
    op = "GREATER_THAN"
    left = "{{job.parameters.rows}}"
    right = "0"
    after = "load"

class Nb(Notebook):
    path = "src/nb.py"
    base_parameters = {"day": "1"}
    after = "gate:true"
    max_retries = 2

class Script(PythonScript):
    path = "src/run.py"
    parameters = ["--x"]
    after = "gate:false"
    timeout_seconds = 600

class Wheel(PythonWheel):
    package_name = "pkg"
    entry_point = "main"
    libraries = ["/Volumes/main/libs/pkg.whl", "requests"]

class Jar(SparkJar):
    main_class_name = "com.example.Main"
    libraries = ["/Volumes/main/libs/app.jar"]

class Query(Sql):
    warehouse_id = "w1"
    query_id = "q1"

class Refresh(Sql):
    warehouse_id = "w1"
    file = "sql/refresh.sql"

class Alert(Sql):
    warehouse_id = "w1"
    alert_id = "a1"

class Models(Dbt):
    commands = ["dbt run"]
    project_directory = "dbt"

class Lake(Pipeline):
    pipeline_id = "p1"
    full_refresh = True

class Each(ForEach):
    iterate = "One"
    inputs = ["a", "b"]
    concurrency = 2

class One(Notebook):
    path = "src/one.py"
    base_parameters = {"item": "{{input}}"}

class Other(RunJob):
    job = "other"

class Board(Dashboard):
    dashboard_id = "d1"

class Publish(PowerBi):
    connection_resource_name = "pbi"
    power_bi_model = {"workspace_name": "ws", "model_name": "sales"}
    tables = [{"catalog": "c", "schema": "s", "name": "t"}]

class Room(CleanRoomNotebook):
    clean_room_name = "room"
    notebook_name = "nb"

class Ping(Dashboard):
    dashboard_id = "d2"
"""


def project(root: Path, flow: str, jobs: str) -> Path:
    for relative, text in {"load.py": LOAD, "flow.py": flow}.items():
        path = root / "catalogs/main/sales" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(TOML + textwrap.dedent(jobs), encoding="utf-8")
    return root


def codes(root: Path) -> set[str]:
    return {item.code for item in build_resources(root).errors}


ALL = '[jobs.a]\nselect = ["main.sales.*"]\nexclude = ["main.sales.ping"]\n[jobs.other]\nselect = ["main.sales.ping"]\n'


def test_a_workflow_base_translates_its_attributes_into_the_job_task_payload() -> None:
    class Load(Notebook):
        path = "src/load.py"
        base_parameters: ClassVar = {"day": "1"}
        after = ("gate:true",)
        timeout_seconds = 60

    declaration = Load.declaration
    assert (declaration.kind, declaration.outputs, declaration.after) == ("notebook", (), ("gate:true",))
    assert declaration.options == {
        "task": {"base_parameters": {"day": "1"}, "notebook_path": "src/load.py"},
        "timeout_seconds": 60,
    }
    assert set(JOB_FIELDS) == {
        "notebook", "python_script", "python_wheel", "spark_jar", "spark_submit", "sql", "dbt", "pipeline",
        "condition", "for_each", "run_job", "dashboard", "power_bi", "clean_room_notebook",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("base", "attributes", "message"),
    [
        (Notebook, {}, "declares path"),
        (Notebook, {"path": "p", "outputs": "x"}, "writes no outputs"),
        (Notebook, {"path": "p", "base_parameters": {"day": 1}}, "mapping of text to text"),
        (Condition, {"left": "1", "right": "1", "op": "LIKE"}, "must be one of"),
        (Sql, {"warehouse_id": "w"}, "exactly one of"),
        (Sql, {"warehouse_id": "w", "query_id": "q", "file": "f.sql"}, "exactly one of"),
        (ForEach, {"iterate": "not a class", "inputs": "[]"}, "iterate must name a class"),
    ],
)
def test_invalid_attributes_fail_when_the_class_is_defined(
    base: type[Task], attributes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Broken", (base,), attributes)


def test_every_kind_is_assembled_with_its_payload_and_ordering(tmp_path: Path) -> None:
    assembly = build_resources(project(tmp_path, EVERY_KIND, ALL))
    assert assembly.ok, assembly.diagnostics
    tasks = {t.key: t for t in assembly.resources.job("a").tasks}
    assert "main_sales_one" not in tasks
    assert {t.kind for t in tasks.values()} == {"bricksmith", *JOB_FIELDS} - {"spark_submit"}
    assert [(d.key, d.outcome) for d in tasks["main_sales_nb"].depends_on] == [("main_sales_gate", "true")]
    assert [(d.key, d.outcome) for d in tasks["main_sales_script"].depends_on] == [("main_sales_gate", "false")]
    assert [d.key for d in tasks["main_sales_gate"].depends_on] == ["main_sales_load"]
    each = tasks["main_sales_each"]
    assert each.payload == {"inputs": '["a", "b"]', "concurrency": 2}
    assert each.inner is not None
    assert (each.inner.key, each.inner.payload["notebook_path"]) == ("main_sales_one", "src/one.py")
    assert tasks["main_sales_other"].job == "other"
    assert tasks["main_sales_query"].payload == {"warehouse_id": "w1", "query": {"query_id": "q1"}}
    assert (tasks["main_sales_nb"].max_retries, tasks["main_sales_script"].timeout_seconds) == (2, 600)


def test_the_emitted_job_tasks_are_native_bundle_tasks(tmp_path: Path) -> None:
    jobs: Any = pytest.importorskip("databricks.bundles.jobs")
    data = job_dict(build_resources(project(tmp_path, EVERY_KIND, ALL)).resources.job("a"))
    native = {t.task_key: t for t in jobs.Job.from_dict(data).tasks}
    for task in data["tasks"]:
        assert native[task["task_key"]].as_dict() == task
    fields = {key for task in data["tasks"] for key in task if key.endswith("_task")}
    assert fields == {"python_wheel_task", *JOB_FIELDS.values()} - {"spark_submit_task"}
    each = native["main_sales_each"].for_each_task
    assert each.task.notebook_task.notebook_path == "src/one.py"
    run_job = next(t for t in data["tasks"] if t["task_key"] == "main_sales_other")
    assert run_job["run_job_task"] == {"job_id": "${resources.jobs.other.id}"}
    assert native["main_sales_nb"].environment_key == "bricksmith"
    assert native["main_sales_gate"].environment_key is None


def test_only_none_leaves_a_workflow_attribute_unset() -> None:
    from bricksmith.tasks import Pipeline, PythonScript  # noqa: PLC0415

    class Lake(Pipeline):
        pipeline_id = "p1"
        full_refresh = False

    class Plain(Pipeline):
        pipeline_id = "p1"

    class Gate(Condition):
        left = ""
        right = "0"

    class Script(PythonScript):
        path = "src/run.py"
        parameters = ()

    assert Lake.declaration.options["task"] == {"pipeline_id": "p1", "full_refresh": False}
    assert Plain.declaration.options["task"] == {"pipeline_id": "p1"}
    assert Gate.declaration.options["task"] == {"op": "EQUAL_TO", "left": "", "right": "0"}
    assert Script.declaration.options["task"] == {"python_file": "src/run.py", "parameters": []}


def test_job_selection_picks_workflow_tasks_by_id_pattern(tmp_path: Path) -> None:
    root = project(tmp_path, EVERY_KIND, '[jobs.a]\nselect = ["main.sales.load", "main.sales.gate", "main.sales.n*"]\n')
    assembly = build_resources(root)
    assert assembly.ok, assembly.diagnostics
    assert [t.key for t in assembly.resources.job("a").tasks] == ["main_sales_load", "main_sales_gate", "main_sales_nb"]


@pytest.mark.parametrize(
    ("flow", "code"),
    [
        ('class Nb(Notebook):\n    path = "p"\n    after = "missing"\n', "unknown_reference"),
        ('class Nb(Notebook):\n    path = "p"\n    after = "load:true"\n', "invalid_step"),
        ('class Go(RunJob):\n    job = "nowhere"\n', "invalid_step"),
        ('class Go(RunJob):\n    job = "a"\n', "job_cycle"),
        ('class Each(ForEach):\n    iterate = "Missing"\n    inputs = "[]"\n', "invalid_step"),
    ],
)
def test_invalid_ordering_and_references_fail_before_deployment(tmp_path: Path, flow: str, code: str) -> None:
    assert code in codes(project(tmp_path, flow, '[jobs.a]\nselect = ["main.sales.*"]\n'))


def test_a_for_each_inner_task_cannot_declare_after(tmp_path: Path) -> None:
    flow = """
class Each(ForEach):
    iterate = "One"
    inputs = "[]"

class One(Notebook):
    path = "p"
    after = "load"
"""
    errors = build_resources(project(tmp_path, flow, '[jobs.a]\nselect = ["main.sales.*"]\n')).errors
    assert [(item.code, item.subject) for item in errors] == [("invalid_step", "a:main.sales.each")]
    assert "main.sales.one runs inside the loop, so it cannot declare after (load)" in errors[0].message


def test_a_local_run_skips_workflow_tasks(tmp_path: Path) -> None:
    plan = build_plan(load_graph(project(tmp_path, EVERY_KIND, ALL)))
    entries = {e.task_id: e for e in plan.entries}
    assert (entries["main.sales.nb"].action, entries["main.sales.nb"].reason) == (
        SKIP,
        "notebook workflow task; runs only in a deployed job",
    )
    assert entries["main.sales.load"].action != SKIP
    with pytest.raises(ValidationError, match="runs only in a deployed job"):
        Notebook.run(type("Nb", (Notebook,), {"path": "p"})(), None)  # pyright: ignore[reportArgumentType]


def test_libraries_join_the_serverless_environment(tmp_path: Path) -> None:
    job = build_resources(project(tmp_path, EVERY_KIND, ALL)).resources.job("a")
    spec = job_dict(job)["environments"][0]["spec"]
    assert spec["dependencies"] == ["dist/bricksmith-0.0.0-py3-none-any.whl", "/Volumes/main/libs/pkg.whl", "requests"]
    assert spec["java_dependencies"] == ["/Volumes/main/libs/app.jar"]
    wheel = next(t for t in job.tasks if t.kind == "python_wheel")
    assert wheel.libraries == ("/Volumes/main/libs/pkg.whl", "requests")
    assert "libraries" not in wheel.payload


def test_an_environment_without_jars_emits_no_java_dependencies(tmp_path: Path) -> None:
    flow = "class Gate(Condition):\n    left = '1'\n    right = '1'\n"
    job = build_resources(project(tmp_path, flow, '[jobs.a]\nselect = ["main.sales.*"]\n')).resources.job("a")
    assert "java_dependencies" not in job_dict(job)["environments"][0]["spec"]


def test_libraries_must_be_a_list_of_text() -> None:
    with pytest.raises(ValidationError, match="list of text"):
        type("Bad", (PythonWheel,), {"package_name": "p", "entry_point": "e", "libraries": "x.whl"})


def test_spark_submit_is_refused_on_serverless(tmp_path: Path) -> None:
    flow = "class Submit(SparkSubmit):\n    parameters = ['--class', 'com.example.Main', 'app.jar']\n"
    root = project(tmp_path, flow, '[jobs.a]\nselect = ["main.sales.*"]\n')
    assembly = build_resources(root)
    assert "unsupported_serverless_task" in {item.code for item in assembly.errors}


def test_a_jar_task_needs_a_recent_environment_version(tmp_path: Path) -> None:
    flow = "class Jar(SparkJar):\n    main_class_name = 'com.example.Main'\n"
    root = project(tmp_path, flow, '[jobs.a]\nselect = ["main.sales.*"]\n')
    (root / "bricksmith.toml").write_text(
        TOML.replace('"4"', '"3"') + '[jobs.a]\nselect = ["main.sales.*"]\n', encoding="utf-8"
    )
    assert "unsupported_option" in codes(root)
    (root / "bricksmith.toml").write_text(TOML + '[jobs.a]\nselect = ["main.sales.*"]\n', encoding="utf-8")
    assert codes(root) == set()


def test_an_explicit_run_job_to_a_restricted_job_needs_the_consumer_restricted_too(tmp_path: Path) -> None:
    flow = 'class Again(RunJob):\n    job = "other"\n'
    restricted = ALL.replace('select = ["main.sales.ping"]\n', 'select = ["main.sales.ping"]\ntargets = ["prod"]\n')
    restricted = restricted.replace('exclude = ["main.sales.ping"]\n', 'exclude = ["main.sales.ping"]\n')
    root = project(tmp_path, flow, restricted)
    assert "target_mismatch" in codes(root)
    scoped = restricted.replace("[jobs.a]\n", '[jobs.a]\ntargets = ["prod"]\n')
    assert "target_mismatch" not in codes(project(tmp_path, flow, scoped))
