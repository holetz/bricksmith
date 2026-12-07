"""Deployment units: declaration, deterministic ownership and per-unit resources on synthetic projects."""

from __future__ import annotations

import textwrap
import tomllib
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.dab import ResourceSet, adapter, assemble, build_resources
from bricksmith.dab.spec import UnitSpec, parse_settings
from bricksmith.dab.units import Owner, locate
from bricksmith.errors import ConfigError, ValidationError
from bricksmith.graph import load_graph
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path


def settings(text: str) -> tuple[UnitSpec, ...]:
    return parse_settings(tomllib.loads(text)).units


def test_no_units_table_declares_no_unit() -> None:
    assert settings("[bundle]\nwheel = 'x.whl'\n") == ()


def test_units_parse_with_default_root_and_overrides() -> None:
    units = settings(
        """
        [units.ingest]
        select = ["main.raw.*"]

        [units.serve]
        root = "deploy/serve/"
        select = "main.sales.*"
        owns = { "jobs.nightly" = "runs beside its caller" }
        """
    )
    assert units == (
        UnitSpec("ingest", "units/ingest", ("main.raw.*",)),
        UnitSpec("serve", "deploy/serve", ("main.sales.*",), {"jobs.nightly": "runs beside its caller"}),
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[units.a]\nroot = 'x'\n", "select"),
        ("[units.a]\nselect = ['m.s.*']\nroot = '/abs'\n", "relative directory"),
        ("[units.a]\nselect = ['m.s.*']\nroot = '../out'\n", "relative directory"),
        ("[units.a]\nselect = ['m.s.*']\nroot = '.'\n", "relative directory"),
        ("[units.a]\nselect = ['m.s.*']\nowns = { 'jobs.x' = '  ' }\n", "justification"),
        ("[units.a]\nselect = ['m.s.*']\nowns = { 'nightly' = 'why' }\n", "resource address"),
        ("[units.a]\nselect = ['m.s.*']\ncolour = 'red'\n", "unknown key"),
        ("[units.1a]\nselect = ['m.s.*']\n", "unit name"),
        ("[units.a]\nselect = ['m.s.*']\nroot = 'u'\n[units.b]\nselect = ['m.t.*']\nroot = 'u'\n", "already the root"),
    ],
)
def test_malformed_units_are_config_errors(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        settings(text)


HEADER = "from bricksmith.tasks import Task\n"

TASKS = {
    "catalogs/main/raw/pull_a.py": 'class PullA(Task):\n    outputs = "a"\n    def run(self, ctx): ...\n',
    "catalogs/main/raw/pull_b.py": 'class PullB(Task):\n    outputs = "b"\n    def run(self, ctx): ...\n',
    "catalogs/main/raw/pull_c.py": 'class PullC(Task):\n    outputs = "c"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": (
        'class Orders(Task):\n    outputs = "orders"\n    reads = ["raw.a", "raw.b"]\n    def run(self, ctx): ...\n'
    ),
    "catalogs/main/sales/totals.py": (
        'class Totals(Task):\n    outputs = "totals"\n    reads = "orders"\n    def run(self, ctx): ...\n'
    ),
}

UNITS = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"
preserved = ["jobs.legacy_export"]

[bundle.volumes.landing]
schema = "main.raw"

[jobs.load]
select = ["main.raw.pull_a"]

[jobs.mixed]
select = ["main.raw.pull_b", "main.raw.pull_c", "main.sales.orders"]
contracts = { "main.raw.pull_a" = "run_job:load" }

[jobs.report]
select = ["main.sales.totals"]
contracts = { "main.sales.orders" = "run_job:mixed" }

[units.ingest]
select = ["main.raw.*"]
owns = { "jobs.legacy_export" = "the hand-written export lives in the ingest root" }

[units.serve]
select = ["main.sales.*"]
"""


def write_project(root: Path, toml: str = UNITS) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + text, encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


def addresses(resources: ResourceSet) -> set[str]:
    found = {f"jobs.{j.key}" for j in resources.jobs}
    found |= {f"schemas.{s.key}" for s in resources.schemas if s.managed}
    found |= {f"volumes.{v.key}" for v in resources.volumes if v.managed}
    found |= {f"catalogs.{c.key}" for c in resources.catalogs if c.managed}
    return found | set(resources.preserved)


def test_every_resource_has_exactly_one_owner(tmp_path: Path) -> None:
    assembly = build_resources(write_project(tmp_path))
    assert assembly.ok, [d.text() for d in assembly.diagnostics]
    owners = {address: (owner.unit, owner.reason) for address, owner in assembly.owners.items()}
    assert owners == {
        "jobs.legacy_export": ("ingest", "override: the hand-written export lives in the ingest root"),
        "jobs.load": ("ingest", "1 of 1 tasks"),
        "jobs.mixed": ("ingest", "2 of 3 tasks"),
        "jobs.report": ("serve", "1 of 1 tasks"),
        "schemas.main_raw": ("ingest", "3 of 3 tasks"),
        "schemas.main_sales": ("serve", "2 of 2 tasks"),
        "volumes.main_raw_landing": ("ingest", "follows schemas.main_raw"),
    }
    assert set(owners) == addresses(assembly.resources)


def test_a_unit_slice_lists_no_other_units_resource(tmp_path: Path) -> None:
    root = write_project(tmp_path)
    everything = build_resources(root)
    slices = {unit: build_resources(root, unit=unit) for unit in ("ingest", "serve")}
    for unit, assembly in slices.items():
        assert assembly.unit == unit
        mine = addresses(assembly.resources)
        assert mine == {a for a, owner in everything.owners.items() if owner.unit == unit}
    assert addresses(slices["ingest"].resources).isdisjoint(addresses(slices["serve"].resources))
    assert addresses(slices["ingest"].resources) | addresses(slices["serve"].resources) == addresses(
        everything.resources
    )


def test_unknown_unit_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="unknown deployment unit 'nope'"):
        build_resources(write_project(tmp_path), unit="nope")


def test_a_project_without_units_is_unchanged(tmp_path: Path) -> None:
    toml = UNITS.split("[units.ingest]", maxsplit=1)[0]
    root = write_project(tmp_path, toml)
    assembly = build_resources(root)
    assert assembly.owners == {}
    assert assembly.unit == ""
    rebuilt = assemble(load_graph(root), load_project(root), parse_settings(tomllib.loads(toml)))
    assert rebuilt.resources.fingerprint == assembly.resources.fingerprint


def codes(root: Path) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for item in build_resources(root).errors:
        found.setdefault(item.code, set()).add(item.subject)
    return found


def test_unowned_and_overlapping_tasks_are_errors(tmp_path: Path) -> None:
    toml = UNITS.replace('select = ["main.sales.*"]\n', 'select = ["main.sales.orders", "main.raw.pull_b"]\n')
    found = codes(write_project(tmp_path, toml))
    assert found["unowned_task"] == {"main.sales.totals"}
    assert found["unit_overlap"] == {"main.raw.pull_b"}


def test_a_tie_needs_an_override_and_the_override_wins(tmp_path: Path) -> None:
    toml = UNITS.replace('"main.raw.pull_c", "main.sales.orders"]', '"main.sales.orders"]')
    toml = toml.replace(
        '[jobs.load]\nselect = ["main.raw.pull_a"]', '[jobs.load]\nselect = ["main.raw.pull_a", "main.raw.pull_c"]'
    )
    assert codes(write_project(tmp_path, toml))["ambiguous_owner"] == {"jobs.mixed"}
    resolved = toml + 'owns = { "jobs.mixed" = "the sales side starts it" }\n'
    assembly = build_resources(write_project(tmp_path, resolved))
    assert assembly.ok, [d.text() for d in assembly.errors]
    assert assembly.owners["jobs.mixed"].unit == "serve"


def test_resources_without_a_task_basis_need_an_override(tmp_path: Path) -> None:
    toml = UNITS.replace('owns = { "jobs.legacy_export" = "the hand-written export lives in the ingest root" }\n', "")
    toml = toml.replace("[bundle.volumes.landing]", '[bundle.schemas."main.empty"]\n\n[bundle.volumes.landing]')
    found = codes(write_project(tmp_path, toml))
    assert found["unowned_resource"] == {"jobs.legacy_export", "schemas.main_empty"}


def test_override_of_an_unknown_or_doubly_claimed_address(tmp_path: Path) -> None:
    toml = UNITS + 'owns = { "jobs.ghost" = "why", "jobs.legacy_export" = "also here" }\n'
    found = codes(write_project(tmp_path, toml))
    assert found["unknown_override"] == {"jobs.ghost"}
    assert found["unit_overlap"] == {"jobs.legacy_export"}


def test_managed_catalog_follows_the_tasks_of_its_schemas(tmp_path: Path) -> None:
    toml = UNITS.replace("[bundle]\n", "[bundle]\nmanage_catalogs = true\n")
    assembly = build_resources(write_project(tmp_path, toml))
    assert assembly.ok, [d.text() for d in assembly.errors]
    assert assembly.owners["catalogs.main"] == Owner("ingest", "3 of 5 tasks")
    assert "catalogs.main" not in addresses(build_resources(tmp_path, unit="serve").resources)


def test_locate_resolves_the_project_and_the_unit(tmp_path: Path) -> None:
    root = write_project(tmp_path)
    (root / "units" / "serve").mkdir(parents=True)
    (root / "elsewhere").mkdir()
    assert locate(root) == (root.resolve(), None)
    assert locate(root / "units" / "serve") == (root.resolve(), "serve")
    assert locate(root / "elsewhere") == ((root / "elsewhere").resolve(), None)


def test_load_resources_builds_only_the_unit_of_its_bundle_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path)
    (root / "units" / "ingest").mkdir(parents=True)
    seen: list[tuple[ResourceSet, Path]] = []
    monkeypatch.setattr(adapter, "_require", lambda: None)
    monkeypatch.setattr(adapter, "to_resources", lambda resources, project: seen.append((resources, project)))
    bundle = SimpleNamespace(target=None)
    adapter.load_resources(cast("Any", bundle), root / "units" / "ingest")
    resources, project = seen[0]
    assert project == root.resolve()
    assert {j.key for j in resources.jobs} == {"load", "mixed"}
    with pytest.raises(ValidationError, match=r"declares deployment units.*ingest \(units/ingest\)"):
        adapter.load_resources(cast("Any", bundle), root)
