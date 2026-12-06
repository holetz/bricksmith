"""The reference codemod over a synthetic fixture repository."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.evolution.codemod import apply_codemod, plan_codemod, rewrite_text
from bricksmith.evolution.relocate import parse_relocation_map

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

RELOCATION = parse_relocation_map(
    {"moves": {"lake.sales.orders": "lake.sales.orders_v2", "lake.raw.items": "lake.core.items"}}
)


def fixture_repo(root: Path) -> dict[str, str]:
    files = {
        "src/job.py": 'SOURCE = "lake.sales.orders"\nOTHER = "lake.sales.orders_history"\n',
        "sql/load.sql": "SELECT * FROM `lake`.`raw`.`items` JOIN LAKE.SALES.ORDERS o ON o.id = 1\r\n",
        "conf/tables.toml": 'items = "lake.raw.items"\nkept = "lake.archive.items"\nlonger = "x.lake.raw.items"\n',
        "docs/notes.md": "Reads lake.sales.orders.\n",
        "notes.txt": "lake.sales.orders is not scanned (not included)\n",
        ".venv/lib/mod.py": 'T = "lake.sales.orders"\n',
        "node_modules/pkg/index.json": '{"t": "lake.sales.orders"}\n',
    }
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    (root / "data.json").write_bytes(b"\xff\xfe lake.sales.orders")
    return files


def test_rewrite_text_handles_plain_quoted_and_cased_names_only_as_whole_names() -> None:
    text, count = rewrite_text(
        "lake.sales.orders `lake`.`raw`.`items` Lake.Sales.Orders lake.sales.orders_v1 a.lake.sales.orders "
        "lake.sales.orders.id",
        RELOCATION,
    )
    assert count == 4
    assert text == (
        "lake.sales.orders_v2 `lake`.`core`.`items` lake.sales.orders_v2 lake.sales.orders_v1 a.lake.sales.orders "
        "lake.sales.orders_v2.id"
    )


def test_preview_lists_edits_and_writes_nothing(tmp_path: Path) -> None:
    files = fixture_repo(tmp_path)
    plan = plan_codemod(tmp_path, RELOCATION)
    assert plan.to_dict() == {
        "root": str(tmp_path),
        "references": 5,
        "files": [
            {"path": "conf/tables.toml", "references": 1},
            {"path": "docs/notes.md", "references": 1},
            {"path": "sql/load.sql", "references": 2},
            {"path": "src/job.py", "references": 1},
        ],
    }
    text = plan.to_text()
    assert '+SOURCE = "lake.sales.orders_v2"' in text
    assert text.endswith("5 reference(s) in 4 file(s)")
    for relative, original in files.items():
        assert (tmp_path / relative).read_bytes().decode("utf-8") == original


def test_apply_writes_the_edits_and_keeps_line_endings(tmp_path: Path) -> None:
    files = fixture_repo(tmp_path)
    written = apply_codemod(plan_codemod(tmp_path, RELOCATION))
    assert written == ("conf/tables.toml", "docs/notes.md", "sql/load.sql", "src/job.py")
    assert (tmp_path / "sql/load.sql").read_bytes() == (
        b"SELECT * FROM `lake`.`core`.`items` JOIN lake.sales.orders_v2 o ON o.id = 1\r\n"
    )
    assert (tmp_path / "src/job.py").read_text("utf-8") == (
        'SOURCE = "lake.sales.orders_v2"\nOTHER = "lake.sales.orders_history"\n'
    )
    assert (tmp_path / "conf/tables.toml").read_text("utf-8") == (
        'items = "lake.core.items"\nkept = "lake.archive.items"\nlonger = "x.lake.raw.items"\n'
    )
    for skipped in ("notes.txt", ".venv/lib/mod.py", "node_modules/pkg/index.json"):
        assert (tmp_path / skipped).read_text("utf-8") == files[skipped]
    assert plan_codemod(tmp_path, RELOCATION).edits == ()


def test_include_patterns_narrow_the_scan(tmp_path: Path) -> None:
    fixture_repo(tmp_path)
    plan = plan_codemod(tmp_path, RELOCATION, include=("*.txt",))
    assert [e.relative for e in plan.edits] == ["notes.txt"]


def test_codemod_command_previews_then_writes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from bricksmith.cli.main import main  # noqa: PLC0415

    repo = tmp_path / "repo"
    files = fixture_repo(repo)
    moves = tmp_path / "moves.json"
    moves.write_text('{"moves": {"lake.sales.orders": "lake.sales.orders_v2"}}', "utf-8")
    assert main(["schema", "codemod", str(moves), "--root", str(repo), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["references"] == 3
    assert payload["written"] == []
    assert (repo / "src/job.py").read_text("utf-8") == files["src/job.py"]
    assert main(["schema", "codemod", str(moves), "--root", str(repo), "--include", "*.py", "--apply"]) == 0
    assert "written" in capsys.readouterr().out
    assert "orders_v2" in (repo / "src/job.py").read_text("utf-8")
    assert (repo / "docs/notes.md").read_text("utf-8") == files["docs/notes.md"]
