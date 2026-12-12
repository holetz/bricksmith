"""Contracts between deployment units: which edges cross units and what covers them, on synthetic projects."""

from __future__ import annotations

import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.dab import ResourceSet, adapter, build_resources
from bricksmith.dab.spec import load_settings
from bricksmith.dab.units import UnitContract, job_units
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.dab.build import Assembly

HEADER = "from bricksmith.tasks import Task\n"

TASKS = {
    "catalogs/main/raw/pull_a.py": 'class PullA(Task):\n    outputs = "a"\n    def run(self, ctx): ...\n',
    "catalogs/main/raw/pull_b.py": 'class PullB(Task):\n    outputs = "b"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": (
        'class Orders(Task):\n    outputs = "orders"\n    reads = ["raw.a", "raw.b"]\n    def run(self, ctx): ...\n'
    ),
    "catalogs/main/sales/totals.py": (
        'class Totals(Task):\n    outputs = "totals"\n    reads = "orders"\n    def run(self, ctx): ...\n'
    ),
}

JOBS = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"

[jobs.load]
select = ["main.raw.*"]

[jobs.report]
select = ["main.sales.*"]
"""

UNITS = """
[units.ingest]
select = ["main.raw.*"]

[units.serve]
select = ["main.sales.*"]
"""


def write_project(root: Path, toml: str) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + text, encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


def with_contract(contract: str, extra: str = "") -> str:
    return JOBS + extra + f'contracts = {{ "main.raw.*" = "{contract}" }}\n'


def errors(assembly: Assembly) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for item in assembly.errors:
        found.setdefault(item.code, []).append(item.message)
    return found


def test_jobs_are_placed_in_units_before_assembly(tmp_path: Path) -> None:
    root = write_project(tmp_path, JOBS + UNITS)
    assert job_units(load_graph(root), load_settings(root)) == {"load": "ingest", "report": "serve"}
    moved = JOBS + UNITS.replace("[units.ingest]\n", '[units.ingest]\nowns = { "jobs.report" = "runs beside load" }\n')
    root = write_project(tmp_path, moved)
    assert job_units(load_graph(root), load_settings(root)) == {"load": "ingest", "report": "ingest"}
    root = write_project(tmp_path, JOBS)
    assert job_units(load_graph(root), load_settings(root)) == {}


def test_an_uncontracted_edge_across_units_fails_validation(tmp_path: Path) -> None:
    found = errors(build_resources(write_project(tmp_path, JOBS + UNITS)))
    assert "cross_job_edge" not in found
    assert len(found["cross_unit_edge"]) == 2  # orders reads pull_a and pull_b
    message = found["cross_unit_edge"][0]
    assert "unit serve" in message
    assert "unit ingest" in message
    assert "run_job, trigger or external" in message


def test_the_same_edge_without_units_stays_a_cross_job_edge(tmp_path: Path) -> None:
    found = errors(build_resources(write_project(tmp_path, JOBS)))
    assert "cross_unit_edge" not in found
    assert len(found["cross_job_edge"]) == 2


def test_an_edge_inside_one_unit_is_still_a_cross_job_edge(tmp_path: Path) -> None:
    toml = JOBS + UNITS.replace('select = ["main.raw.*"]', 'select = ["main.raw.*", "main.sales.*"]', 1)
    toml = toml.replace('[units.serve]\nselect = ["main.sales.*"]\n', "")
    found = errors(build_resources(write_project(tmp_path, toml)))
    assert "cross_unit_edge" not in found
    assert len(found["cross_job_edge"]) == 2


def test_run_job_and_trigger_contracts_cover_a_cross_unit_edge(tmp_path: Path) -> None:
    started = build_resources(write_project(tmp_path, with_contract("run_job:load") + UNITS))
    assert started.ok, [d.text() for d in started.errors]
    triggered = with_contract("trigger", 'trigger_tables = ["main.raw.a", "main.raw.b"]\n') + UNITS
    assembly = build_resources(write_project(tmp_path, triggered))
    assert assembly.ok, [d.text() for d in assembly.errors]


def test_an_external_contract_acknowledges_a_producer_in_another_unit(tmp_path: Path) -> None:
    assembly = build_resources(write_project(tmp_path, with_contract("external") + UNITS))
    assert assembly.ok, [d.text() for d in assembly.errors]


def test_an_external_contract_cannot_cover_a_job_of_the_same_bundle(tmp_path: Path) -> None:
    found = errors(build_resources(write_project(tmp_path, with_contract("external"))))
    assert any("external contract cannot cover" in message for message in found["cross_job_edge"])


def test_run_job_contracts_order_the_units(tmp_path: Path) -> None:
    root = write_project(tmp_path, with_contract("run_job:load") + UNITS)
    assembly = build_resources(root)
    assert assembly.ok, [d.text() for d in assembly.errors]
    assert assembly.contracts == (UnitContract("serve", "ingest", "run_job", "report", "load"),)
    assert assembly.unit_after == {"ingest": (), "serve": ("ingest",)}
    assert assembly.unit_order == ("ingest", "serve")


def test_trigger_and_external_contracts_impose_no_order(tmp_path: Path) -> None:
    for contract, extra in (("trigger", 'trigger_tables = ["main.raw.a", "main.raw.b"]\n'), ("external", "")):
        assembly = build_resources(write_project(tmp_path, with_contract(contract, extra) + UNITS))
        assert assembly.ok, [d.text() for d in assembly.errors]
        assert [c.kind for c in assembly.contracts] == [contract]
        assert assembly.unit_after == {"ingest": (), "serve": ()}
        assert assembly.unit_order == ("ingest", "serve")


def test_units_starting_each_others_jobs_are_a_cycle(tmp_path: Path) -> None:
    toml = """
    [bundle]
    wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"

    [jobs.load]
    select = ["main.raw.*"]

    [jobs.orders]
    select = ["main.sales.orders"]
    contracts = { "main.raw.*" = "run_job:load" }

    [jobs.totals]
    select = ["main.sales.totals"]
    contracts = { "main.sales.orders" = "run_job:orders" }

    [units.ingest]
    select = ["main.raw.*"]
    owns = { "jobs.totals" = "publishes from the ingest side" }

    [units.serve]
    select = ["main.sales.*"]
    """
    assembly = build_resources(write_project(tmp_path, toml))
    found = errors(assembly)
    assert found["unit_cycle"] == ["units start each other's jobs: ingest -> serve -> ingest"]
    assert "job_cycle" not in found


def test_a_unit_slice_names_the_jobs_it_starts_in_other_units(tmp_path: Path) -> None:
    root = write_project(tmp_path, with_contract("run_job:load") + UNITS)
    serve = build_resources(root, unit="serve")
    assert serve.started == {"load": "load"}
    assert build_resources(root, unit="ingest").started == {}
    assert build_resources(root).started == {}


def test_a_project_without_units_has_no_order(tmp_path: Path) -> None:
    assembly = build_resources(write_project(tmp_path, with_contract("run_job:load")))
    assert assembly.ok, [d.text() for d in assembly.errors]
    assert (assembly.contracts, assembly.unit_after, assembly.unit_order, assembly.started) == ((), {}, (), {})


def run_job_fields(resources: ResourceSet) -> list[object]:
    return [
        adapter.job_dict(job)["tasks"][index]["run_job_task"]["job_id"]
        for job in resources.jobs
        for index, task in enumerate(job.tasks)
        if task.kind == "run_job"
    ]


def test_a_started_job_of_another_unit_renders_the_id_resolved_by_name(tmp_path: Path) -> None:
    serve = build_resources(write_project(tmp_path, with_contract("run_job:load") + UNITS), unit="serve")
    assert run_job_fields(serve.resources) == ["${resources.jobs.load.id}"]
    assert "job_id" not in serve.resources.to_json()  # the snapshot keeps the job key, never an id
    bound = adapter.bind_started_jobs(serve.resources, serve.started, {"load": 4242})
    assert run_job_fields(bound) == [4242]
    with pytest.raises(ValidationError, match=r"starts jobs other units deploy \(load\)"):
        adapter.bind_started_jobs(serve.resources, serve.started, {})


def test_a_run_job_inside_the_bundle_keeps_its_reference(tmp_path: Path) -> None:
    assembly = build_resources(write_project(tmp_path, with_contract("run_job:load")))
    assert run_job_fields(adapter.bind_started_jobs(assembly.resources, assembly.started, {})) == [
        "${resources.jobs.load.id}"
    ]


@pytest.mark.parametrize("raw", ["not json", '["load"]', '{"load": "4242"}', '{"load": true}'])
def test_malformed_resolved_ids_are_refused(raw: str) -> None:
    with pytest.raises(ValidationError, match=adapter.JOB_IDS_ENV):
        adapter.resolved_job_ids({adapter.JOB_IDS_ENV: raw})


def test_resolved_ids_are_read_from_the_environment() -> None:
    assert adapter.resolved_job_ids({}) == {}
    assert adapter.resolved_job_ids({adapter.JOB_IDS_ENV: '{"load": 7}'}) == {"load": 7}


def test_load_resources_binds_the_resolved_ids_or_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = write_project(tmp_path, with_contract("run_job:load") + UNITS)
    (root / "units" / "serve").mkdir(parents=True)
    seen: list[ResourceSet] = []
    monkeypatch.setattr(adapter, "_require", lambda: None)
    monkeypatch.setattr(adapter, "to_resources", lambda resources, _project: seen.append(resources))
    bundle = cast("Any", SimpleNamespace(target=None))
    monkeypatch.delenv(adapter.JOB_IDS_ENV, raising=False)
    with pytest.raises(ValidationError, match="bricksmith bundle plan --unit"):
        adapter.load_resources(bundle, root / "units" / "serve")
    monkeypatch.setenv(adapter.JOB_IDS_ENV, '{"load": 31}')
    adapter.load_resources(bundle, root / "units" / "serve")
    assert run_job_fields(seen[0]) == [31]


def _restrict(toml: str, load: str, report: str = "") -> str:
    toml = toml.replace('[jobs.load]\nselect = ["main.raw.*"]\n', f'[jobs.load]\nselect = ["main.raw.*"]\n{load}', 1)
    return toml.replace(
        '[jobs.report]\nselect = ["main.sales.*"]\n', f'[jobs.report]\nselect = ["main.sales.*"]\n{report}', 1
    )


def test_a_run_job_contract_to_a_restricted_job_needs_the_consumer_restricted_too(tmp_path: Path) -> None:
    contract = 'contracts = { "main.raw.*" = "run_job:load" }\n'
    base = JOBS + contract + UNITS
    unrestricted_consumer = _restrict(base, 'targets = ["prod"]\n')
    found = errors(build_resources(write_project(tmp_path, unrestricted_consumer)))
    assert set(found["target_mismatch"]) == {"job load is not deployed to every target of report"}
    outside = _restrict(base, 'targets = ["prod"]\n', 'targets = ["prod", "dev"]\n')
    assert "target_mismatch" in errors(build_resources(write_project(tmp_path, outside)))


def test_a_run_job_contract_passes_when_the_producer_covers_every_consumer_target(tmp_path: Path) -> None:
    contract = 'contracts = { "main.raw.*" = "run_job:load" }\n'
    base = JOBS + contract + UNITS
    for load, report in (('targets = ["prod"]\n', 'targets = ["prod"]\n'), ("", ""), ("", 'targets = ["prod"]\n')):
        found = errors(build_resources(write_project(tmp_path, _restrict(base, load, report))))
        assert "target_mismatch" not in found
