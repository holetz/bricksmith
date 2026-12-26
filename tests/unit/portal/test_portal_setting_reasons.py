"""The reason of a wrong setting names the key and the form it expects, and never repeats the value."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError
from bricksmith.portal import tomledit
from bricksmith.portal.config import from_data, load, wrong_profile
from bricksmith.portal.panel import PortalContext, WrongSetting
from bricksmith.portal.registry import Registry

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.portal.config import PortalConfig

SECRET = "hunter2-invented"  # noqa: S105 - an invented value
ADDRESS = f"https://someone:{SECRET}@tracker.example/x"
EVIDENCE = {"id": "e1", "dimension": "on-time", "kind": "check", "ref": "r"}
PLAN = {"dimensions": ["on-time"]}
DUE = {"period": "2026-09", "milestone": "done", "deadline": "2026-10-05"}
SEMANTIC = {
    "provider": "powerbi", "workspace_id": "w", "models": ["m"], "tenant_id": "t", "client_id": "c",
    "client_secret_env": "X",
}  # fmt: skip


def _twice(row: dict[str, Any], **change: str) -> list[dict[str, Any]]:
    return [{**row, **change}, {**row, **change}]


CASES: list[tuple[str, str, dict[str, Any], str]] = [
    ("stability", "monitoring", {"scope": ADDRESS}, "[portal.monitoring] scope must be catalog.schema"),
    ("stability", "monitoring", {"scope": [ADDRESS]}, "scope must be a non-empty string"),
    ("stability", "monitoring", {"stability_prefix": ADDRESS}, "stability_prefix must be letters"),
    ("model-monitoring", "monitoring", {"model_prefix": ADDRESS}, "model_prefix must be letters"),
    ("model-monitoring", "monitoring", {"settings_table": ADDRESS}, "settings_table must be catalog.schema.table"),
    ("stability", "monitoring", {"job": [ADDRESS]}, "job must be a non-empty string"),
    ("stability", "monitoring", {"serving": ADDRESS}, "serving must be true or false"),
    ("models", "models", {"scopes": [SECRET]}, "[portal.models] scopes must be a list of catalog.schema names"),
    ("models", "models", {"scopes": ADDRESS}, "[portal.models] scopes must be a list of catalog.schema names"),
    ("genie", "genie", {"triage_path": [ADDRESS]}, "[portal.genie] triage_path must be a non-empty string"),
    ("genie", "genie", {"provider": SECRET}, "[portal.genie] provider must name a configured AI provider"),
    ("genie", "genie", {"limit": ADDRESS}, "[portal.genie] limit must be an integer"),
    ("bi", "bi", {"dashboards": ADDRESS}, "[portal.bi] dashboards must be a list"),
    ("bi", "bi", {"stale_hours": ADDRESS}, "[portal.bi] stale_hours must be a positive number"),
    ("bi", "bi", {"semantic": {**SEMANTIC, "provider": SECRET}}, "[portal.bi.semantic] provider must be one of"),
    ("quality", "quality", {**PLAN, "ledger": f"../{SECRET}"}, "ledger must be a file inside the project"),
    ("quality", "quality", {**PLAN, "revisions": f"../{SECRET}"}, "revisions must be a file inside the project"),
    ("quality", "quality", {**PLAN, "milestones": f"../{SECRET}"}, "milestones must be a file inside the project"),
    ("quality", "quality", {**PLAN, "deadlines": {"sales": ADDRESS}}, "deadline of sales must be a YYYY-MM-DD date"),
    ("quality", "quality", {**PLAN, "evidence": [{**EVIDENCE, "dimension": SECRET}]}, "evidence #1 names an undecl"),
    ("quality", "quality", {"dimensions": [SECRET], "evidence": [EVIDENCE]}, "evidence #1 names an undecl"),
    ("quality", "quality", {**PLAN, "evidence": [{**EVIDENCE, "kind": SECRET}]}, "evidence #1 kind must be one of"),
    ("quality", "quality", {**PLAN, "evidence": _twice(EVIDENCE, id=SECRET)}, "repeated: evidence #1, #2"),
    ("quality", "quality", {**PLAN, "deliveries": [{**DUE, "deadline": ADDRESS}]}, "delivery #1 deadline must be"),
    ("quality", "quality", {**PLAN, "deliveries": _twice(DUE, period=SECRET)}, "period and milestone: delivery #1, #2"),
]  # fmt: skip


def _config(table: str, values: dict[str, Any]) -> PortalConfig:
    return from_data({"portal": {"profile": "p", "warehouse": "w", table: values}})


@pytest.mark.parametrize(
    ("panel_id", "table", "values", "said"), CASES, ids=[f"{c[1]}-{n}" for n, c in enumerate(CASES)]
)
def test_a_wrong_value_is_told_by_its_key(
    tmp_path: Path, panel_id: str, table: str, values: dict[str, Any], said: str
) -> None:
    registry = Registry.load(plugins=[], enabled=[panel_id])
    ctx = PortalContext(tmp_path, _config(table, values))
    [panel] = registry.panels
    reason = panel.available(ctx)
    assert isinstance(reason, WrongSetting)
    assert said in reason
    answers = json.dumps([registry.panels_payload(ctx), registry.inbox(ctx), registry.aggregate(ctx)])
    assert said in answers
    assert SECRET not in answers


def test_a_path_of_the_wrong_kind_is_told_by_its_key(tmp_path: Path) -> None:
    (tmp_path / SECRET).mkdir()
    [panel] = Registry.load(plugins=[], enabled=["genie"]).panels
    reason = panel.available(PortalContext(tmp_path, _config("genie", {"triage_path": str(tmp_path / SECRET)})))
    assert reason == "[portal.genie] triage_path must be a file, and it names a folder"


def test_a_profile_this_machine_does_not_have_and_a_file_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = tmp_path / f"{SECRET}.cfg"
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(found))
    config = from_data({"portal": {"profile": SECRET}})
    found.write_text("[other]\n", encoding="utf-8")
    unknown = wrong_profile(config)
    assert unknown is not None
    assert "[portal] profile must name a profile of this machine" in unknown
    found.write_text("no section\n", encoding="utf-8")
    unread = wrong_profile(config)
    assert unread is not None
    assert "could not be read" in unread
    assert SECRET not in unknown + unread
    found.write_text(f"[{SECRET}]\n", encoding="utf-8")
    assert wrong_profile(config) is None


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (f'[portal.brand]\nlogo = "{SECRET}"', "logo is not an .svg or .png file"),
        (f'[portal.brand]\nlogo = "{SECRET}.svg"', "logo is not a file of the project"),
        (f'[portal.brand]\nlogo = "../{SECRET}.svg"', "logo is outside the project"),
        (f'[portal.brand]\naccent = "{SECRET}"', "accent must be a colour"),
        (f'[portal]\nrefresh_seconds = "{SECRET}"', "refresh_seconds must be an integer"),
        (f'[portal]\nprofile = "{SECRET}', "Illegal character"),
    ],
)  # fmt: skip
def test_the_start_of_the_portal_repeats_no_value(tmp_path: Path, text: str, said: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(text + "\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load(tmp_path)
    assert said in caught.value.message
    assert SECRET not in caught.value.message


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (f'[ai]\ndefault = "{SECRET}"', "[ai] default must name a configured provider"),
        (f'[ai.providers.a]\nkind = "{SECRET}"', "[ai.providers.a] kind must be one of"),
        (f'[ai.providers.a]\nkind = "openai"\ntimeout = "{SECRET}"', "timeout has the wrong type"),
    ],
)
def test_a_save_repeats_no_value_of_the_file(text: str, said: str) -> None:
    with pytest.raises(ConfigError) as caught:
        tomledit.validate(text + "\n")
    assert said in caught.value.message
    assert SECRET not in caught.value.message


@pytest.mark.parametrize(
    ("row", "said"),
    [
        (f'table = "a.b.c"\nmin_rows = "{SECRET}"', "entry #1: it has a value of the wrong type"),
        (f'slice = "{SECRET}"', "entry #1: it needs table"),
    ],
)
def test_the_costs_panel_names_the_entry_and_not_its_values(tmp_path: Path, row: str, said: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(f"[[ops.inputs]]\n{row}\n", encoding="utf-8")
    [panel] = Registry.load(plugins=[], enabled=["costs"]).panels
    reason = panel.available(PortalContext(tmp_path, from_data({})))
    assert isinstance(reason, WrongSetting)
    assert said in reason
    assert SECRET not in reason
