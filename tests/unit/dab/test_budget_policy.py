"""A job's ``budget_policy`` key, parsed and rendered, on synthetic projects written to ``tmp_path``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.dab import build_resources, job_dict
from bricksmith.dab.spec import parse_settings
from bricksmith.errors import ConfigError
from tests.unit.dab.test_dab import codes, project

if TYPE_CHECKING:
    from pathlib import Path

JOB = '[jobs.a]\nselect = ["main.sales.raw"]\nbudget_policy = "policy-1"\n'


def test_the_policy_is_parsed_and_defaults_to_none() -> None:
    assert parse_settings({"jobs": {"a": {"select": ["x"], "budget_policy": "p1"}}}).jobs[0].budget_policy == "p1"
    assert parse_settings({"jobs": {"a": {"select": ["x"]}}}).jobs[0].budget_policy == ""


def test_a_non_string_policy_is_refused() -> None:
    with pytest.raises(ConfigError, match="budget_policy must be a string"):
        parse_settings({"jobs": {"a": {"select": ["x"], "budget_policy": 3}}})


def test_the_policy_renders_as_the_jobs_budget_policy_id(tmp_path: Path) -> None:
    assembly = build_resources(project(tmp_path, JOB))
    assert assembly.ok, assembly.diagnostics
    job = assembly.resources.job("a")
    assert job.budget_policy_id == "policy-1"
    assert job_dict(job)["budget_policy_id"] == "policy-1"


def test_a_job_without_a_policy_renders_no_key(tmp_path: Path) -> None:
    root = project(tmp_path, '[jobs.a]\nselect = ["main.sales.raw"]\n')
    assert codes(root) == set()
    assert "budget_policy_id" not in job_dict(build_resources(root).resources.job("a"))
