"""The unit migration plan: moves, identities, ordered steps and the zero-recreation check, on synthetic projects."""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import adapter, migrate
from bricksmith.dab.build import build_resources
from bricksmith.dab.spec import UnitSpec, load_settings
from bricksmith.errors import ConfigError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from bricksmith.dab.model import ResourceSet

TASKS = {
    "catalogs/main/raw/pull.py": 'class Pull(Task):\n    outputs = "a"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": 'class Orders(Task):\n    outputs = "orders"\n    def run(self, ctx): ...\n',
}

JOBS = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"
{extra}
[jobs.load]
select = ["main.raw.*"]

[jobs.report]
select = ["main.sales.*"]
"""

ONE_UNIT = """
[units.ingest]
select = ["main.*"]
"""

TWO_UNITS = """
[units.ingest]
select = ["main.raw.*"]

[units.serve]
root = "deploy/serve"
select = ["main.sales.*"]
"""


def write_project(root: Path, units: str, extra: str = "") -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from bricksmith.tasks import Task\n" + text, encoding="utf-8")
    toml = textwrap.dedent(JOBS).format(extra=extra) + textwrap.dedent(units)
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return root


def units_payload(root: Path, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    assert main(["--json", "bundle", "units", "--project", str(root)]) == 0
    return json.loads(capsys.readouterr().out)


def saved(root: Path, payload: dict[str, Any]) -> Path:
    path = root / "before.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def migration(root: Path, before: Path) -> migrate.Migration:
    assembly = build_resources(root)
    settings = load_settings(root)
    return migrate.plan(migrate.read_before(before), assembly, settings.units, settings.adopt)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def test_splitting_one_unit_into_two_moves_without_recreations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path, ONE_UNIT)
    before = saved(tmp_path, units_payload(root, capsys))
    write_project(root, TWO_UNITS)
    result = migration(root, before)
    assert [m.address for m in result.moves] == ["jobs.report", "schemas.main_sales"]
    assert {(m.source, m.destination) for m in result.moves} == {("ingest", "serve")}
    assert result.recreations == ()
    assert [(s.action, s.address, s.root) for s in result.steps] == [
        ("unbind", "jobs.report", "units/ingest"),
        ("unbind", "schemas.main_sales", "units/ingest"),
        ("bind", "jobs.report", "deploy/serve"),
        ("bind", "schemas.main_sales", "deploy/serve"),
    ]
    assert result.deploy == ("ingest", "serve")
    report, sales = result.moves
    assert report.identity == migrate.Identity("name", "report")
    assert report.key == "report"
    assert sales.identity == migrate.Identity("schema", "main.sales")
    assert result.to_dict()["recreations"] == 0
    assert result.text().splitlines()[-1] == "recreations: 0"
    assert "step 3: bind jobs.report  into serve (deploy/serve)" in result.text()


def test_a_source_unit_no_longer_declared_is_a_recreation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = write_project(tmp_path, ONE_UNIT.replace("ingest", "everything"))
    before = saved(tmp_path, units_payload(root, capsys))
    write_project(root, TWO_UNITS)
    result = migration(root, before)
    assert len(result.recreations) == len(result.moves) == 4
    assert "no longer declared" in result.recreations[0].recreation
    assert result.steps == ()
    assert result.text().splitlines()[-1] == "recreations: 4"


def test_a_hand_written_resource_has_no_bind_identity(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    extra = 'preserved = ["jobs.legacy"]\n'
    root = write_project(tmp_path, ONE_UNIT + 'owns = { "jobs.legacy" = "hand-written" }\n', extra)
    before = saved(tmp_path, units_payload(root, capsys))
    write_project(root, TWO_UNITS + 'owns = { "jobs.legacy" = "hand-written" }\n', extra)
    result = migration(root, before)
    (legacy,) = (m for m in result.moves if m.address == "jobs.legacy")
    assert legacy.identity is None
    assert result.recreations == (legacy,)
    assert "jobs.legacy" not in {s.address for s in result.steps}


@dataclass(frozen=True)
class FakeOwner:
    unit: str


@dataclass(frozen=True)
class FakeJob:
    key: str
    name: str


@dataclass(frozen=True)
class FakeResources:
    jobs: tuple[FakeJob, ...] = ()
    catalogs: tuple[()] = ()
    schemas: tuple[()] = ()
    volumes: tuple[()] = ()
    genie_spaces: tuple[()] = ()
    preserved: tuple[()] = ()


@dataclass(frozen=True)
class FakeAssembly:
    owners: dict[str, FakeOwner]
    resources: FakeResources
    unit_order: tuple[str, ...]


def fake_plan(
    before: Sequence[object], owners: dict[str, str], jobs: tuple[str, ...], order: tuple[str, ...]
) -> migrate.Migration:
    assembly = FakeAssembly(
        {a: FakeOwner(u) for a, u in owners.items()}, FakeResources(tuple(FakeJob(k, k) for k in jobs)), order
    )
    units = [UnitSpec(name, f"units/{name}", ()) for name in order]
    return migrate.plan(migrate.parse_before(before), assembly, units)  # type: ignore[arg-type]


def test_creates_and_removals_are_listed_not_moved() -> None:
    before = [{"name": "a", "root": "units/a", "owns": [{"address": "jobs.old"}, {"address": "jobs.kept"}]}]
    result = fake_plan(before, {"jobs.kept": "a", "jobs.new": "a"}, ("kept", "new"), ("a",))
    assert result.creates == (("jobs.new", "a"),)
    assert result.removals == (("jobs.old", "a"),)
    assert result.moves == result.steps == ()
    assert result.deploy == ()


def test_binds_follow_the_deploy_order_and_untargeted_addresses_do_not_move() -> None:
    owns = [{"address": "jobs.a"}, {"address": "jobs.b"}, {"address": "jobs.elsewhere"}]
    before = [{"name": "x", "root": "units/x", "owns": owns}]
    owners = {"jobs.a": "early", "jobs.b": "late", "jobs.elsewhere": "late"}
    result = fake_plan(before, owners, ("a", "b"), ("x", "late", "early"))
    assert [(s.action, s.address) for s in result.steps] == [
        ("unbind", "jobs.a"),
        ("unbind", "jobs.b"),
        ("bind", "jobs.b"),
        ("bind", "jobs.a"),
    ]
    assert result.deploy == ("x", "late", "early")
    assert [m.address for m in result.moves] == ["jobs.a", "jobs.b"]


def test_genie_spaces_bind_by_declared_id_else_by_title() -> None:
    adopted = {"genie_spaces.sales": "s-1"}
    assert migrate.identity("genie_spaces.sales", "Sales", adopted) == migrate.Identity("declared", "s-1")
    assert migrate.identity("genie_spaces.stock", "Stock", adopted) == migrate.Identity("title", "Stock")
    assert migrate.identity("volumes.v", "main.raw.files", {}) == migrate.Identity("volume", "main.raw.files")
    assert migrate.identity("catalogs.main", "main", {}) == migrate.Identity("catalog", "main")
    assert migrate.identity("jobs.legacy", "", {}) is None
    assert migrate.Identity("declared", "s-1").offline
    assert not migrate.Identity("title", "Stock").offline


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"units": []}', "declares no deployment units"),
        ('{"ok": true}', "declares no deployment units"),
        ("not json", "cannot read"),
        ('{"units": [{"name": "a"}]}', "a name, a root and an owns list"),
        ('{"units": [{"name": "a", "root": "r", "owns": [{}]}]}', "without an address"),
        (
            (
                '{"units": [{"name": "a", "root": "r", "owns": [{"address": "jobs.x"}]},'
                ' {"name": "b", "root": "s", "owns": [{"address": "jobs.x"}]}]}'
            ),
            "both own jobs.x",
        ),
    ],
)
def test_a_payload_without_units_or_of_another_shape_is_refused(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "before.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        migrate.read_before(path)


def test_a_unit_keeps_the_addresses_it_is_unbinding(tmp_path: Path) -> None:
    root = write_project(tmp_path, TWO_UNITS)
    plain = build_resources(root, unit="ingest").resources
    kept = build_resources(root, unit="ingest", keep=("jobs.report", "schemas.main_sales")).resources
    assert {j.key for j in plain.jobs} == {"load"}
    assert {j.key for j in kept.jobs} == {"load", "report"}
    assert {s.key for s in kept.schemas if s.managed} == {s.key for s in plain.schemas if s.managed} | {"main_sales"}
    assert build_resources(root, keep=("jobs.report",)).resources == build_resources(root).resources


def test_the_loader_reads_the_kept_addresses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = write_project(tmp_path, TWO_UNITS)
    (root / "units" / "ingest").mkdir(parents=True)
    seen: list[ResourceSet] = []
    monkeypatch.setattr(adapter, "_require", lambda: None)
    monkeypatch.setattr(adapter, "to_resources", lambda resources, project: seen.append(resources))  # noqa: ARG005
    bundle = cast("Any", SimpleNamespace(target=None))
    adapter.load_resources(bundle, root / "units" / "ingest")
    monkeypatch.setenv(adapter.UNIT_KEEP_ENV, json.dumps(["jobs.report"]))
    adapter.load_resources(bundle, root / "units" / "ingest")
    assert [{j.key for j in resources.jobs} for resources in seen] == [{"load"}, {"load", "report"}]
    monkeypatch.setenv(adapter.UNIT_KEEP_ENV, '{"jobs.report": 1}')
    with pytest.raises(ValidationError, match="JSON list of resource addresses"):
        adapter.load_resources(bundle, root / "units" / "ingest")


def test_a_project_with_no_units_moves_out_of_the_project_root_without_recreations(tmp_path: Path) -> None:
    root = write_project(tmp_path, TWO_UNITS)
    settings = load_settings(root)
    assembly = build_resources(root)
    result = migrate.plan(migrate.project_before(assembly), assembly, settings.units, settings.adopt)
    assert {m.source for m in result.moves} == {migrate.PROJECT_UNIT}
    assert {m.destination for m in result.moves} == {"ingest", "serve"}
    assert result.recreations == ()
    unbinds = [s for s in result.steps if s.action == migrate.UNBIND]
    assert unbinds
    assert {(s.unit, s.root) for s in unbinds} == {(migrate.PROJECT_UNIT, ".")}
    assert [s.action for s in result.steps] == [migrate.UNBIND] * len(unbinds) + [migrate.BIND] * len(unbinds)
    assert migrate.PROJECT_UNIT not in result.deploy
    assert "the project-root bundle is retired" in result.text()


def test_the_project_root_loader_refuses_unless_a_migration_lists_what_it_unbinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, TWO_UNITS)
    seen: list[ResourceSet] = []
    monkeypatch.setattr(adapter, "_require", lambda: None)
    monkeypatch.setattr(adapter, "to_resources", lambda resources, project: seen.append(resources))  # noqa: ARG005
    bundle = cast("Any", SimpleNamespace(target=None))
    monkeypatch.delenv(adapter.UNIT_KEEP_ENV, raising=False)
    with pytest.raises(ValidationError, match="deploy from a unit's bundle root"):
        adapter.load_resources(bundle, root)
    monkeypatch.setenv(adapter.UNIT_KEEP_ENV, json.dumps(["jobs.report", "schemas.main_sales"]))
    adapter.load_resources(bundle, root)
    assert [{j.key for j in resources.jobs} for resources in seen] == [{"report"}]
    assert {s.key for s in seen[0].schemas if s.managed} == {"main_sales"}
