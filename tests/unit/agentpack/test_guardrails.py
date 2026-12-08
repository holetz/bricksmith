"""The guardrail inventory: a hook with no mapped CLI refusal fails, and each mapped refusal holds with no hook."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith import protection
from bricksmith.agentpack.guardrails import INVENTORY, Guardrail, check_guardrails, find_hooks, payload_roots
from bricksmith.cli.main import main
from tests.unit.protection.test_compute_policy import CLUSTERED, deploy_ready

if TYPE_CHECKING:
    import pytest

REPO = Path(__file__).resolve().parents[3]


def test_the_shipped_payload_maps_every_hook_and_every_entry_holds() -> None:
    assert check_guardrails(payload_roots(REPO), repo=REPO) == []


def _payload(root: Path) -> Path:
    (root / "template" / ".githooks").mkdir(parents=True)
    (root / "template" / ".githooks" / "block-large-reads.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / "template" / ".claude").mkdir()
    settings = {
        "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "python .claude/hooks/compute-policy.py"}]}]}
    }
    (root / "template" / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (root / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - id: registry-override\n", "utf-8"
    )
    return root


def test_the_scan_finds_each_declaration_shape(tmp_path: Path) -> None:
    found = find_hooks(_payload(tmp_path))
    assert found == {
        "block-large-reads": "template/.githooks/block-large-reads.sh",
        "compute-policy": "template/.claude/settings.json",
        "registry-override": ".pre-commit-config.yaml",
    }


def test_a_hook_without_a_mapped_refusal_fails(tmp_path: Path) -> None:
    findings = check_guardrails([_payload(tmp_path)])
    assert [(f.code, f.path) for f in findings] == [("GR001", "template/.githooks/block-large-reads.sh")]


def test_a_refusal_that_is_not_a_command_or_has_no_proof_fails() -> None:
    broken = (
        Guardrail("a", "bricksmith nothing here --json", 4, "tests/unit/agentpack/test_guardrails.py::test_absent"),
        Guardrail("b", INVENTORY[0].refusal, 4, "tests/unit/agentpack/missing.py::test_x"),
    )
    codes = [(f.code, f.path) for f in check_guardrails([], repo=REPO, inventory=broken)]
    assert codes == [("GR002", "a"), ("GR003", "a"), ("GR003", "b")]


def test_compute_policy_refuses_without_a_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved, fake = deploy_ready(tmp_path, monkeypatch, CLUSTERED)
    capsys.readouterr()
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "laptop")
    code = main(["--profile", "p", "--target", "prod", "bundle", "apply", str(saved), "--apply", "--json"])
    assert code == INVENTORY[0].exit_code
    assert "compute_not_allowed" in capsys.readouterr().err
    assert all(call[:2] != ["bundle", "deploy"] for call in fake.calls)


REGISTRY = textwrap.dedent(
    """
    version = 1
    [[columns]]
    name = "order_id"
    type = "bigint"
    description = "Order key."
    [tables."main.sales.orders"]
    grain = ["order_id"]
    [tables."main.sales.orders".columns.order_id]
    """
)
TASK = textwrap.dedent(
    """
    from bricksmith.tasks import OverwriteTable

    class Orders(OverwriteTable):
        schema = {"order_id": "string"}

        def build(self, ctx):
            return None
    """
)


def test_registry_check_refuses_an_override_without_a_hook(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    (tmp_path / "registry").mkdir()
    (tmp_path / "registry" / "columns.toml").write_text(REGISTRY, encoding="utf-8")
    task = tmp_path / "catalogs/main/sales/orders.py"
    task.parent.mkdir(parents=True)
    task.write_text(TASK, encoding="utf-8")
    argv = [
        "registry", "check", "--json", "--registry", str(tmp_path / "registry/columns.toml"),
        "--baseline", str(tmp_path / "b.json"), "--project", str(tmp_path), "--today", "2027-01-01",
    ]  # fmt: skip
    assert main(argv) == INVENTORY[1].exit_code
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert any("type_mismatch" in finding["id"] for finding in payload["findings"])
