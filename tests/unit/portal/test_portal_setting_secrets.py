"""One invented secret in each setting, looked for in every API answer, every log line and the assistant's tool text.

A secret in an address shows nowhere. A bare word is refused by most settings and shows nowhere either; the few that
take any text show it (``SHOWN``). The network is faked under the real SDK client; no workspace is asked.
"""

from __future__ import annotations

import importlib
import json
import logging
import sys
from types import ModuleType
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Identity
from bricksmith.app.cache import ReadCache
from bricksmith.app.server import _READS, _WHOLE, MONITORS
from bricksmith.errors import ConfigError
from bricksmith.portal.config import load
from bricksmith.portal.monitoring import API_PATH
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import COOKIE, Session

if TYPE_CHECKING:
    from pathlib import Path

SECRET = "hunter2-invented"  # noqa: S105 - an invented value
ADDRESS = f"https://someone:{SECRET}@files.example/x"
TOKEN = "e" * 40
SAME = {"origin": "http://testserver"}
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
WORKSPACE = '[portal]\nprofile = "free"\nwarehouse = "w"\n'
PROVIDER = '[ai.providers.a]\nkind = "openai"\nbase_url = "http://x"\nmodel = "m"\n'
#: The program is one no machine has, so no test starts a real one.
CLI = '[ai.providers.sub]\nkind = "claude-cli"\nexecutable = "no-such-program-here"\n'
GATEWAY = '[ai.providers.gw]\nkind = "databricks"\nmodel = "m"\nprofile = "free"\n'
MONITORED = '[portal.monitoring]\nscope = "cat.sch"\nsettings_table = "cat.sch.settings"\njob = "7"\n'


def _set(text: str, key: str, value: str) -> str:
    """Return ``text`` with ``key`` of its last table set to ``value`` (TOML), replacing the line that has it."""
    lines = [line for line in text.splitlines() if not line.startswith(f"{key} =")]
    return "\n".join([*lines, f"{key} = {value}"]) + "\n"


def _tries(text: str, key: str) -> list[tuple[str, str]]:
    """Return the setting as a bare word, as an address and in a list: some load, the others are refused."""
    where = [line.strip("[]") for line in text.splitlines() if line.startswith("[")][-1] + f".{key}"
    values = {"word": f'"{SECRET}"', "address": f'"{ADDRESS}"', "list": f'["{ADDRESS}"]'}
    return [(f"{where}-{kind}", _set(text, key, value)) for kind, value in values.items()]


CHAT = "POST /api/assistant/chat"
#: The answer to a save shows the lines around the change to the caller who may save the file.
SAVE = "POST /api/panels/settings/save"
GRID = ("quality/grid", "tool quality/grid")
NAMED = ("index", "api/panels", "tool settings/current")
#: What a screen shows on purpose. A bare word there looks like any other value, so only what looks like a secret goes.
SHOWN = {
    "portal.warehouse": NAMED,
    "portal.brand.name": NAMED,
    **{f"ai.providers.{name}.model": (*NAMED, "api/assistant", CHAT) for name in ("a", "sub", "gw")},
    **{f"portal.quality.{key}": GRID for key in ("ledger", "revisions", "milestones")},
    **{f"portal.quality.evidence.{key}": GRID for key in ("id", "ref", "dataset")},
    **{f"portal.quality.deliveries.{key}": GRID for key in ("period", "milestone", "cause")},
}
#: Every panel that reads a setting; the others start the launcher of the specs and no setting reaches them.
PANELS = [
    "home", "about", "stability", "model-monitoring", "models", "jobs", "runs", "sessions", "quality", "bi", "genie",
    "costs", "settings", "help",
]  # fmt: skip

#: The monitoring settings are all there, so a wrong ``[portal]`` value reaches the monitors' own factories.
MONITORED_PORTAL = (
    '[portal.monitoring]\nscope = "cat.sch"\nsettings_table = "cat.sch.settings"\n[portal]\nwarehouse = "w"\n'
)
SETTINGS: list[tuple[str, tuple[str, ...]]] = [
    (MONITORED_PORTAL, ("profile", "warehouse", "panels", "refresh_seconds", "notifications")),
    ("[portal.brand]\n", ("name", "logo", "accent")),
    (MONITORED, ("scope", "stability_prefix", "model_prefix", "settings_table", "job", "serving")),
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
    (CLI, ("executable", "model", "timeout", "max_budget_usd", "allowed_tools")),
    (GATEWAY, ("profile", "model", "endpoint_base", "timeout")),
    ("[ops.budgets]\n", ("max_concurrency", "max_monthly_dbus", "max_monthly_cost", "max_run_cost")),
    ('[[ops.inputs]]\ntable = "a.b.c"\n', ("table", "slice", "min_rows")),
]  # fmt: skip
#: One body per write of a panel that gets past the checks of its fields, so the write goes on to what it calls.
BODIES: dict[str, dict[str, object]] = {
    "bi/refresh": {"model": "entry 1 of [portal.bi.semantic] models"},
    "genie/suggest": {"question": "revenue?"},
    "genie/triage": {
        "space": "s", "conversation": "c", "message": "m", "class": "grain-measure", "decision": "backlog",
    },
    "jobs/repair": {"run_id": 1},
    "jobs/run-now": {"job_id": 1},
    "models/review": {"name": "cat.sch.m"},
    "quality/gap-spec": {"dimension": "on-time"},
    "settings/save": {"refresh_seconds": 60, "dry_run": True},
}  # fmt: skip
#: The same for the writes of the monitoring API; each takes the fields it knows.
MONITORING_BODY = {
    "name": "d", "alert_id": "a", "action": "acknowledge", "reason": "r", "period": "2026-09", "mark": "expected",
    "periods": "2026-09", "monitor": "stability", "kind": "persistence", "body": "{}", "change_id": "c",
}  # fmt: skip
CASES = [case for text, keys in SETTINGS for key in keys for case in _tries(text, key)]


@pytest.fixture
def secrets_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A machine with one profile, no agent session and no network.

    A request of the workspace client is answered 404 and any other connection is refused. A relative path of a setting
    lands in the test's own folder.
    """

    def refuse(*_args: object, **_options: object) -> None:
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr("socket.create_connection", refuse)
    monkeypatch.chdir(tmp_path)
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
        text = WORKSPACE + text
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
        for method, path in _routes(app):
            seen[f"{method} {path}"] = client.request(method, path, json={}, headers=SAME).text
        portal.local = Identity("bo@example.com", "approver")
        seen |= {f"POST {path}": client.post(path, json=body, headers=SAME).text for path, body in _posts(app)}
    approver = portal.context(Identity("bo@example.com", "approver"))
    for panel, read in reads:
        seen[f"tool {panel}/{read}"] = chat.run_tool({"panel": panel, "read": read}, approver)
    assert "settings/current" in seen
    shown = {SAVE}
    if name.endswith("-word"):  # nothing tells it from the value the setting wants
        shown |= {"settings/current", *SHOWN.get(name.removesuffix("-word"), ())}
    assert {where for where, said in seen.items() if SECRET in said} <= shown
    assert SECRET not in caplog.text


def _routes(app: Any) -> list[tuple[str, str]]:  # noqa: ANN401
    """Return every route of the monitoring API as the portal mounts it, each monitor and each read spelled out."""
    mounted = app.state.portal.shared.get("monitoring")
    found: list[tuple[str, str]] = []
    for route in mounted.routes if mounted else ():
        for kind in MONITORS if "{kind}" in route.path else ("",):
            for name in _READS if "{name}" in route.path else ("",):
                path = route.path.replace("{kind}", kind).replace("{name}", name)
                assert "{" not in path, f"a new parameter: spell {route.path} out here"
                found += [(method, f"{API_PATH}{path}") for method in sorted(route.methods - {"HEAD"})]
    return found


def _posts(app: Any) -> list[tuple[str, dict[str, object]]]:  # noqa: ANN401
    """Return every POST of the portal, taken from the app and its panels, each with a body that passes its checks."""
    portal = app.state.portal
    writes = {f"{panel.id}/{name}" for panel in portal.registry.panels for name in panel.writes()}
    assert writes == set(BODIES), "a new write: give it a body in BODIES"
    own = {route.path for route in app.routes if "POST" in (getattr(route, "methods", None) or ())}
    assert own == {"/api/panels/{panel_id}/{name}", "/api/assistant/chat", "/api/assistant/clear"}
    found = [(f"/api/panels/{write}", BODIES[write]) for write in sorted(writes)]
    found += [("/api/assistant/chat", {"message": "hi"}), ("/api/assistant/clear", {})]
    targets = {"decision": MONITORING_BODY, "targets": [{"name": "d", "alert_id": "a"}]}
    return found + [
        (path, targets if path.endswith("/actions") else dict(MONITORING_BODY))
        for method, path in _routes(app)
        if method == "POST"
    ]


#: The routes that ask no workspace, so they answer whatever the profile is.
LOCAL = {f"GET {API_PATH}/{name}" for name in ("app.css", "cache", "lakebase", "policy")}


def _monitoring(project: Path, profile: str) -> dict[str, tuple[int, str]]:
    """Return the status and the body of every monitoring route, for an approver, with a profile and a warehouse set."""
    app = _portal(project, f'{MONITORED_PORTAL}profile = "{profile}"\n')
    app.state.portal.local = Identity("ana@example.com", "approver")
    routes = _routes(app)
    assert {method for method, _ in routes} == {"GET", "POST"}
    with TestClient(app, base_url="http://testserver", cookies={COOKIE: TOKEN}) as client:
        answers = {f"{m} {path}": client.request(m, path, json={}, headers=SAME) for m, path in routes}
    assert f"POST {API_PATH}/stability/mark" in answers
    return {route: (answer.status_code, answer.text) for route, answer in answers.items()}


@pytest.fixture
def secrets_monitored(secrets_machine: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The machine with a workspace client to import: without the SDK, an empty module, as no client is built here.

    The factories import the SDK before they check the profile, so without it every route would name the missing extra.
    """
    try:
        importlib.import_module("databricks.sdk")
    except ImportError:
        empty = ModuleType("databricks.sdk")
        monkeypatch.setattr(empty, "WorkspaceClient", None, raising=False)
        monkeypatch.setitem(sys.modules, "databricks.sdk", empty)
    return secrets_machine


def _all_say(answers: dict[str, tuple[int, str]], said: str) -> None:
    """Check that every route that needs the workspace says exactly ``said``, and the others answer."""
    wrong = {route: (400, json.dumps({"error": said})) for route in answers if route not in LOCAL}
    for read, what in _WHOLE.items():  # a read of a whole monitor has fixed words of its own for any failure
        failed = (502, json.dumps({"error": f"{what} could not be read: the statement failed"}))
        wrong |= {f"GET {API_PATH}/{kind}/{read}": failed for kind in MONITORS}
    assert {route: answers[route] for route in wrong if answers[route] != wrong[route]} == {}
    assert {answers[route][0] for route in LOCAL} == {200}


@pytest.mark.parametrize("profile", [SECRET, ADDRESS])
def test_the_monitoring_api_tells_a_wrong_profile_by_its_key(secrets_monitored: Path, profile: str) -> None:
    said = "[portal] profile must name a profile of this machine's Databricks configuration file"
    answers = _monitoring(secrets_monitored, profile)
    assert [
        route for route, (_, text) in answers.items() if SECRET in text or str(secrets_monitored.parent) in text
    ] == []
    _all_say(answers, said)


def test_the_monitoring_api_names_no_path_of_a_configuration_file_it_cannot_read(secrets_monitored: Path) -> None:
    (secrets_monitored.parent / "cfg").write_text("no section\n", encoding="utf-8")
    said = "[portal] profile could not be checked: the Databricks configuration file could not be read"
    _all_say(_monitoring(secrets_monitored, "free"), said)


@pytest.mark.parametrize(
    ("variable", "said"),
    [
        ("DATABRICKS_CONFIG_PROFILE", "an exported DATABRICKS_ variable conflicts with [portal] profile: unset it"),
        ("BRICKSMITH_TEST_ENV", "a BRICKSMITH_ variable of this machine has a wrong value"),
        ("BRICKSMITH_TEST_MAX_CONCURRENT_TASKS", "a BRICKSMITH_ variable of this machine has a wrong value"),
    ],
)
def test_the_monitoring_api_repeats_no_value_of_the_environment(
    secrets_monitored: Path, monkeypatch: pytest.MonkeyPatch, variable: str, said: str
) -> None:
    monkeypatch.setenv(variable, SECRET)
    _all_say(_monitoring(secrets_monitored, "free"), said)


@pytest.mark.parametrize("value", [SECRET, ADDRESS])
@pytest.mark.parametrize(
    ("text", "key", "said"),
    [
        (CLI, "executable", "the AI provider cannot start (AISettingError); check [ai.providers.sub] executable"),
        (
            PROVIDER,
            "api_key_env",
            "the AI provider has no credentials or refused them (AIAuthError); check [ai.providers.a] api_key_env",
        ),
        (PROVIDER, "base_url", "the AI provider failed (AIProviderError); check [ai.providers.a] base_url"),
    ],
)
def test_a_wrong_setting_of_a_provider_is_told_by_the_provider_and_the_key(
    secrets_machine: Path, text: str, key: str, said: str, value: str
) -> None:
    app = _portal(secrets_machine, WORKSPACE + _set(text, key, json.dumps(value)))
    app.state.portal.local = Identity("bo@example.com", "approver")
    with TestClient(app, base_url="http://testserver", cookies={COOKIE: TOKEN}) as client:
        asked = client.post("/api/panels/genie/suggest", json=BODIES["genie/suggest"], headers=SAME)
        chat = client.post("/api/assistant/chat", json={"message": "hi"}, headers=SAME)
    said += ", or run `bricksmith ai check` to see why"
    assert (asked.status_code, asked.json()["error"]) == (503, said)
    assert json.dumps(said) in chat.text


def test_a_provider_that_does_not_answer_is_told_by_the_provider_and_the_key(
    secrets_machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def wait(*_args: object, **_options: object) -> None:
        raise TimeoutError

    monkeypatch.setattr("socket.create_connection", wait)
    app = _portal(secrets_machine, WORKSPACE + _set(PROVIDER, "base_url", f'"http://{SECRET}.example/v1"'))
    app.state.portal.local = Identity("bo@example.com", "approver")
    with TestClient(app, base_url="http://testserver", cookies={COOKIE: TOKEN}) as client:
        asked = client.post("/api/panels/genie/suggest", json=BODIES["genie/suggest"], headers=SAME)
    assert asked.json()["error"] == (
        "the AI provider did not answer in time (AITimeoutError); check [ai.providers.a] base_url, "
        "or run `bricksmith ai check` to see why"
    )
