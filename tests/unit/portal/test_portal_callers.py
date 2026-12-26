"""The contract of every panel in a Databricks App: a caller is never served with another caller's token.

The panels come from the registry and each is asked everything it declares, so one added later is covered with no edit
here. The SDK's client is the real one and only its network is faked. Two callers ask the same things one after the
other: whatever the first one's token fetched, the second one's own token must fetch again.

A panel that is not available with :data:`TABLES` fails the test instead of passing unasked: a panel with settings of
its own adds them there.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry

if TYPE_CHECKING:
    from pathlib import Path

requests = pytest.importorskip("requests")
sdk = pytest.importorskip("databricks.sdk")

PROFILE = "callers-contract"
#: What each panel needs to be available.
TABLES: dict[str, dict[str, Any]] = {
    "monitoring": {"scope": "cat.sch", "settings_table": "cat.sch.settings"},
    "models": {"scopes": ["cat.sch"]},
    "bi": {"dashboards": ["Sales"]},
    "quality": {"dimensions": ["on-time"], "evidence": []},
}
#: The panels that read the workspace as the caller today: they prove that the network is watched.
AS_THE_CALLER = {"bi", "genie", "model-monitoring", "models", "stability"}


class Anything(dict[str, str]):
    """A query or a body that has every key: ``"1"`` reads as an id and as a number."""

    def __missing__(self, key: str) -> str:
        return "1"

    def __contains__(self, key: object) -> bool:
        return True

    def get(self, key: str, default: object = None) -> str:  # noqa: ARG002 - a key is never missing  # pyright: ignore[reportIncompatibleMethodOverride]
        return "1"


class Network:
    """What left the SDK's client, as ``(token, method and path)``; every answer is an empty object."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def by(self, token: str) -> set[str]:
        return {call for sender, call in self.sent if sender == token}


@pytest.fixture
def network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Network:
    found = Network()

    def answer(_self: object, request: Any, **_options: Any) -> Any:  # noqa: ANN401 - what an HTTP adapter does
        path = request.path_url.partition("?")[0]
        if path.startswith("/api/"):
            sender = str(request.headers.get("Authorization", "")).removeprefix("Bearer ")
            found.sent.append((sender, f"{request.method} {path}"))
        reply = requests.Response()
        reply.status_code, reply.request, reply.url = 200, request, request.url
        reply.headers["Content-Type"] = "application/json"
        reply._content = json.dumps({}).encode()  # noqa: SLF001 - what an adapter fills in
        return reply

    monkeypatch.setattr("requests.adapters.HTTPAdapter.send", answer)
    (tmp_path / "cq").write_text('#!/bin/sh\necho \'{"ok": true, "specs": []}\'\n', encoding="utf-8")
    (tmp_path / "cq").chmod(0o755)
    monkeypatch.setenv("QUENCHING_CQ", str(tmp_path / "cq"))
    monkeypatch.setenv("BRICKSMITH_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "claude" / "projects").mkdir(parents=True)
    monkeypatch.setattr("bricksmith.portal.agent_sessions.claude.DEFAULT_HOME", tmp_path / "claude")
    monkeypatch.setattr("bricksmith.portal.agent_sessions.opencode.DEFAULT_DB", tmp_path / "oc.db")
    (tmp_path / "cfg").write_text(
        f"[{PROFILE}]\nhost = https://workspace.example\ntoken = of-the-profile\n", encoding="utf-8"
    )
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "cfg"))
    monkeypatch.setenv("DATABRICKS_HOST", "https://workspace.example")
    return found


def _panels() -> list[Panel]:
    """Return every registered panel, new, so nothing another test left in the shared one is seen."""
    return [type(panel)() for panel in Registry.load(plugins=[]).panels]


def _ctx(project: Path, token: str, profile: str | None) -> PortalContext:
    config = PortalConfig(profile=profile, warehouse="w", tables=TABLES)
    return PortalContext(project, config, identity=f"{token}@example.com", token=token)


def _ask_everything(panel: Panel, ctx: PortalContext) -> None:
    """Ask the panel all it declares; a refusal or an error is an answer too, and what was sent is what counts."""
    registry = Registry([panel])
    registry.summary(panel, ctx)
    registry.inbox(ctx)
    for names, ask in ((panel.reads(), registry.read), (panel.writes(), registry.write)):
        for name in names:
            try:
                ask(panel, name, ctx, Anything())
            except Exception:  # noqa: BLE001, S112 - an empty answer breaks some reads after they were sent
                continue


def _broken_by(panel: Panel, project: Path, network: Network, profile: str | None) -> str:
    """Return how ``panel`` breaks the contract for two callers, or ``""``."""
    first, second = f"first-{panel.id}-{profile}", f"second-{panel.id}-{profile}"
    _ask_everything(panel, _ctx(project, first, profile))
    before = len(network.sent)
    _ask_everything(panel, _ctx(project, second, profile))
    if any(sender == first for sender, _ in network.sent[before:]):
        return "the second caller was served with the first one's token"
    if missing := network.by(first) - network.by(second):
        return f"the second caller got what the first one's token fetched: {sorted(missing)}"
    return ""


@pytest.mark.parametrize("profile", [None, PROFILE])
def test_no_panel_serves_a_caller_with_the_token_of_another(
    tmp_path: Path, network: Network, profile: str | None
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    panels = _panels()
    broken = {panel.id: why for panel in panels if (why := _broken_by(panel, project, network, profile))}
    assert broken == {}
    callers = {panel.id for panel in panels if network.by(f"second-{panel.id}-{profile}")}
    assert callers >= AS_THE_CALLER
    if profile:  # the panels that never take a token need one, and then every panel was asked
        ctx = _ctx(project, "t", profile)
        asked_nothing = {panel.id: why for panel in panels if (why := panel.available(ctx))}
        assert asked_nothing == {}


class KeepsTheClient(Panel):
    """A panel added later with the defect: the first caller's client answers everyone."""

    id, title, section = "keeps", "Keeps", "ai"

    def __init__(self) -> None:
        self.client: Any = None

    def _built(self, ctx: PortalContext) -> Any:  # noqa: ANN401 - a WorkspaceClient
        return sdk.WorkspaceClient(token=ctx.token, auth_type="pat")

    def _me(self, ctx: PortalContext) -> object:
        self.client = self.client or self._built(ctx)
        return self.client.current_user.me()

    def reads(self) -> dict[str, Any]:
        return {"me": lambda ctx, _query: self._me(ctx)}


class KeepsTheAnswer(KeepsTheClient):
    """The same with the answer kept in place of the client."""

    id = "keeps-answer"

    def _me(self, ctx: PortalContext) -> object:
        self.client = self.client or self._built(ctx).current_user.me()
        return self.client


class KeepsNothing(KeepsTheClient):
    """A panel that keeps the contract, asked in its summary alone."""

    id = "keeps-nothing"

    def summary(self, ctx: PortalContext) -> Summary:
        self._built(ctx).current_user.me()
        return Summary("ok")

    def reads(self) -> dict[str, Any]:
        return {}


@pytest.mark.parametrize(
    ("panel", "why"),
    [(KeepsTheClient, "served with the first one's token"), (KeepsTheAnswer, "token fetched"), (KeepsNothing, "")],
)
def test_the_contract_tells_a_panel_that_keeps_a_caller_from_one_that_does_not(
    tmp_path: Path, network: Network, panel: type[Panel], why: str
) -> None:
    found = _broken_by(panel(), tmp_path, network, None)
    assert (why in found) if why else found == ""
    assert network.by(f"first-{panel.id}-None")
