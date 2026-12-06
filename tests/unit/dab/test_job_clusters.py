"""Per-job classic clusters next to serverless, on synthetic projects written to ``tmp_path``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.dab import build_resources
from bricksmith.dab.spec import parse_settings
from bricksmith.errors import ConfigError
from tests.unit.dab.test_dab import codes, project

if TYPE_CHECKING:
    from pathlib import Path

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
