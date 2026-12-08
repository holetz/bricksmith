"""Per-job classic clusters next to serverless, on synthetic projects written to ``tmp_path``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.dab import ResourceSet, build_resources, job_dict
from bricksmith.dab.spec import parse_settings
from bricksmith.errors import ConfigError
from tests.unit.dab.test_dab import BASE, codes, project

if TYPE_CHECKING:
    from pathlib import Path

HEADER_TASKS = "from bricksmith.tasks import PythonWheel, SparkJar, SparkSubmit"
CLUSTER = '[bundle.clusters.heavy]\nspark_version = "15.4.x-scala2.12"\nnode_type_id = "n2-standard-4"\n'
JOB = '[jobs.a]\nselect = ["main.sales.raw"]\ncluster = "heavy"\n'


def cluster_table(extra: dict[str, object] | None = None) -> dict[str, object]:
    return {"bundle": {"clusters": {"heavy": {"spark_version": "15.4.x", "node_type_id": "n2", **(extra or {})}}}}


def test_a_cluster_is_parsed_with_its_defaults() -> None:
    cluster = parse_settings(cluster_table()).clusters["heavy"]
    assert (cluster.num_workers, cluster.single_node, cluster.data_security_mode) == (1, False, "SINGLE_USER")
    assert (cluster.min_workers, cluster.max_workers) == (0, 0)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"nodes": 2}, "unknown key"),
        ({"single_node": True, "num_workers": 2}, "single_node excludes"),
        ({"num_workers": 2, "max_workers": 4, "min_workers": 1}, "exclusive"),
        ({"min_workers": 3, "max_workers": 2}, "autoscale needs"),
        ({"min_workers": 2}, "autoscale needs"),
        ({"num_workers": -1}, "non-negative"),
        ({"spark_conf": {"a": 1}}, "must be strings"),
        ({"spot_executors": "oracle", "num_workers": 2}, "spot_executors must be one of"),
        ({"spot_executors": "aws", "single_node": True}, "a single_node cluster has none"),
    ],
)
def test_a_malformed_cluster_fails_when_the_project_is_read(extra: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_settings(cluster_table(extra))


def test_required_keys_and_the_cluster_name_are_checked() -> None:
    with pytest.raises(ConfigError, match="node_type_id is required"):
        parse_settings({"bundle": {"clusters": {"heavy": {"spark_version": "15.4.x"}}}})
    with pytest.raises(ConfigError, match="must match"):
        parse_settings({"bundle": {"clusters": {"1-bad": {"spark_version": "v", "node_type_id": "n"}}}})


def test_a_job_selects_a_declared_cluster_and_serverless_stays_the_default(tmp_path: Path) -> None:
    assert codes(project(tmp_path, CLUSTER + JOB)) == set()
    plain = '[jobs.a]\nselect = ["main.sales.raw"]\n'
    assert parse_settings({"jobs": {"a": {"select": ["x"]}}}).jobs[0].cluster == ""
    assert codes(project(tmp_path, plain)) == set()


def test_an_unknown_cluster_is_refused(tmp_path: Path) -> None:
    assert "unknown_cluster" in codes(project(tmp_path, JOB))
    errors = build_resources(project(tmp_path, CLUSTER + JOB.replace("heavy", "light"))).errors
    assert any("light" in item.message and "heavy" in item.message for item in errors)


def test_the_bundle_wide_compute_key_still_refuses_non_serverless_and_points_to_clusters(tmp_path: Path) -> None:
    root = project(tmp_path, '[jobs.a]\nselect = ["main.sales.raw"]\n')
    text = (
        (root / "bricksmith.toml").read_text(encoding="utf-8").replace("[bundle]", '[bundle]\ncompute = "cluster:abc"')
    )
    (root / "bricksmith.toml").write_text(text, encoding="utf-8")
    errors = [item for item in build_resources(root).errors if item.code == "unsupported_compute"]
    assert errors
    assert "bundle.clusters" in errors[0].message


def clustered(tmp_path: Path, cluster: str = "", tasks: str = JOB) -> dict[str, Any]:
    body = CLUSTER + cluster + tasks
    return job_dict(build_resources(project(tmp_path, body)).resources.job("a"))


def test_a_clustered_job_renders_job_clusters_and_no_environment(tmp_path: Path) -> None:
    data = clustered(tmp_path)
    assert "environments" not in data
    assert data["job_clusters"] == [
        {
            "job_cluster_key": "heavy",
            "new_cluster": {
                "spark_version": "15.4.x-scala2.12",
                "node_type_id": "n2-standard-4",
                "data_security_mode": "SINGLE_USER",
                "num_workers": 1,
            },
        }
    ]
    (task,) = data["tasks"]
    assert task["job_cluster_key"] == "heavy"
    assert "environment_key" not in task
    assert task["libraries"] == [{"whl": "dist/bricksmith-0.0.0-py3-none-any.whl"}]


def test_a_serverless_job_is_unchanged_next_to_a_clustered_one(tmp_path: Path) -> None:
    both = JOB + '\n[jobs.b]\nselect = ["main.sales.clean"]\n'
    jobs = build_resources(project(tmp_path, CLUSTER + both)).resources
    plain = job_dict(jobs.job("b"))
    assert plain["environments"][0]["environment_key"] == "bricksmith"
    assert "job_clusters" not in plain
    assert "job_cluster_key" not in plain["tasks"][0]
    assert "libraries" not in plain["tasks"][0]
    assert jobs.job("b").cluster is None
    assert jobs.job("a").cluster is not None


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ('num_workers = 4\npolicy_id = "p1"\n', {"num_workers": 4, "policy_id": "p1"}),
        ("min_workers = 2\nmax_workers = 6\n", {"autoscale": {"min_workers": 2, "max_workers": 6}}),
        (
            'spark_conf = {"spark.sql.shuffle.partitions" = "8"}\ncustom_tags = {team = "x"}\n',
            {
                "spark_conf": {"spark.sql.shuffle.partitions": "8"},
                "custom_tags": {"team": "x"},
            },
        ),
    ],
)
def test_the_cluster_size_policy_conf_and_tags_are_rendered(
    tmp_path: Path, extra: str, expected: dict[str, object]
) -> None:
    cluster = clustered(tmp_path, extra)["job_clusters"][0]["new_cluster"]
    assert expected.items() <= cluster.items()
    assert ("autoscale" in cluster) != ("num_workers" in cluster)


def test_the_single_node_preset_sets_the_profile_and_keeps_user_values(tmp_path: Path) -> None:
    extra = 'single_node = true\nspark_conf = {"spark.master" = "local[2]"}\ncustom_tags = {team = "x"}\n'
    cluster = clustered(tmp_path, extra)["job_clusters"][0]["new_cluster"]
    assert cluster["num_workers"] == 0
    assert cluster["spark_conf"] == {"spark.databricks.cluster.profile": "singleNode", "spark.master": "local[2]"}
    assert cluster["custom_tags"] == {"ResourceClass": "SingleNode", "team": "x"}


def test_dependencies_become_cluster_libraries_by_suffix(tmp_path: Path) -> None:
    tasks = (
        "class Wheel(PythonWheel):\n    package_name = 'p'\n    entry_point = 'e'\n"
        "    libraries = ['extra-0.1-py3-none-any.whl', 'requests>=2']\n\n"
        "class Jar(SparkJar):\n    main_class_name = 'com.example.Main'\n    libraries = ['app.jar']\n"
    )
    flow = f"{HEADER_TASKS}\n{tasks}"
    root = project(
        tmp_path,
        CLUSTER + JOB.replace('"main.sales.raw"', '"main.sales.*"'),
        {"catalogs/main/sales/flow.py": flow},
    )
    data = job_dict(build_resources(root).resources.job("a"))
    wheel = next(t for t in data["tasks"] if "python_wheel_task" in t and t["python_wheel_task"]["package_name"] == "p")
    jar = next(t for t in data["tasks"] if "spark_jar_task" in t)
    libraries = wheel["libraries"]
    assert {"whl": "extra-0.1-py3-none-any.whl"} in libraries
    assert {"pypi": {"package": "requests>=2"}} in libraries
    assert {"jar": "app.jar"} in libraries
    assert jar["job_cluster_key"] == "heavy"


def test_spark_submit_runs_on_a_cluster_and_is_refused_on_serverless(tmp_path: Path) -> None:
    submit = "class Submit(SparkSubmit):\n    parameters = ['--class', 'com.example.Main', 'app.jar']\n"
    flow = {"catalogs/main/sales/flow.py": f"{HEADER_TASKS}\n{submit}"}
    select = '"main.sales.*"'
    on_cluster = project(tmp_path, CLUSTER + JOB.replace('"main.sales.raw"', select), flow)
    assembly = build_resources(on_cluster)
    assert not assembly.errors
    (task,) = [t for t in job_dict(assembly.resources.job("a"))["tasks"] if "spark_submit_task" in t]
    assert task["job_cluster_key"] == "heavy"
    serverless = project(tmp_path, f"[jobs.a]\nselect = [{select}]\n", flow)
    assert "unsupported_serverless_task" in codes(serverless)


def test_a_jar_on_an_old_environment_version_is_allowed_on_a_cluster(tmp_path: Path) -> None:
    jar = "class Jar(SparkJar):\n    main_class_name = 'com.example.Main'\n"
    flow = {"catalogs/main/sales/flow.py": f"{HEADER_TASKS}\n{jar}"}
    job = '[jobs.a]\nselect = ["main.sales.*"]\n'
    root = project(tmp_path, job, flow)
    old = BASE.replace("[bundle]\n", '[bundle]\nenvironment_version = "3"\n')
    (root / "bricksmith.toml").write_text(old + job, encoding="utf-8")
    assert "unsupported_option" in codes(root)
    (root / "bricksmith.toml").write_text(old + CLUSTER + job + 'cluster = "heavy"\n', encoding="utf-8")
    assert not build_resources(root).errors


def test_the_snapshot_round_trips_the_cluster(tmp_path: Path) -> None:
    resources = build_resources(project(tmp_path, CLUSTER + JOB)).resources
    assert ResourceSet.from_json(resources.to_json()) == resources
    old = resources.to_dict()
    for job in old["jobs"]:  # type: ignore[attr-defined]
        job.pop("cluster")
    assert ResourceSet.from_dict(old).job("a").cluster is None


def test_the_native_bundle_job_accepts_the_clustered_form(tmp_path: Path) -> None:
    bundles = pytest.importorskip("databricks.bundles.jobs")
    resources = build_resources(project(tmp_path, CLUSTER + JOB)).resources
    job = bundles.Job.from_dict(job_dict(resources.job("a")))
    assert job.job_clusters
    assert job.job_clusters[0].job_cluster_key == "heavy"


@pytest.mark.parametrize(
    ("cloud", "key", "availability"),
    [
        ("aws", "aws_attributes", "SPOT_WITH_FALLBACK"),
        ("azure", "azure_attributes", "SPOT_WITH_FALLBACK_AZURE"),
        ("gcp", "gcp_attributes", "PREEMPTIBLE_WITH_FALLBACK_GCP"),
    ],
)
def test_spot_executors_keep_the_driver_on_demand(tmp_path: Path, cloud: str, key: str, availability: str) -> None:
    cluster = clustered(tmp_path, f'num_workers = 4\nspot_executors = "{cloud}"\n')["job_clusters"][0]["new_cluster"]
    assert cluster[key] == {"availability": availability, "first_on_demand": 1}
    assert cluster["num_workers"] == 4
    assert not {"aws_attributes", "azure_attributes", "gcp_attributes"} - {key} & cluster.keys()


def test_a_cluster_without_spot_executors_renders_byte_identical(tmp_path: Path) -> None:
    spot = CLUSTER.replace("heavy", "wide") + 'num_workers = 4\nspot_executors = "aws"\n'
    both = JOB + '\n[jobs.b]\nselect = ["main.sales.clean"]\ncluster = "wide"\n'
    with_spot = build_resources(project(tmp_path / "with", CLUSTER + spot + both)).resources
    alone = build_resources(project(tmp_path / "alone", CLUSTER + JOB)).resources
    assert json.dumps(job_dict(with_spot.job("a")), sort_keys=True) == json.dumps(
        job_dict(alone.job("a")), sort_keys=True
    )
    assert parse_settings(cluster_table()).clusters["heavy"].spot_executors == ""


def test_the_snapshot_round_trips_spot_executors(tmp_path: Path) -> None:
    resources = build_resources(project(tmp_path, CLUSTER + 'spot_executors = "gcp"\n' + JOB)).resources
    assert ResourceSet.from_json(resources.to_json()) == resources
    cluster = resources.job("a").cluster
    assert cluster is not None
    assert cluster.spot_executors == "gcp"


def test_the_native_bundle_job_accepts_spot_executors(tmp_path: Path) -> None:
    bundles = pytest.importorskip("databricks.bundles.jobs")
    resources = build_resources(project(tmp_path, CLUSTER + 'spot_executors = "aws"\n' + JOB)).resources
    job = bundles.Job.from_dict(job_dict(resources.job("a")))
    assert job.job_clusters[0].new_cluster.aws_attributes is not None
