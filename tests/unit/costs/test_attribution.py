from __future__ import annotations

from bricksmith.costs.attribution import UNATTRIBUTED, resolve

RESOURCES = {"jobs": {"11": "nightly"}, "warehouses": {"wh1": "main"}}


def test_a_declared_job_wins() -> None:
    row = {"job_id": "11", "warehouse_id": "wh1", "tags": {"project": "x"}}
    assert resolve(row, RESOURCES, ("project",)) == "job:nightly"


def test_a_declared_warehouse_follows_the_job() -> None:
    assert resolve({"job_id": "99", "warehouse_id": "wh1"}, RESOURCES) == "warehouse:main"


def test_the_first_declared_tag_key_present_attributes_the_row() -> None:
    row = {"tags": {"cost_center": "c1", "project": "p1"}}
    assert resolve(row, RESOURCES, ("project", "cost_center")) == "tag:project=p1"


def test_an_empty_tag_does_not_count() -> None:
    assert resolve({"tags": {"project": ""}}, RESOURCES, ("project",)) == UNATTRIBUTED


def test_a_row_matching_nothing_is_unattributed() -> None:
    assert (
        resolve({"job_id": "99", "warehouse_id": None, "tags": {"other": "v"}}, RESOURCES, ("project",)) == UNATTRIBUTED
    )
    assert resolve({}, {}) == UNATTRIBUTED
