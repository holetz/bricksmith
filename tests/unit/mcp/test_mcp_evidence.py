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


def _outside_evidence(tmp_path: Path) -> tuple[Path, Path]:
    """An evidence directory with a sibling JSON file and a sibling folder of JSON files outside it."""
    root = tmp_path / "ev"
    inside = root / "evidence"
    inside.mkdir(parents=True)
    (root / "outside.json").write_text("{}", encoding="utf-8")
    other = root / "other"
    other.mkdir()
    (other / "secret.json").write_text("{}", encoding="utf-8")
    return inside, other


def test_a_dots_only_contract_never_leaves_the_evidence_directory(tmp_path: Path) -> None:
    inside, _ = _outside_evidence(tmp_path)
    store_evidence(evidence("sales", "passed"), inside)
    for name in ("..", ".", "...", "../other", "..\\other"):
        result = call(inside, {"contract": name})
        assert result["isError"] is True, name
        assert "no stored evidence" in result["content"][0]["text"]
        assert "outside" not in json.dumps(result)


def test_a_symlink_leaving_the_evidence_directory_is_refused_and_skipped(tmp_path: Path) -> None:
    inside, other = _outside_evidence(tmp_path)
    path = store_evidence(evidence("sales", "passed"), inside)
    (inside / "linked").symlink_to(other, target_is_directory=True)
    (path.parent / "escape.json").symlink_to(tmp_path / "ev" / "outside.json")
    assert call(inside, {"contract": "linked"})["isError"] is True
    listing = call(inside, {})["structuredContent"]["contracts"]
    assert [c["contract"] for c in listing] == ["sales"]
    history = call(inside, {"contract": "sales"})["structuredContent"]
    assert history["files"] == 1
    assert [e["fingerprint"] for e in history["evidence"]] == [path.stem]


def test_a_symlink_staying_inside_the_evidence_directory_still_reads(tmp_path: Path) -> None:
    inside, _ = _outside_evidence(tmp_path)
    store_evidence(evidence("sales", "passed"), inside)
    (inside / "alias").symlink_to(inside / "sales", target_is_directory=True)
    assert call(inside, {"contract": "alias"})["structuredContent"]["files"] == 1


def test_a_copied_entry_under_another_name_or_contract_is_invalid(tmp_path: Path) -> None:
    path = store_evidence(evidence("orders", "passed"), tmp_path)
    (tmp_path / "revenue").mkdir()
    (tmp_path / "revenue" / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    renamed = path.parent / "anything.json"
    renamed.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    other = call(tmp_path, {"contract": "revenue"})["structuredContent"]["evidence"]
    assert [(e["valid"], e["passed"]) for e in other] == [(False, False)]
    assert "contract folder" in other[0]["error"]
    found = {e["fingerprint"]: e for e in call(tmp_path, {"contract": "orders"})["structuredContent"]["evidence"]}
    assert (found["anything"]["valid"], found["anything"]["passed"]) == (False, False)
    assert "fingerprint" in found["anything"]["error"]
    assert found[path.stem]["valid"] is True
