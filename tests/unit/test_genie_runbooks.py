"""The Genie runbooks stay executable: every numbered step names a ``bricksmith`` command the real parser accepts."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from bricksmith.cli.main import build_parser

pytestmark = pytest.mark.docs

DOCS = Path(__file__).resolve().parents[2] / "docs" / "how-to"
PAGE = DOCS / "genie-runbooks.md"
SECTION = re.compile(r"^## (.+)$", re.MULTILINE)
STEP = re.compile(r"^\d+\. (.+(?:\n(?!\d+\. |\n).+)*)", re.MULTILINE)
COMMAND = re.compile(r"`(bricksmith [^`]+)`")
PLACEHOLDER = re.compile(r"<[^>]+>")
INCIDENTS = (
    "Wrong or slow answers",
    "Warehouse down or saturated",
    "A broken or renamed source",
    "A revoked grant",
    "A bad deploy that needs a rollback",
    "Retire an agent",
)


def runbooks() -> dict[str, str]:
    text = PAGE.read_text(encoding="utf-8")
    heads = list(SECTION.finditer(text))
    return {
        head.group(1): text[head.end() : heads[index + 1].start() if index + 1 < len(heads) else len(text)]
        for index, head in enumerate(heads)
    }


def parses(command: str) -> bool:
    argv = shlex.split(PLACEHOLDER.sub("x", command))[1:]
    try:
        build_parser().parse_args(argv)
    except SystemExit:
        return False
    except Exception:  # noqa: BLE001 - the parser reports a usage error with its own exception type
        return False
    return True


def test_every_incident_type_has_a_runbook() -> None:
    assert set(INCIDENTS) <= set(runbooks())


@pytest.mark.parametrize("incident", INCIDENTS)
def test_every_step_names_a_command_that_exists(incident: str) -> None:
    steps = STEP.findall(runbooks()[incident])
    assert steps, f"{incident} has no numbered step"
    for step in steps:
        commands = COMMAND.findall(step)
        assert commands, f"step without a command in {incident!r}: {step}"
        for command in commands:
            assert parses(command), f"the parser rejects {command!r} in {incident!r}"


def test_the_page_names_every_doctor_code() -> None:
    from bricksmith.dab.genie_doctor import CODES  # noqa: PLC0415 - only this check needs it

    text = PAGE.read_text(encoding="utf-8")
    assert all(f"| {code} |" in text for code in CODES)


def test_the_how_to_index_lists_the_page() -> None:
    assert "](genie-runbooks.md)" in (DOCS / "index.md").read_text(encoding="utf-8")


def test_the_from_tables_and_routine_sections_name_commands_the_parser_accepts() -> None:
    text = runbooks()
    assert "[genie.budgets.sales]" in text["Read the rows from the usage tables"]
    assert "[routines.genie]" in text["One pass over every agent"]
    sections = text["Read the rows from the usage tables"] + text["One pass over every agent"]
    commands = [*COMMAND.findall(sections), *re.findall(r"^(bricksmith .+)$", sections, re.MULTILINE)]
    assert commands
    assert any("--from-tables" in command for command in commands)
    assert all(parses(command) for command in commands), commands


def test_the_spaces_page_points_at_the_budgets_table_and_the_routine() -> None:
    spaces = (DOCS / "genie-spaces.md").read_text(encoding="utf-8")
    assert "[genie.budgets.<agent>]" in spaces
    assert "genie-runbooks.md#read-the-rows-from-the-usage-tables" in spaces
    assert "genie-runbooks.md#one-pass-over-every-agent" in spaces
