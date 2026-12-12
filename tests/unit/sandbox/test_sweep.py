"""The sandbox sweep over a fake catalog listing: scope, decisions, preview and ``--apply``."""

# ruff: noqa: PT018, EM101 - dense assertions and compact fakes in synthetic tests

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import ConfigError
from bricksmith.sandbox import cli as sandbox_cli
from bricksmith.sandbox.sweep import DROP, KEEP, SandboxObject, WorkspaceLister, sweep
from bricksmith.sandbox.tag import SandboxTag

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

TODAY = date(2026, 3, 10)
OLD = datetime(2026, 1, 1, tzinfo=UTC)
RECENT = datetime(2026, 3, 1, tzinfo=UTC)
CTX = ExecutionContext(environment="test", bundle_target="dev", naming={"user": "ana"})


def tagged(expires: date) -> dict[str, str]:
    return SandboxTag("ana", "fx", expires).properties()


class FakeLister:
    def __init__(self, schemas: dict[str, list[SandboxObject]]) -> None:
        self.schemas = schemas
        self.listed: list[str] = []
        self.dropped: list[str] = []

    def objects(self, catalog: str, schema: str) -> Sequence[SandboxObject] | None:
        self.listed.append(f"{catalog}.{schema}")
        return self.schemas.get(f"{catalog}.{schema}")

    def drop(self, full_name: str) -> None:
        self.dropped.append(full_name)


def project(root: Path, targets: str = '[targets.dev]\nschema_prefix = "dev_{user}_"\n\n[targets.prod]\n') -> Path:
    for folder in ("main/sales", "main/finance", "main/_shared", "lake/raw"):
        (root / "catalogs" / folder).mkdir(parents=True)
    body = '[sandbox]\ntarget = "dev"\nttl_days = 7\nuntagged_days = 30\n\n' + targets
    (root / "bricksmith.toml").write_text(body, encoding="utf-8")
    return root


def listing() -> FakeLister:
    return FakeLister(
        {
            "main.dev_ana_sales": [
                SandboxObject("main.dev_ana_sales.expired", "managed", tagged(date(2026, 3, 9)), RECENT),
                SandboxObject("main.dev_ana_sales.live", "managed", tagged(date(2026, 3, 10)), OLD),
                SandboxObject("main.dev_ana_sales.stale", "view", {}, OLD),
                SandboxObject("main.dev_ana_sales.fresh", "managed", {}, RECENT),
                SandboxObject("main.dev_ana_sales.ageless", "managed", {}, None),
                SandboxObject("main.dev_ana_sales.badtag", "managed", {"bricksmith.sandbox.owner": "ana"}, OLD),
                SandboxObject("main.sales.stray", "managed", {}, OLD),
            ],
            "lake.dev_ana_raw": [],
        }
    )


def test_preview_lists_the_candidates_and_drops_nothing(tmp_path: Path) -> None:
    lister = listing()
    report = sweep(project(tmp_path), CTX, lister, today=TODAY)
    assert report.schemas == ("lake.dev_ana_raw", "main.dev_ana_finance", "main.dev_ana_sales")
    assert sorted(lister.listed) == list(report.schemas)
    assert report.absent == ("main.dev_ana_finance",)
    actions = {d.full_name.rsplit(".", 1)[1]: (d.action, d.reason) for d in report.decisions}
    assert actions["expired"] == (DROP, "expired")
    assert actions["stale"] == (DROP, "untagged")
    assert actions["badtag"] == (DROP, "untagged")
    assert actions["live"][0] == KEEP and actions["fresh"][0] == KEEP and actions["ageless"][0] == KEEP
    assert "stray" not in actions  # an object outside the listed schema is never decided
    assert lister.dropped == [] and not report.applied and report.dropped == ()


def test_apply_drops_exactly_the_candidates(tmp_path: Path) -> None:
    lister = listing()
    report = sweep(project(tmp_path), CTX, lister, today=TODAY, apply=True)
    expected = ["main.dev_ana_sales.badtag", "main.dev_ana_sales.expired", "main.dev_ana_sales.stale"]
    assert lister.dropped == expected and list(report.dropped) == expected and report.applied


def test_physical_names_compare_case_insensitively(tmp_path: Path) -> None:
    root = project(tmp_path, '[targets.dev]\nschema_prefix = "Dev_{user}_"\n\n[targets.prod]\n')
    stale = SandboxObject("main.dev_ana_sales.stale", "view", {}, OLD)  # Unity Catalog lists names lowercase
    lister = FakeLister({"main.Dev_ana_sales": [stale]})
    report = sweep(root, CTX, lister, today=TODAY, apply=True)
    assert [d.full_name for d in report.decisions] == ["main.dev_ana_sales.stale"]
    assert lister.dropped == ["main.dev_ana_sales.stale"]


def test_a_case_only_collision_with_another_naming_is_refused(tmp_path: Path) -> None:
    targets = '[targets.dev]\nschema_prefix = "X_"\n\n[targets.prod]\nschema_prefix = "x_"\n'
    with pytest.raises(ConfigError, match="also uses"):
        sweep(project(tmp_path, targets), CTX, listing(), today=TODAY)


def test_a_failing_drop_keeps_the_record_of_the_others(tmp_path: Path) -> None:
    class Flaky(FakeLister):
        def drop(self, full_name: str) -> None:
            if full_name.endswith(".expired"):
                raise RuntimeError("denied")
            super().drop(full_name)

    lister = Flaky(listing().schemas)
    report = sweep(project(tmp_path), CTX, lister, today=TODAY, apply=True)
    assert list(report.dropped) == ["main.dev_ana_sales.badtag", "main.dev_ana_sales.stale"]
    assert report.failed == (("main.dev_ana_sales.expired", "RuntimeError: denied"),)
    assert report.to_dict()["failed"] == [{"name": "main.dev_ana_sales.expired", "error": "RuntimeError: denied"}]


@pytest.mark.parametrize(
    ("targets", "shared"),
    [
        ("[targets.dev]\n\n[targets.prod]\n", "no target"),
        ('[targets.dev]\nschema_prefix = "x_"\n\n[targets.prod]\nschema_prefix = "x_"\n', "target 'prod'"),
        ('[targets.dev]\n[targets.dev.mappings.schemas]\nsales = "gold"\n\n[mappings.schemas]\nsales = "gold"\n', "no"),
    ],
)
def test_a_sandbox_schema_shared_with_another_naming_is_refused_before_listing(
    tmp_path: Path, targets: str, shared: str
) -> None:
    lister = listing()
    with pytest.raises(ConfigError, match=shared):
        sweep(project(tmp_path, targets), CTX, lister, today=TODAY, apply=True)
    assert lister.listed == [] and lister.dropped == []


def test_a_project_without_a_sandbox_is_refused(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"no \[sandbox\]"):
        sweep(tmp_path, CTX, listing(), today=TODAY)


@dataclass
class Info:
    full_name: str
    table_type: Any
    properties: dict[str, str] | None
    updated_at: int | None
    created_at: int | None


@dataclass
class Kind:
    value: str


class NotFound(Exception):  # noqa: N818 - mirrors the SDK error name
    pass


class Tables:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def list(self, *, catalog_name: str, schema_name: str) -> list[Info]:
        if schema_name == "gone":
            raise NotFound(schema_name)
        if schema_name == "broken":
            raise RuntimeError("PERMISSION_DENIED")
        stamp = int(OLD.timestamp() * 1000)
        return [
            Info(f"{catalog_name}.{schema_name}.t", Kind("MANAGED"), {"a": "b"}, stamp, None),
            Info(f"{catalog_name}.{schema_name}.v", Kind("VIEW"), None, None, stamp),
            Info(f"{catalog_name}.{schema_name}.u", None, None, None, None),
        ]

    def delete(self, full_name: str) -> None:
        self.deleted.append(full_name)


class Client:
    def __init__(self) -> None:
        self.tables = Tables()


def test_the_workspace_lister_maps_the_tables_api() -> None:
    client = Client()
    lister = WorkspaceLister(client)
    found = lister.objects("main", "dev_sales") or []
    assert [(o.full_name, o.kind, o.properties, o.changed) for o in found] == [
        ("main.dev_sales.t", "managed", {"a": "b"}, OLD),
        ("main.dev_sales.v", "view", {}, OLD),
        ("main.dev_sales.u", "", {}, None),
    ]
    assert lister.objects("main", "gone") is None
    with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
        lister.objects("main", "broken")
    lister.drop("main.dev_sales.t")
    assert client.tables.deleted == ["main.dev_sales.t"]


def test_the_cli_previews_by_default_and_applies_on_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    lister = listing()
    monkeypatch.setattr(sandbox_cli, "_lister", lambda _execution: lister)
    monkeypatch.setenv("BRICKSMITH_USER", "ana")
    args = ["sandbox", "sweep", "--project", str(root), "--target", "dev", "--today", "2026-03-10"]
    assert main([*args, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [c["name"] for c in payload["candidates"]] == [
        "main.dev_ana_sales.badtag", "main.dev_ana_sales.expired", "main.dev_ana_sales.stale",
    ]  # fmt: skip
    assert payload["applied"] is False and payload["dropped"] == [] and lister.dropped == []
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "would drop" in text and "rerun with --apply" in text and "absent schema main.dev_ana_finance" in text
    assert main([*args, "--apply"]) == 0
    assert "dropped" in capsys.readouterr().out and len(lister.dropped) == 3
