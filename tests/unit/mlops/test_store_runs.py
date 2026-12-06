"""Offline tests for finding runs by tags and deleting a stale run with its versions (fake tracking client)."""
# ruff: noqa: ARG005, PT018 - dense assertions on hand-derived values; the fake mirrors the client API

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mlops.errors import ModelError, ModelInUseError
from bricksmith.mlops.store import TAG_REGISTERED, ModelStore
from bricksmith.mlops.training import register_run, train_model
from tests.unit.mlops.test_models import CHURN, NAME, FakeTracking, ThresholdAdapter, training_rows

if TYPE_CHECKING:
    from pathlib import Path
    from types import SimpleNamespace

EXPERIMENT = "/exp/retrain"
_CLAUSE = re.compile(r"^tags\.`([^`]+)` = '([^']*)'$")


class Page(list[Any]):
    """One page of search results with the client's ``token`` for the next one."""

    def __init__(self, items: list[Any], token: str | None) -> None:
        super().__init__(items)
        self.token = token


class SearchingTracking(FakeTracking):
    """Adds run search (paged, active runs only, exact tag filter), run deletion and the ``run_id`` version filter."""

    def __init__(self, root: Path, page_size: int = 1000) -> None:
        super().__init__(root)
        self.page_size = page_size
        self.queries: list[str] = []

    def create_run(self, experiment_id: str, run_name: str = "", tags: dict[str, str] | None = None) -> SimpleNamespace:
        run = super().create_run(experiment_id, run_name, tags)
        run.info.experiment_id = experiment_id
        run.info.start_time = len(self.runs)
        run.info.lifecycle_stage = "active"
        return run

    def search_runs(
        self,
        experiment_ids: list[str],
        filter_string: str = "",
        max_results: int = 1000,
        order_by: list[str] | None = None,
        page_token: str | None = None,
    ) -> Page:
        self.queries.append(filter_string)
        assert order_by == ["attributes.start_time DESC"]
        wanted = {m[1]: m[2] for c in filter_string.split(" AND ") if (m := _CLAUSE.match(c))}
        assert len(wanted) == len(filter_string.split(" AND ")), filter_string
        hits = sorted(
            (
                r
                for r in self.runs.values()
                if r.info.experiment_id in experiment_ids
                and r.info.lifecycle_stage == "active"
                and all(r.data.tags.get(k) == v for k, v in wanted.items())
            ),
            key=lambda r: -r.info.start_time,
        )
        start = int(page_token or 0)
        size = min(max_results, self.page_size)
        end = start + size
        return Page(hits[start:end], str(end) if end < len(hits) else None)

    def get_run(self, run_id: str) -> SimpleNamespace:
        if run_id not in self.runs:
            msg = f"Run '{run_id}' not found"
            raise LookupError(msg)
        return self.runs[run_id]

    def delete_run(self, run_id: str) -> None:
        self.runs[run_id].info.lifecycle_stage = "deleted"

    def create_model_version(self, name: str, source: str, run_id: str, tags: dict[str, str]) -> SimpleNamespace:
        created = super().create_model_version(name, source, run_id, tags)
        created.name = name
        return created

    def search_model_versions(self, query: str) -> list[SimpleNamespace]:
        if not query.startswith("name = "):  # the Unity Catalog registry accepts only the name filter
            msg = f"INVALID_PARAMETER_VALUE: Unsupported filter query : `{query}`"
            raise ValueError(msg)
        return super().search_model_versions(query)

    def active(self, experiment: str) -> list[str]:
        experiment_id = self.experiments[experiment]
        runs = self.runs.items()
        return [k for k, r in runs if r.info.experiment_id == experiment_id and r.info.lifecycle_stage == "active"]


def make(tmp_path: Path, page_size: int = 1000) -> tuple[ModelStore, SearchingTracking]:
    client = SearchingTracking(tmp_path / "artifacts", page_size)
    return ModelStore(client, sleep=lambda _: None), client


def retrain(store: ModelStore, adapter: ThresholdAdapter) -> tuple[str, int]:
    """The idempotent retrain: drop the runs with the same identity tags (and their versions), train, register."""
    for stale in store.find_runs(EXPERIMENT, bricksmith_model=CHURN.model):
        store.delete_run(stale)
    run_id = train_model(store, adapter, CHURN, training_rows(), experiment=EXPERIMENT).run_id
    return run_id, register_run(store, NAME, CHURN.model, run_id)


def test_a_retrain_with_the_same_tags_leaves_one_run_and_one_version(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    adapter = ThresholdAdapter()
    first, _ = retrain(store, adapter)
    second, version = retrain(store, adapter)
    assert first != second and adapter.fits == 2
    assert client.active(EXPERIMENT) == [second]
    assert [(v.version, v.run_id) for v in store.versions(NAME)] == [(version, second)]
    assert store.find_runs(EXPERIMENT, bricksmith_model=CHURN.model) == [second]


def test_find_runs_matches_every_tag_newest_first_and_skips_deleted_runs_and_other_experiments(tmp_path: Path) -> None:
    store, client = make(tmp_path, page_size=2)
    experiment = store.experiment_id(EXPERIMENT)
    other = store.experiment_id("/exp/other")
    ids = [client.create_run(experiment, tags={"m": "a", "s": "x"}).info.run_id for _ in range(3)]
    client.create_run(experiment, tags={"m": "a", "s": "y"})
    client.create_run(other, tags={"m": "a", "s": "x"})
    client.delete_run(ids[1])
    assert store.find_runs(EXPERIMENT, m="a", s="x") == [ids[2], ids[0]]
    assert len(store.find_runs(EXPERIMENT, m="a")) == 3  # three active runs, read over two pages
    assert client.queries[0] == "tags.`m` = 'a' AND tags.`s` = 'x'"


def test_find_runs_ignores_a_looser_client_filter(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    experiment = store.experiment_id(EXPERIMENT)
    keep = client.create_run(experiment, tags={"m": "a"}).info.run_id
    client.create_run(experiment, tags={"m": "ab"})
    client.search_runs = lambda *a, **k: Page(list(client.runs.values())[::-1], None)  # pyright: ignore[reportAttributeAccessIssue]
    assert store.find_runs(EXPERIMENT, m="a") == [keep]


def test_find_runs_on_an_absent_experiment_returns_nothing_and_creates_nothing(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    assert store.find_runs("/exp/missing", m="a") == []
    assert client.experiments == {}


def test_find_runs_refuses_no_tags_and_a_quoted_value(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    store.experiment_id(EXPERIMENT)
    with pytest.raises(ModelError, match="at least one tag"):
        store.find_runs(EXPERIMENT)
    with pytest.raises(ModelError, match="single quote"):
        store.find_runs(EXPERIMENT, m="a' OR tags.m != '")
    assert client.queries == []


def test_delete_run_drops_only_its_own_versions(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    adapter = ThresholdAdapter()
    kept = train_model(store, adapter, CHURN, training_rows(), experiment=EXPERIMENT).run_id
    stale = train_model(store, adapter, CHURN, training_rows(), experiment=EXPERIMENT).run_id
    register_run(store, NAME, CHURN.model, kept)
    register_run(store, NAME, CHURN.model, stale)
    register_run(store, NAME, CHURN.model, stale)
    assert store.delete_run(stale) == [(NAME, 2), (NAME, 3)]
    assert [v.version for v in store.versions(NAME)] == [1]
    assert client.active(EXPERIMENT) == [kept]


def test_delete_run_refuses_an_aliased_version_and_deletes_nothing(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    run_id = train_model(store, ThresholdAdapter(), CHURN, training_rows(), experiment=EXPERIMENT).run_id
    version = register_run(store, NAME, CHURN.model, run_id)
    store.set_alias(NAME, "champion", version)
    with pytest.raises(ModelInUseError, match="champion"):
        store.delete_run(run_id)
    assert [v.version for v in store.versions(NAME)] == [version]
    assert client.active(EXPERIMENT) == [run_id]


def test_delete_run_keeps_versions_on_request_and_is_a_no_op_for_a_missing_run(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    run_id = train_model(store, ThresholdAdapter(), CHURN, training_rows(), experiment=EXPERIMENT).run_id
    register_run(store, NAME, CHURN.model, run_id)
    assert store.delete_run(run_id, drop_versions=False) == []
    assert [v.version for v in store.versions(NAME)] == [1]
    assert client.active(EXPERIMENT) == []
    assert store.delete_run("run-gone") == []


def test_create_version_records_each_registered_name_on_the_run_once(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    run_id = train_model(store, ThresholdAdapter(), CHURN, training_rows(), experiment=EXPERIMENT).run_id
    register_run(store, NAME, CHURN.model, run_id)
    register_run(store, NAME, CHURN.model, run_id)
    store.create_version("main.other.churn_v1", CHURN.model, run_id)
    assert client.runs[run_id].data.tags[TAG_REGISTERED] == f"main.other.churn_v1,{NAME}"
    assert store.delete_run(run_id) == [("main.other.churn_v1", 1), (NAME, 1), (NAME, 2)]
    assert client.versions == {}


def test_delete_run_finds_versions_of_an_untagged_run_through_names(tmp_path: Path) -> None:
    store, client = make(tmp_path)
    run_id = train_model(store, ThresholdAdapter(), CHURN, training_rows(), experiment=EXPERIMENT).run_id
    register_run(store, NAME, CHURN.model, run_id)
    del client.runs[run_id].data.tags[TAG_REGISTERED]  # registered by an earlier release
    store.experiment_id(EXPERIMENT)
    other = train_model(store, ThresholdAdapter(), CHURN, training_rows(), experiment=EXPERIMENT).run_id
    assert store.delete_run(other, names=[NAME, "main.sandbox.absent"]) == []
    assert store.delete_run(run_id, names=[NAME, "main.sandbox.absent"]) == [(NAME, 1)]
    assert client.versions == {}
