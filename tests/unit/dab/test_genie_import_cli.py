"""``bricksmith bundle genie-import``: preview by default, ``--apply`` writes the file, ``--file`` stays offline."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import build_resources
from bricksmith.dab import genie_import as importer
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

BODY: dict[str, Any] = {
    "version": 2,
    "data_sources": {"tables": [{"identifier": "shop.sales.orders"}]},
    "instructions": {
        "sql_snippets": {"measures": [{"id": "0" * 31 + "1", "alias": "revenue", "sql": ["SUM(amount)"]}]}
    },
}
RESPONSE: dict[str, Any] = {
    "title": "Shop sales",
    "warehouse_id": "0123456789abcdef",
    "serialized_space": json.dumps(BODY),
}


class FakeReader:
    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.reads: list[str] = []

    def read(self, space_id: str) -> dict[str, Any]:
        self.reads.append(space_id)
        return self.document


def command(*args: str) -> int:
    return main(["--env", "free", "--profile", "p", "bundle", "genie-import", *args])


def saved(tmp_path: Path, document: dict[str, Any]) -> str:
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


def output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def test_preview_prints_the_declaration_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / "project"
    project.mkdir()
    assert command("--file", saved(tmp_path, RESPONSE), "--project", str(project), "--json") == 0
    payload = output(capsys)
    assert payload["applied"] is False
    assert payload["output"] == "genie/shop_sales.py"
    assert "SqlMeasure(" in payload["source"]
    assert not (project / "genie").exists()


def test_apply_writes_a_file_that_deploys_the_same_body(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "bricksmith.toml").write_text('[bundle]\ngenie_spaces = ["genie/shop_sales.py"]\n', encoding="utf-8")
    assert command("--file", saved(tmp_path, RESPONSE), "--project", str(project), "--apply") == 0
    assert "wrote genie/shop_sales.py" in capsys.readouterr().out
    assembly = build_resources(project)
    assert assembly.ok, [item.text() for item in assembly.errors]
    assert json.loads(assembly.resources.genie_spaces[0].serialized_space) == BODY


def test_apply_never_overwrites(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "genie" / "mine.py"
    target.parent.mkdir()
    target.write_text("KEEP = 1\n", encoding="utf-8")
    args = ("--file", saved(tmp_path, RESPONSE), "--project", str(tmp_path), "--output", "genie/mine.py", "--apply")
    assert command(*args) == 2
    assert "already exists" in capsys.readouterr().err
    assert target.read_text(encoding="utf-8") == "KEEP = 1\n"


def test_an_agent_id_is_read_through_the_reader(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = FakeReader(RESPONSE)
    monkeypatch.setattr(importer, "connect", lambda _context: reader)
    assert command("abc123", "--project", str(tmp_path), "--key", "shop", "--json") == 0
    payload = output(capsys)
    assert reader.reads == ["abc123"]
    assert payload["key"] == "shop"
    assert "space abc123" in payload["source"]


def test_unknown_fields_are_reported_and_a_bad_shape_blocks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    body = {**BODY, "data_sources": {**BODY["data_sources"], "volumes": [{"identifier": "a.b.c"}]}}
    assert command("--file", saved(tmp_path, body), "--project", str(tmp_path), "--key", "s", "--json") == 0
    codes = [item["code"] for item in output(capsys)["findings"]]
    assert codes == ["genie_import_unknown"]
    assert command("--file", saved(tmp_path, {**BODY, "version": 1}), "--project", str(tmp_path), "--json") == 4
    assert output(capsys)["findings"][0]["code"] == "genie_import_shape"


@pytest.mark.parametrize(
    "args",
    [
        (),  # neither an agent nor --file
        ("abc", "--file", "x.json"),  # both
        ("--file", "missing.json"),
        ("--file", "{file}", "--output", "../outside.py"),
        ("--file", "{file}", "--output", "genie/notes.txt"),
    ],
)
def test_usage_errors(tmp_path: Path, args: tuple[str, ...]) -> None:
    path = saved(tmp_path, RESPONSE)
    resolved = [item.replace("{file}", path) for item in args]
    assert command(*resolved, "--project", str(tmp_path)) == 2


def test_reading_an_agent_needs_an_explicit_profile() -> None:
    class Context:
        profile = None

    with pytest.raises(ConfigError):
        importer.connect(Context())  # type: ignore[arg-type]


def test_sdk_reader_asks_for_the_serialized_space() -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []

    class Api:
        def do(self, method: str, path: str, query: dict[str, str]) -> dict[str, Any]:
            calls.append((method, path, query))
            return RESPONSE

    class Client:
        api_client = Api()

    assert importer.SdkAgentReader(Client()).read("abc") == RESPONSE
    assert calls == [("GET", "/api/2.0/genie/spaces/abc", {"include_serialized_space": "true"})]
