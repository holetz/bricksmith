"""Contracts between deployment units: which edges cross units and what covers them, on synthetic projects."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.dab import build_resources
from bricksmith.dab.spec import load_settings
from bricksmith.dab.units import job_units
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
