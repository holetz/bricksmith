"""One invented secret in each setting, looked for in every API answer, every log line and the assistant's tool text.

A secret in an address shows nowhere. A bare word is refused by most settings and shows nowhere either; the few that
take any text show it (``SHOWN``). The network is faked under the real SDK client; no workspace is asked.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Identity
from bricksmith.app.cache import ReadCache
from bricksmith.errors import ConfigError
from bricksmith.portal.config import load
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import COOKIE, Session

if TYPE_CHECKING:
    from pathlib import Path

SECRET = "hunter2-invented"  # noqa: S105 - an invented value
ADDRESS = f"https://someone:{SECRET}@files.example/x"
TOKEN = "e" * 40
QUALITY = '[portal.quality]\ndimensions = ["on-time"]\n'
EVIDENCE = QUALITY + '[[portal.quality.evidence]]\ndimension = "on-time"\nkind = "check"\nref = "r"\n'
DELIVERY = QUALITY + '[[portal.quality.deliveries]]\nperiod = "2026-09"\nmilestone = "m"\ndeadline = "2026-10-05"\n'
SEMANTIC = """[portal.bi.semantic]
provider = "powerbi"
workspace_id = "w"
models = ["m"]
tenant_id = "t"
client_id = "c"
client_secret_env = "BI_TEST"
"""
PROVIDER = '[ai.providers.a]\nkind = "openai"\nbase_url = "http://x"\nmodel = "m"\n'


def _set(text: str, key: str, value: str) -> str:
    """Return ``text`` with ``key`` of its last table set to ``value`` (TOML), replacing the line that has it."""
    lines = [line for line in text.splitlines() if not line.startswith(f"{key} =")]
    return "\n".join([*lines, f"{key} = {value}"]) + "\n"


def _tries(text: str, key: str) -> list[tuple[str, str]]:
    """Return the setting as a bare word, as an address and in a list: some load, the others are refused."""
    where = [line.strip("[]") for line in text.splitlines() if line.startswith("[")][-1] + f".{key}"
    values = {"word": f'"{SECRET}"', "address": f'"{ADDRESS}"', "list": f'["{ADDRESS}"]'}
    return [(f"{where}-{kind}", _set(text, key, value)) for kind, value in values.items()]


GRID = ("quality/grid", "tool quality/grid")
NAMED = ("index", "api/panels", "tool settings/current")
#: What a screen shows on purpose. A bare word there looks like any other value, so only what looks like a secret goes.
SHOWN = {
    "portal.warehouse": NAMED,
    "portal.brand.name": NAMED,
    "ai.providers.a.model": (*NAMED, "api/assistant"),
    **{f"portal.quality.{key}": GRID for key in ("ledger", "revisions", "milestones")},
    **{f"portal.quality.evidence.{key}": GRID for key in ("id", "ref", "dataset")},
    **{f"portal.quality.deliveries.{key}": GRID for key in ("period", "milestone", "cause")},
}
#: Every panel that reads a setting; the others start the launcher of the specs and no setting reaches them.
PANELS = [
    "home", "about", "stability", "model-monitoring", "models", "jobs", "runs", "sessions", "quality", "bi", "genie",
    "costs", "settings", "help",
]  # fmt: skip

#: The reads of the monitoring API that the portal mounts.
MONITORING = (
    "overview", "cache", "lakebase", "policy", "settings?monitor=stability&name=x",
    "stability/status", "stability/alerts", "stability/behind", "stability/actions", "stability/runs",
    "model/status", "model/alerts", "model/behind", "model/actions", "model/runs",
    "stability/series?name=x", "stability/marks",
)  # fmt: skip

#: The monitoring settings are all there, so a wrong ``[portal]`` value reaches the monitors' own factories.
MONITORED_PORTAL = '[portal.monitoring]\nscope = "cat.sch"\n[portal]\nwarehouse = "w"\n'
SETTINGS: list[tuple[str, tuple[str, ...]]] = [
    (MONITORED_PORTAL, ("profile", "warehouse", "panels", "refresh_seconds", "notifications")),
    ("[portal.brand]\n", ("name", "logo", "accent")),
    ("[portal.monitoring]\n", ("scope", "stability_prefix", "model_prefix", "settings_table", "job", "serving")),
    ("[portal.models]\n", ("scopes",)),
    ("[portal.sessions]\n", ("claude_home", "opencode_db", "opencode_url", "active_seconds")),
    ("[portal.genie]\n", ("triage_path", "provider", "limit")),
    ("[portal.bi]\n", ("dashboards", "stale_hours", "semantic")),
    (SEMANTIC, (
        "provider", "workspace_id", "models", "tenant_id", "client_id", "client_secret_env", "secret_scope",
        "secret_key",
    )),
    (QUALITY, ("dimensions", "ledger", "revisions", "milestones", "deadlines")),
    (EVIDENCE, ("id", "dimension", "kind", "ref", "dataset", "max_age_days")),
    (DELIVERY, ("period", "milestone", "deadline", "cause")),
    ("[portal.assistant]\n", ("max_tokens", "budget_tokens", "timeout_seconds")),
    ("[ai]\n", ("default",)),
    (PROVIDER, ("kind", "base_url", "model", "api_key_env", "timeout")),
    ("[ops.budgets]\n", ("max_concurrency", "max_monthly_dbus", "max_monthly_cost", "max_run_cost")),
    ('[[ops.inputs]]\ntable = "a.b.c"\n', ("table", "slice", "min_rows")),
]  # fmt: skip
CASES = [case for text, keys in SETTINGS for key in keys for case in _tries(text, key)]


@pytest.fixture
def secrets_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A machine with one profile, no agent session and no network: every request is answered 404."""
    (tmp_path / "cfg").write_text("[free]\nhost = https://workspace.example\ntoken = t\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "cfg"))
    monkeypatch.setenv("BRICKSMITH_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr("bricksmith.portal.agent_sessions.claude.DEFAULT_HOME", tmp_path / "claude")
    monkeypatch.setattr("bricksmith.portal.agent_sessions.opencode.DEFAULT_DB", tmp_path / "oc.db")
    try:
        import requests.adapters  # noqa: PLC0415 - only with the workspace client
    except ImportError:
        pass
    else:

        def answer(_self: object, request: Any, **_options: Any) -> requests.Response:  # noqa: ANN401
            found = requests.Response()
            found.status_code, found.request, found.url = 404, request, request.url
            found._content = b'{"error_code": "NOT_FOUND", "message": "no"}'  # noqa: SLF001 - what an adapter fills in
            return found

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", answer)
    project = tmp_path / "project"
    project.mkdir()
    return project


def _portal(project: Path, text: str) -> Any:  # noqa: ANN401 - the app, with its state
    """Return the portal over ``text``; one that refuses to start was running before the edit, so Settings reads it."""

    def start() -> Any:  # noqa: ANN401
        return create_portal(
            Registry.load(plugins=[], enabled=PANELS), project=project, config=load(project),
            allowed_hosts=("testserver",), session=Session(TOKEN), cache=ReadCache(),
        )  # fmt: skip

    file = project / "bricksmith.toml"
    file.write_text(text, encoding="utf-8")
    refused = ""
    try:
        return start()
    except ConfigError as error:
        refused = str(error)
    assert SECRET not in refused
    file.write_text("", encoding="utf-8")
    app = start()
    file.write_text(text, encoding="utf-8")
    return app


@pytest.mark.parametrize(("name", "text"), CASES, ids=[name for name, _ in CASES])
def test_a_secret_in_a_setting_leaves_the_server_nowhere(
    secrets_machine: Path, caplog: pytest.LogCaptureFixture, name: str, text: str
) -> None:
    caplog.set_level(logging.INFO)
    if "[portal]\n" not in text:
        text = f'[portal]\nprofile = "free"\nwarehouse = "w"\n{text}'
    app = _portal(secrets_machine, text)
    portal, chat = app.state.portal, app.state.assistant
    portal.local = Identity("ana@example.com", "viewer")
    reads = [(panel.id, read) for panel in portal.registry.panels for read in panel.reads()]
    seen: dict[str, str] = {}
    with TestClient(app, base_url="http://testserver", cookies={COOKIE: TOKEN}) as client:
        for path in ("", "api/panels", "api/summary", "api/inbox", "api/account", "api/find?q=files", "api/assistant"):
            answer = client.get(f"/{path}")
            assert answer.status_code in (200, 503), path  # 503 is a read that says why it failed
            seen[path or "index"] = answer.text
        for panel, read in reads:
            seen[f"{panel}/{read}"] = client.get(f"/api/panels/{panel}/{read}").text
        for path in MONITORING:
            seen[f"monitoring/{path}"] = client.get(f"/api/monitoring/{path}").text
    approver = portal.context(Identity("bo@example.com", "approver"))
    for panel, read in reads:
        seen[f"tool {panel}/{read}"] = chat.run_tool({"panel": panel, "read": read}, approver)
    assert "settings/current" in seen
    shown: set[str] = set()
    if name.endswith("-word"):  # nothing tells it from the value the setting wants
        shown = {"settings/current", *SHOWN.get(name.removesuffix("-word"), ())}
    assert {where for where, said in seen.items() if SECRET in said} <= shown
    assert SECRET not in caplog.text


def _monitoring(project: Path, profile: str, *paths: str) -> list[tuple[int, str]]:
    """Return the status and the words of each path of the monitoring API, as a viewer, with every setting there."""
    text = f'[portal]\nprofile = "{profile}"\nwarehouse = "w"\n[portal.monitoring]\nscope = "cat.sch"\n'
    app = _portal(project, text + 'settings_table = "cat.sch.settings"\n')
    app.state.portal.local = Identity("ana@example.com", "viewer")
    with TestClient(app, base_url="http://testserver", cookies={COOKIE: TOKEN}) as client:
        answers = [client.get(f"/api/monitoring/{path}") for path in paths]
    return [(answer.status_code, answer.json()["error"]) for answer in answers]


MONITORED = ("overview", "stability/status", "model/status", "settings?monitor=stability&name=x")


@pytest.mark.parametrize("profile", [SECRET, ADDRESS])
def test_the_monitoring_api_tells_a_wrong_profile_by_its_key(secrets_machine: Path, profile: str) -> None:
    said = "[portal] profile must name a profile of this machine's Databricks configuration file"
    assert _monitoring(secrets_machine, profile, *MONITORED) == [(400, said)] * len(MONITORED)


def test_the_monitoring_api_names_no_path_of_a_configuration_file_it_cannot_read(secrets_machine: Path) -> None:
    (secrets_machine.parent / "cfg").write_text("no section\n", encoding="utf-8")
    said = "[portal] profile could not be checked: the Databricks configuration file could not be read"
    assert _monitoring(secrets_machine, "free", *MONITORED) == [(400, said)] * len(MONITORED)


@pytest.mark.parametrize(
    ("variable", "said"),
    [
        ("DATABRICKS_CONFIG_PROFILE", "an exported DATABRICKS_ variable conflicts with [portal] profile: unset it"),
        ("BRICKSMITH_TEST_ENV", "a BRICKSMITH_ variable of this machine has a wrong value"),
        ("BRICKSMITH_TEST_MAX_CONCURRENT_TASKS", "a BRICKSMITH_ variable of this machine has a wrong value"),
    ],
)
def test_the_monitoring_api_repeats_no_value_of_the_environment(
    secrets_machine: Path, monkeypatch: pytest.MonkeyPatch, variable: str, said: str
) -> None:
    monkeypatch.setenv(variable, SECRET)
    assert _monitoring(secrets_machine, "free", *MONITORED) == [(400, said)] * len(MONITORED)
