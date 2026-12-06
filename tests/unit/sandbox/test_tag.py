"""Sandbox configuration and the owner tag of sandbox writes."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ConfigError
from bricksmith.sandbox import SandboxConfig, SandboxTag, load_sandbox, sandbox_tag
from bricksmith.sandbox.tag import PROPERTY_PREFIX

if TYPE_CHECKING:
    from pathlib import Path

TARGETS = '[targets.dev]\nschema_prefix = "dev_{user}_"\n\n[targets.prod]\n'
DAY = date(2026, 3, 10)


def project(root: Path, sandbox: str = '[sandbox]\ntarget = "dev"\n') -> Path:
    (root / "bricksmith.toml").write_text(sandbox + "\n" + TARGETS, encoding="utf-8")
    return root


def context(target: str | None = "dev", **naming: str) -> ExecutionContext:
    return ExecutionContext(environment="free", bundle_target=target, naming=naming)


def test_no_file_or_no_table_means_no_sandbox(tmp_path: Path) -> None:
    assert load_sandbox(tmp_path) is None
    assert load_sandbox(project(tmp_path, "")) is None


def test_defaults_and_explicit_days(tmp_path: Path) -> None:
    assert load_sandbox(project(tmp_path)) == SandboxConfig("dev", 14, 30)
    explicit = '[sandbox]\ntarget = "dev"\nttl_days = 3\nuntagged_days = 7\n'
    assert load_sandbox(project(tmp_path, explicit)) == SandboxConfig("dev", 3, 7)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('[sandbox]\ntarget = "dev"\nkeep = 1\n', "unknown keys keep"),
        ("[sandbox]\nttl_days = 3\n", "target must name"),
        ('[sandbox]\ntarget = "qa"\n', "'qa' is not declared"),
        ('[sandbox]\ntarget = "dev"\nttl_days = 0\n', "ttl_days must be a positive"),
        ('[sandbox]\ntarget = "dev"\nuntagged_days = "7"\n', "untagged_days must be a positive"),
        ('[sandbox]\ntarget = "dev"\nttl_days = true\n', "ttl_days must be a positive"),
        ('sandbox = "dev"\n', "must be a table"),
    ],
)
def test_invalid_sandbox_is_refused(tmp_path: Path, body: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_sandbox(project(tmp_path, body))


def test_tag_round_trips_through_properties() -> None:
    tag = SandboxTag("ana", "feature-x", DAY)
    assert tag.properties() == {
        PROPERTY_PREFIX + "owner": "ana",
        PROPERTY_PREFIX + "change": "feature-x",
        PROPERTY_PREFIX + "expires": "2026-03-10",
    }
    assert SandboxTag.from_properties(tag.properties()) == tag


@pytest.mark.parametrize(
    "properties",
    [
        {},
        {PROPERTY_PREFIX + "expires": "2026-03-10"},
        {PROPERTY_PREFIX + "owner": "ana", PROPERTY_PREFIX + "expires": "soon"},
        {PROPERTY_PREFIX + "owner": "ana"},
    ],
)
def test_missing_or_invalid_tag_reads_as_untagged(properties: dict[str, str]) -> None:
    assert SandboxTag.from_properties(properties) is None


def test_sandbox_target_run_gets_an_owner_tag(tmp_path: Path) -> None:
    root = project(tmp_path)
    tag = sandbox_tag(root, context(user="ana", branch="feature-x"), revision="abc", today=DAY)
    assert tag == SandboxTag("ana", "feature-x", date(2026, 3, 24))


def test_change_falls_back_to_the_revision_then_unknown(tmp_path: Path) -> None:
    root = project(tmp_path)
    expires = date(2026, 3, 24)
    assert sandbox_tag(root, context(user="ana"), revision="abc", today=DAY) == SandboxTag("ana", "abc", expires)
    assert sandbox_tag(root, context(user="ana"), today=DAY) == SandboxTag("ana", "unknown", expires)


def test_other_targets_and_projects_without_sandbox_are_untagged(tmp_path: Path) -> None:
    root = project(tmp_path)
    assert sandbox_tag(root, context("prod", user="ana"), today=DAY) is None
    assert sandbox_tag(root, context(None, user="ana"), today=DAY) is None
    assert sandbox_tag(project(tmp_path, ""), context(user="ana"), today=DAY) is None


def test_sandbox_write_without_owner_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="BRICKSMITH_USER"):
        sandbox_tag(project(tmp_path), context(branch="feature-x"), today=DAY)
