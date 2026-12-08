"""The evidence lookup over a real stored numbers-evidence directory: latest per contract, history, tampering."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

from bricksmith.mcp.evidence import evidence_tools
from bricksmith.mcp.server import Server
from bricksmith.quality.numbers import MeasureEvidence, NumbersEvidence, store_evidence
from bricksmith.quality.plan import Tolerance

if TYPE_CHECKING:
    from pathlib import Path

PINS = {"published": {"lake.a": 1}, "check": {"lake.b": 2}}


def evidence(contract: str, status: str, fingerprint_seed: str = "x") -> NumbersEvidence:
    measure = MeasureEvidence("revenue", status, fingerprint_seed, Tolerance(), PINS)
    return NumbersEvidence(contract, "contract-fp", (measure,))


def call(directory: Path | None, arguments: dict[str, Any]) -> dict[str, Any]:
    server = Server(evidence_tools(directory))
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "evidence_lookup", "arguments": arguments}})  # fmt: skip
    assert reply is not None
    return reply["result"]


def test_the_latest_evidence_of_every_contract_is_listed(tmp_path: Path) -> None:
    old = store_evidence(evidence("sales", "failed", "old"), tmp_path)
    store_evidence(evidence("sales", "passed", "new"), tmp_path)
    store_evidence(evidence("stock", "passed"), tmp_path)
    os.utime(old, (1, 1))
    data = call(tmp_path, {})["structuredContent"]
    by_name = {c["contract"]: c for c in data["contracts"]}
    assert sorted(by_name) == ["sales", "stock"]
    assert by_name["sales"]["files"] == 2
    assert by_name["sales"]["latest"]["passed"] is True
    assert by_name["sales"]["latest"]["measures"] == [{"name": "revenue", "status": "passed", "reason": "new"}]


def test_one_contracts_history_comes_newest_first_with_a_limit(tmp_path: Path) -> None:
    old = store_evidence(evidence("sales", "failed", "old"), tmp_path)
    new = store_evidence(evidence("sales", "passed", "new"), tmp_path)
    os.utime(old, (1, 1))
    data = call(tmp_path, {"contract": "sales"})["structuredContent"]
    assert [e["fingerprint"] for e in data["evidence"]] == [new.stem, old.stem]
    assert [e["passed"] for e in data["evidence"]] == [True, False]
    assert len(call(tmp_path, {"contract": "sales", "limit": 1})["structuredContent"]["evidence"]) == 1


def test_a_tampered_file_is_invalid_and_never_a_pass(tmp_path: Path) -> None:
    path = store_evidence(evidence("sales", "passed"), tmp_path)
    body = json.loads(path.read_text(encoding="utf-8"))
    body["measures"][0]["status"] = "failed"
    path.write_text(json.dumps(body), encoding="utf-8")
    (path.parent / "junk.json").write_text("not json", encoding="utf-8")
    found = call(tmp_path, {"contract": "sales"})["structuredContent"]["evidence"]
    assert {e["valid"] for e in found} == {False}
    assert {e["passed"] for e in found} == {False}
    assert any("fingerprint" in e["error"] for e in found)


def test_a_missing_directory_or_contract_is_an_error_result(tmp_path: Path) -> None:
    assert "--evidence-dir" in call(None, {})["content"][0]["text"]
    assert "--evidence-dir" in call(tmp_path / "nope", {})["content"][0]["text"]
    assert "no stored evidence" in call(tmp_path, {"contract": "sales"})["content"][0]["text"]
    assert "no stored evidence" in call(tmp_path, {"contract": "../etc"})["content"][0]["text"]
    store_evidence(evidence("sales", "passed"), tmp_path)
    assert call(tmp_path, {"contract": "sales", "limit": 99})["isError"] is True
