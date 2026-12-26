"""The ``models`` panel over a fake registry client: list, detail, monitoring join, summary and the review write."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.app.guards import Refused
from bricksmith.mlops.store import TAG_EVENT, TAG_HISTORY, TAG_MODEL, TAG_STATE, ModelStore
from bricksmith.portal import models
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.models import PANEL, Models
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.work import WorkConflictError, WorkError, WriteResult
from bricksmith.portal.work.refusals import APP_WRITES

SCOPE = "main.churn"
CHURN = f"{SCOPE}.churn"
LTV = f"{SCOPE}.ltv"
OTHER = "main.other.stray"


class Paged(list):
    token: str | None = None


class FakeClient:
    """The registry methods ``ModelStore`` and the registry reader call, over an in-memory registry."""

    def __init__(self, pages: int = 1) -> None:
        self.pages = pages
        self.models: dict[str, SimpleNamespace] = {}
        self.versions: dict[tuple[str, int], SimpleNamespace] = {}

    def add(
        self, name: str, versions: int, aliases: dict[str, int] | None = None, tags: dict[str, str] | None = None
    ) -> None:
        self.models[name] = SimpleNamespace(name=name, tags=dict(tags or {}), aliases=dict(aliases or {}))
        for n in range(1, versions + 1):
            self.versions[name, n] = SimpleNamespace(
                version=str(n), run_id=f"run{n}", tags={TAG_MODEL: name.rsplit(".", 1)[-1], TAG_STATE: "active"}
            )

    def search_registered_models(self, page_token: str | None = None, **_: object) -> Paged:
        rows = list(self.models.values())
        size = max(1, len(rows) // self.pages)
        start = int(page_token or 0)
        page = Paged(rows[start : start + size])
        page.token = str(start + size) if start + size < len(rows) else None
        return page

    def search_model_versions(self, filter_string: str) -> list[SimpleNamespace]:
        name = filter_string.split("'")[1]
        return [v for (n, _), v in sorted(self.versions.items()) if n == name]

    def get_registered_model(self, name: str) -> SimpleNamespace:
        if name not in self.models:
            msg = f"registered model {name} does not exist"
            raise LookupError(msg)
        return self.models[name]

    def get_model_version(self, name: str, version: str) -> SimpleNamespace:
        return self.versions[name, int(version)]


def fake_client() -> FakeClient:
    client = FakeClient()
    event = json.dumps(
        {"action": "promote", "alias": "champion", "at": "2026-12-01", "from": 1, "to": 2, "reason": "better"}
    )
    client.add(CHURN, 3, {"champion": 2, "challenger": 3}, {TAG_HISTORY + "champion": "[[1,2]]"})
    client.versions[CHURN, 2].tags[f"{TAG_EVENT}000001"] = event
    client.versions[CHURN, 1].tags[TAG_STATE] = "retired"
    client.add(LTV, 1)
    client.add(OTHER, 2)  # outside the configured scopes
    return client


def context(**table: object) -> PortalContext:
    tables = {"models": {"scopes": [SCOPE], **table}}
    return PortalContext(Path.cwd(), replace(PortalConfig(profile="explicit", warehouse="w"), tables=tables))


class FakeWork:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.error: Exception | None = None

    def capture(self, title: str, problem: str) -> WriteResult:
        if self.error:
            raise self.error
        self.calls.append((title, problem))
        return WriteResult(ok=True, spec_id="301")


def panel(
    states: dict[str, str] | None = None, work: FakeWork | None = None, client: FakeClient | None = None
) -> Models:
    registry = StoreRegistry(ModelStore(client or fake_client()))
    return Models(registry, lambda _ctx: states, lambda _ctx: work or FakeWork())  # type: ignore[arg-type,return-value]


def test_the_panel_keeps_the_contract_and_is_registered() -> None:
    assert check(PANEL) is None
    assert PANEL.section == "mlops"
    assert "bricksmith.portal.panels.models" in BUILTINS
    assert "models" in [p.id for p in Registry.load(plugins=[]).panels]
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


def test_missing_settings_say_why() -> None:
    bare = PortalContext(Path.cwd(), PortalConfig(profile="p"))
    assert "no scopes" in (PANEL.available(bare) or "")
    bad = PortalContext(Path.cwd(), replace(PortalConfig(profile="p"), tables={"models": {"scopes": ["nodot"]}}))
    assert "scopes must be a list of catalog.schema names" in (PANEL.available(bad) or "")
    assert "nodot" not in (PANEL.available(bad) or "")
    typo = PortalContext(Path.cwd(), replace(PortalConfig(profile="p"), tables={"models": {"scopes": [SCOPE], "x": 1}}))
    assert "unknown keys: x" in (PANEL.available(typo) or "")
    noprofile = PortalContext(Path.cwd(), replace(PortalConfig(), tables={"models": {"scopes": [SCOPE]}}))
    assert "no profile" in (PANEL.available(noprofile) or "")
    assert PANEL.available(context()) is None


def test_a_wrong_monitoring_table_is_not_known_and_never_not_configured() -> None:
    found = Models(StoreRegistry(ModelStore(fake_client())))
    models = {"scopes": [SCOPE]}
    for monitoring, word in (({}, "not configured"), ({"scope": 5}, "unknown")):
        config = replace(PortalConfig(profile="p", warehouse="w"), tables={"models": models, "monitoring": monitoring})
        rows = found.list(PortalContext(Path.cwd(), config), {})["models"]
        assert {r["monitoring"] for r in rows} == {word}


def test_list_keeps_the_scopes_and_joins_monitoring() -> None:
    found = panel({"churn": "critical"}).list(context(), {})
    json.dumps(found)
    assert [m["name"] for m in found["models"]] == [CHURN, LTV]
    churn, ltv = found["models"]
    assert churn["aliases"] == {"challenger": 3, "champion": 2}
    assert (churn["versions"], churn["latest"]) == (3, 3)
    assert churn["monitoring"] == "critical"  # joined on the last name segment
    assert ltv["monitoring"] == "unknown"
    assert found["truncated"] is False
    assert panel(None).list(context(), {})["models"][0]["monitoring"] == models.NOT_CONFIGURED


def test_list_pages_through_the_registry() -> None:
    client = fake_client()
    for n in range(10):
        client.add(f"{SCOPE}.m{n}", 1)
    found = panel(None, client=client)
    client.pages = 4
    assert len(found.list(context(), {})["models"]) == 12


def test_list_is_capped_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "MAX_MODELS", 1)
    found = panel(None).list(context(), {})
    assert len(found["models"]) == 1
    assert found["truncated"] is True
    assert panel(None).summary(context()).text.startswith("only 1 models are listed, ")


def test_detail_has_versions_events_and_history() -> None:
    found = panel({"churn": "attention"}).detail(context(), {"name": CHURN})
    json.dumps(found)
    assert [v["version"] for v in found["versions"]] == [3, 2, 1]
    states = {v["version"]: v["state"] for v in found["versions"]}
    assert states == {1: "retired", 2: "active", 3: "active"}
    two = next(v for v in found["versions"] if v["version"] == 2)
    assert two["aliases"] == ["champion"]
    assert two["events"][0]["action"] == "promote"
    assert found["history"]["champion"] == [{"from": 1, "to": 2}]
    assert found["monitoring"] == "attention"


def test_detail_refuses_a_model_outside_the_scopes_or_missing() -> None:
    with pytest.raises(Refused) as outside:
        panel().detail(context(), {"name": OTHER})
    assert outside.value.status == 404
    with pytest.raises(Refused) as missing:
        panel().detail(context(), {"name": f"{SCOPE}.nope"})
    assert missing.value.status == 404


@pytest.mark.parametrize(
    ("states", "state", "text"),
    [
        (None, "ok", "2 models, 4 versions: monitoring not configured"),
        ({"churn": "ok"}, "ok", ": 1 with no judged monitoring state"),
        ({"churn": "unknown"}, "unknown", ": 2 with no judged monitoring state"),
        ({"churn": "attention"}, "attention", "1 yellow"),
        ({"churn": "attention", "ltv": "critical"}, "critical", "1 red, 1 yellow"),
    ],
)
def test_summary_follows_monitoring(states: dict[str, str] | None, state: str, text: str) -> None:
    found = panel(states).summary(context())
    assert found.state == state
    assert text in found.text
    assert found.waiting == 0


@pytest.mark.parametrize(
    ("states", "state", "text"),
    [
        (None, "unknown", "only 1 models are listed, 3 versions: monitoring not configured"),
        ({"churn": "ok"}, "unknown", "only 1 models are listed, 3 versions: no alert among them"),
        ({"churn": "attention"}, "attention", "only 1 models are listed, 3 versions: at least 1 yellow"),
        ({"churn": "critical"}, "critical", "only 1 models are listed, 3 versions: at least 1 red"),
    ],
)
def test_a_cut_list_is_never_ok_and_keeps_a_known_alert(
    monkeypatch: pytest.MonkeyPatch, states: dict[str, str] | None, state: str, text: str
) -> None:
    monkeypatch.setattr(models, "MAX_MODELS", 1)
    found = panel(states).summary(context())
    assert (found.state, found.text) == (state, text)


def test_a_monitoring_read_that_fails_is_not_shown_as_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_args: object) -> None:
        msg = "timed out"
        raise TimeoutError(msg)

    monkeypatch.setattr("bricksmith.portal.monitoring.unavailable", lambda *_a, **_k: None)
    monkeypatch.setattr("bricksmith.portal.monitoring.operations", down)
    found = Models(StoreRegistry(ModelStore(fake_client())))  # type: ignore[arg-type]
    assert found.summary(context()).state == "unknown"
    assert {r["monitoring"] for r in found.list(context(), {})["models"]} == {"unknown"}


def test_review_captures_a_spec_and_changes_nothing_in_the_registry() -> None:
    work, client = FakeWork(), fake_client()
    before = {n: dict(m.aliases) for n, m in client.models.items()}
    done = panel(work=work, client=client).review(context(), {"name": CHURN, "reason": "drift   in\nJune"})
    assert done == {"ok": True, "spec": "301"}
    title, problem = work.calls[0]
    assert title == f"Review model {CHURN}"
    assert "Reason: drift in June" in problem
    assert "champion -> v2" in problem
    assert {n: dict(m.aliases) for n, m in client.models.items()} == before


@pytest.mark.parametrize(
    ("body", "status"),
    [({}, 422), ({"name": " "}, 422), ({"name": CHURN, "reason": "x" * 2001}, 422), ({"name": OTHER}, 404)],
)
def test_review_refuses_bad_requests(body: dict[str, Any], status: int) -> None:
    with pytest.raises(Refused) as refused:
        panel().review(context(), body)
    assert refused.value.status == status


def test_review_refuses_a_viewer_and_maps_store_errors() -> None:
    viewer = replace(context(), role="viewer")
    with pytest.raises(Refused) as denied:
        panel().review(viewer, {"name": CHURN})
    assert denied.value.status == 403
    work = FakeWork()
    work.error = WorkConflictError("sp-conflict")
    with pytest.raises(Refused) as conflict:
        panel(work=work).review(context(), {"name": CHURN})
    assert conflict.value.status == 409
    work.error = WorkError("work-read-only")
    with pytest.raises(Refused) as readonly:
        panel(work=work).review(context(), {"name": CHURN})
    assert readonly.value.status == 403
    assert "review" in PANEL.writes()
    assert PANEL.writes()["review"].role == "operator"


def test_monitoring_states_keep_the_heaviest_per_name() -> None:
    rows = [{"name": "a", "state": "ok"}, {"name": "a", "state": "critical"}, {"name": "b", "state": "attention"}]
    assert models.monitoring_states(rows) == {"a": "critical", "b": "attention"}
    mixed = [{"name": "a", "state": "ok"}, {"name": "a", "state": "unknown"}, {"name": "b", "state": "unknown"},
             {"name": "b", "state": "attention"}]  # fmt: skip
    assert models.monitoring_states(mixed) == {"a": "unknown", "b": "attention"}


# -- on behalf of the user: the registry is read through the SDK with the caller's own token -------------------


class FakeWorkspace:
    """The SDK surface ``SdkRegistryClient`` reads, over the same registry the MLflow fake serves."""

    def __init__(self, client: FakeClient, *, rest_fails: bool = False) -> None:
        self.client = client
        self.rest_fails = rest_fails
        self.registered_models = SimpleNamespace(list=self._list, get=self._get)
        self.model_versions = SimpleNamespace(list=self._versions, get=self._version)
        self.api_client = SimpleNamespace(do=self._do)

    def _info(self, name: str) -> SimpleNamespace:
        model = self.client.models[name]
        aliases = [SimpleNamespace(alias_name=a, version_num=v) for a, v in model.aliases.items()]
        return SimpleNamespace(full_name=name, aliases=aliases)

    def _list(self) -> list[SimpleNamespace]:
        return [self._info(n) for n in self.client.models]

    def _get(self, name: str) -> SimpleNamespace:
        if name not in self.client.models:
            msg = f"RESOURCE_DOES_NOT_EXIST: {name}"
            raise LookupError(msg)
        return self._info(name)

    def _versions(self, name: str) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(version=int(v.version), run_id=v.run_id)
            for v in self.client.search_model_versions(f"name = '{name}'")
        ]

    def _version(self, name: str, version: int) -> SimpleNamespace:
        found = self.client.versions[name, version]
        return SimpleNamespace(version=int(found.version), run_id=found.run_id)

    def _do(self, _method: str, path: str, query: dict[str, str]) -> dict[str, Any]:
        if self.rest_fails:
            msg = "denied"
            raise PermissionError(msg)
        name = query["name"]
        pairs = lambda tags: [{"key": k, "value": v} for k, v in tags.items()]  # noqa: E731
        if path.endswith("registered-models/get"):
            return {"registered_model": {"tags": pairs(self.client.models[name].tags)}}
        return {"model_version": {"tags": pairs(self.client.versions[name, int(query["version"])].tags)}}


def obo(token: str = "tok") -> PortalContext:  # noqa: S107
    return replace(context(), config=replace(context().config, profile=None), token=token)


def obo_panel(monkeypatch: pytest.MonkeyPatch, workspace: FakeWorkspace, seen: list[str] | None = None) -> Models:
    def build(ctx: PortalContext) -> FakeWorkspace:
        (seen if seen is not None else []).append(str(ctx.token))
        return workspace

    monkeypatch.setattr("bricksmith.portal.panels.bi.workspace_client", build)
    return Models(None, lambda _ctx: None, lambda _ctx: FakeWork())  # type: ignore[arg-type,return-value]


def test_on_behalf_of_needs_no_profile() -> None:
    assert PANEL.available(obo()) is None
    assert "no profile" in (Models().available(context_without_token()) or "")


def context_without_token() -> PortalContext:
    return replace(context(), config=replace(context().config, profile=None))


def test_on_behalf_of_rows_match_the_local_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    local = panel(None)
    remote = obo_panel(monkeypatch, FakeWorkspace(fake_client()))
    assert remote.list(obo(), {}) == {**local.list(context(), {}), "writes_off": APP_WRITES}  # only the App says it
    assert remote.detail(obo(), {"name": CHURN}) == local.detail(context(), {"name": CHURN})
    assert remote.summary(obo()) == local.summary(context())


def test_on_behalf_of_builds_one_registry_per_call_for_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    remote = obo_panel(monkeypatch, FakeWorkspace(fake_client()), seen)
    remote.list(obo("alice"), {})
    remote.list(obo("bob"), {})
    assert seen == ["alice", "bob"]  # nothing is cached across callers


def test_on_behalf_of_a_missing_model_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    remote = obo_panel(monkeypatch, FakeWorkspace(fake_client()))
    with pytest.raises(Refused) as missing:
        remote.detail(obo(), {"name": f"{SCOPE}.nope"})
    assert missing.value.status == 404


def test_on_behalf_of_keeps_the_models_when_the_tags_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    remote = obo_panel(monkeypatch, FakeWorkspace(fake_client(), rest_fails=True))
    assert [m["name"] for m in remote.list(obo(), {})["models"]] == [CHURN, LTV]
    found = remote.detail(obo(), {"name": CHURN})
    assert found["aliases"] == {"challenger": 3, "champion": 2}
    assert found["history"] == {"challenger": [], "champion": []}
