"""``lint_pack``: one synthetic pack per rule, checked against the real command parser."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.agentpack import lint_pack
from bricksmith.cli.main import build_parser
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

ROUTER = """---
name: {name}
description: Use when checking the synthetic registry.
---

# {name}

| Flow | File | Picked when |
| --- | --- | --- |
| check | [flows/check.md](flows/check.md) | a registry check is asked |
"""

STEP = """## {n}. Check the registry

Run the offline registry check.

```bash
{command}
```

Done when: exit 0.
On exit 4: show the findings.
"""


@pytest.fixture(scope="module")
def parser():  # noqa: ANN201 - the real parser, built once
    return build_parser()


def _skill(root: Path, *commands: str, name: str = "demo-skill", router: str = ROUTER, extra: str = "") -> Path:
    skill = root / name
    (skill / "flows").mkdir(parents=True)
    (skill / "SKILL.md").write_text(router.format(name=name), encoding="utf-8")
    steps = "\n".join(STEP.format(n=n, command=command) for n, command in enumerate(commands, start=1))
    (skill / "flows" / "check.md").write_text(f"# demo: check\n\n{steps}{extra}", encoding="utf-8")
    return skill


def _codes(root: Path, parser) -> list[str]:  # noqa: ANN001
    return [finding.code for finding in lint_pack(root, parser).findings]


def test_clean_pack_exits_ok(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check --registry <registry.toml> --json")
    report = lint_pack(tmp_path, parser)
    assert report.ok
    assert report.exit_code == EXIT_OK
    assert report.files == 2
    assert report.to_dict()["findings"] == []


def test_placeholder_stands_for_a_numeric_argument(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith ops diagnose --run-id <run-id> --json")
    assert lint_pack(tmp_path, parser).ok


def test_one_skill_directory_is_a_root(tmp_path: Path, parser) -> None:  # noqa: ANN001
    skill = _skill(tmp_path, "bricksmith registry check --json")
    assert lint_pack(skill, parser).ok


def test_empty_root_is_a_finding(tmp_path: Path, parser) -> None:  # noqa: ANN001
    assert _codes(tmp_path, parser) == ["AP001"]


def test_frontmatter_name_must_match_directory(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check --json", router=ROUTER.replace("name: {name}", "name: other"))
    assert _codes(tmp_path, parser) == ["AP001"]


def test_missing_frontmatter_and_long_description(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check --json", name="a-skill", router=ROUTER.split("---\n", 2)[2])
    _skill(tmp_path, "bricksmith registry check --json", name="b-skill", router=ROUTER.replace("Use when", "x" * 1100))
    assert _codes(tmp_path, parser) == ["AP001", "AP001"]


def test_flow_table_links_missing_and_unlinked_flows(tmp_path: Path, parser) -> None:  # noqa: ANN001
    skill = _skill(tmp_path, "bricksmith registry check --json")
    (skill / "flows" / "check.md").rename(skill / "flows" / "other.md")
    assert sorted(_codes(tmp_path, parser)) == ["AP002", "AP002"]


def test_router_holds_no_step(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check --json", router=ROUTER + "\n## 1. Do it\n\n```bash\nx\n```\n")
    assert _codes(tmp_path, parser) == ["AP003", "AP003", "AP003"]


def test_step_runs_exactly_one_command(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check --json\nbricksmith registry debt --json")
    assert _codes(tmp_path, parser) == ["AP004"]


def test_flow_without_steps(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path)
    assert _codes(tmp_path, parser) == ["AP004"]


@pytest.mark.parametrize("command", ["bricksmith nosuch check --json", "bricksmith registry nosuch --json", "ls -la"])
def test_unregistered_command(tmp_path: Path, parser, command: str) -> None:  # noqa: ANN001
    _skill(tmp_path, command)
    assert _codes(tmp_path, parser) == ["AP005"]


def test_command_needs_json(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check")
    assert _codes(tmp_path, parser) == ["AP006"]


@pytest.mark.parametrize(
    "command",
    ["bricksmith ops report --json", "bricksmith registry check --nosuch --json", "bricksmith panel check -h"],
)
def test_arguments_must_parse(tmp_path: Path, parser, command: str) -> None:  # noqa: ANN001
    _skill(tmp_path, command)
    assert "AP007" in _codes(tmp_path, parser)


def test_unbalanced_quote_is_a_finding(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry suggest --name 'open --json")
    assert _codes(tmp_path, parser) == ["AP007"]


@pytest.mark.parametrize(
    "command",
    [
        "bricksmith registry check --json | head",
        "bricksmith registry check --json && echo ok",
        "bricksmith registry check --json > out.json",
        "bricksmith registry check --registry $(pwd) --json",
    ],
)
def test_shell_operator_hides_exit(tmp_path: Path, parser, command: str) -> None:  # noqa: ANN001
    _skill(tmp_path, command)
    assert _codes(tmp_path, parser) == ["AP008"]


def test_step_needs_done_when_exit(tmp_path: Path, parser) -> None:  # noqa: ANN001
    skill = _skill(tmp_path, "bricksmith registry check --json")
    flow = skill / "flows" / "check.md"
    flow.write_text(flow.read_text(encoding="utf-8").replace("Done when: exit 0.", "Done when: it looks fine."))
    assert _codes(tmp_path, parser) == ["AP010", "AP009"]


def test_rule_text_in_a_step_or_outside(tmp_path: Path, parser) -> None:  # noqa: ANN001
    skill = _skill(tmp_path, "bricksmith registry check --json")
    flow = skill / "flows" / "check.md"
    text = flow.read_text(encoding="utf-8")
    text = text.replace("Run the offline registry check.", "Run the offline registry check.\nNever skip it.")
    flow.write_text(text.replace("# demo: check\n", "# demo: check\n\nAlways be careful.\n"), encoding="utf-8")
    assert _codes(tmp_path, parser) == ["AP010", "AP010"]


def test_intent_line_budget(tmp_path: Path, parser) -> None:  # noqa: ANN001
    skill = _skill(tmp_path, "bricksmith registry check --json")
    flow = skill / "flows" / "check.md"
    flow.write_text(flow.read_text(encoding="utf-8").replace("Run the offline registry check.", "y" * 201))
    assert _codes(tmp_path, parser) == ["AP010"]


def test_apply_needs_an_earlier_preview(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith bundle apply <plan.json> --apply --json")
    assert _codes(tmp_path, parser) == ["AP011"]
    previewed = tmp_path / "previewed"
    _skill(
        previewed, "bricksmith bundle apply <plan.json> --json", "bricksmith bundle apply <plan.json> --apply --json"
    )
    assert lint_pack(previewed, parser).ok


def test_size_budgets(tmp_path: Path, parser) -> None:  # noqa: ANN001
    _skill(tmp_path, "bricksmith registry check --json", router=ROUTER + "\n" * 40, extra="\n" * 80)
    report = lint_pack(tmp_path, parser)
    assert [f.code for f in report.findings] == ["AP012", "AP012"]
    assert report.exit_code == EXIT_VALIDATION
    assert "2 finding(s)" in report.to_text()
    assert report.findings[1].path == "demo-skill/flows/check.md"
