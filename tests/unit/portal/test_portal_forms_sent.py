"""The forms of Genie, Models and Quality write once: over the project's real launcher and a made store."""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.cache import ReadCache
from bricksmith.app.guards import Refused
from bricksmith.mlops.store import ModelStore
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.models import Models
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work.cli import QuenchingCliSource
from tests.fixtures.portal_work import made_store, store_template  # noqa: F401 - fixtures
from tests.unit.portal.test_portal_genie import FakeApi
from tests.unit.portal.test_portal_models import CHURN, LTV, SCOPE, fake_client

if TYPE_CHECKING:
    from pathlib import Path

    from tests.fixtures.portal_work import MadeStore

HOST, TOKEN = "127.0.0.1:9000", "t" * 40
FORMS = ("genie", "models", "quality")
ROUTES = {"genie": "genie/triage", "models": "models/review", "quality": "quality/gap-spec"}
GENIE = {"space": "s1", "conversation": "c1", "message": "m1", "class": "source-field", "decision": "fix"}
#: A form of each panel, the same form changed, and one the panel refuses before it writes.
BODIES: dict[str, tuple[dict[str, str], dict[str, str], dict[str, str]]] = {
    "genie": (GENIE, {**GENIE, "note": "Another note."}, {**GENIE, "class": "nope"}),
    "models": ({"name": CHURN, "reason": "Drift."}, {"name": LTV, "reason": "Drift."}, {"name": "main.other.stray"}),
    "quality": ({"evidence": "c1"}, {"evidence": "t1"}, {"evidence": "none"}),
}
QUALITY = {
    "dimensions": ["completeness", "timeliness"],
    "ledger": "ledger.json",
    "evidence": [
        {"id": "c1", "dimension": "completeness", "kind": "check", "ref": "no_nulls", "dataset": "sales"},
        {"id": "t1", "dimension": "timeliness", "kind": "freshness", "ref": "sales_fresh", "max_age_days": 2},
    ],
}


@dataclass
class Portal:
    """The three panels over one store, as routes and as the writes they declare."""

    store: MadeStore
    config: PortalConfig
    client: TestClient
    panels: dict[str, Any]
    work: QuenchingCliSource
    log: Path

    def run(self, panel: str, body: dict[str, Any], identity: str = "ana@example.com") -> Any:  # noqa: ANN401
        ctx = PortalContext(self.store.root, self.config, identity=identity, role="operator")
        return self.panels[panel].writes()[ROUTES[panel].split("/")[1]].run(ctx, body)

    def send(self, panel: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        answer = self.client.post(f"/api/panels/{ROUTES[panel]}", json=body)
        return answer.status_code, answer.json()

    def specs(self) -> int:
        return len(self.work.specs())

    def rows(self) -> int:
        return len(self.log.read_text(encoding="utf-8").splitlines()) if self.log.is_file() else 0


@pytest.fixture
def portal(made_store: MadeStore) -> Portal:  # noqa: F811
    root = made_store.root
    (root / "ledger.json").write_text(json.dumps([]))
    log = root / "triage.jsonl"
    config = PortalConfig(
        tables={"genie": {"triage_path": str(log)}, "models": {"scopes": [SCOPE]}, "quality": QUALITY}
    )
    work = QuenchingCliSource(root, launcher=made_store.launcher)
    panels: dict[str, Any] = {
        "genie": Genie(api=FakeApi(), work=work),
        "models": Models(StoreRegistry(ModelStore(fake_client())), lambda _ctx: {}, lambda _ctx: work),
        "quality": Quality(lambda _ctx: work, lambda: dt.date(2026, 12, 26)),
    }
    access = Access(local_author="ana@example.com")
    app = create_portal(Registry(list(panels.values())), project=root, config=config, allowed_hosts=(HOST,),
                        session=Session(TOKEN), cache=ReadCache(), access=access)  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}", headers={"authorization": f"Bearer {TOKEN}"})
    return Portal(made_store, config, client, panels, work, log)


@pytest.mark.parametrize("panel", FORMS)
def test_a_form_sent_twice_or_at_once_creates_one_spec(portal: Portal, panel: str) -> None:
    before, form = portal.specs(), {**BODIES[panel][0], "form_key": "k1"}
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: portal.send(panel, form), range(2))
    assert first[0] == 200, first
    assert second == first
    assert portal.send(panel, form) == first
    assert portal.specs() == before + 1
    assert portal.rows() == (1 if panel == "genie" else 0)


@pytest.mark.parametrize("panel", FORMS)
def test_another_person_another_key_or_no_key_writes(portal: Portal, panel: str) -> None:
    before = portal.specs()
    form, changed, _ = BODIES[panel]
    portal.run(panel, {**form, "form_key": "k"})
    portal.run(panel, {**form, "form_key": "k"}, identity="bo@example.com")
    assert portal.specs() == before + 2
    portal.run(panel, {**changed, "form_key": "k2"})  # the form changed after a success has a key of its own
    assert portal.specs() == before + 3
    with pytest.raises(Refused, match="already sent with another text") as refused:
        portal.run(panel, {**changed, "form_key": "k"})
    assert (refused.value.status, portal.specs()) == (409, before + 3)
    portal.run(panel, form)
    portal.run(panel, form)
    assert portal.specs() == before + 5


@pytest.mark.parametrize("panel", FORMS)
def test_refused_forms_leave_the_finished_ones_remembered(portal: Portal, panel: str) -> None:
    before = portal.specs()
    form, changed, wrong = BODIES[panel]
    first = portal.run(panel, {**form, "form_key": "a"})
    for n in range(500):
        with pytest.raises(Refused):
            portal.run(panel, {**wrong, "form_key": f"no-{n}"})
    portal.run(panel, {**changed, "form_key": "b"})
    assert portal.run(panel, {**form, "form_key": "a"}) == first
    assert portal.specs() == before + 2
    portal.run(panel, {**changed, "form_key": "no-0"})  # a refused form holds neither its key nor its text
    assert portal.specs() == before + 3


@pytest.mark.parametrize("panel", FORMS)
def test_a_key_that_is_no_key_is_refused(portal: Portal, panel: str) -> None:
    before = portal.specs()
    for key in ("", "k" * 101, 7):
        with pytest.raises(Refused, match="form_key is a text"):
            portal.run(panel, {**BODIES[panel][0], "form_key": key})
    assert portal.specs() == before


@pytest.mark.parametrize("key", ["k", None])
def test_a_captured_fix_that_could_not_be_logged_is_said_and_not_captured_again(
    portal: Portal, key: str | None
) -> None:
    portal.log.touch(mode=0o400)  # the log can be read and not written
    before, form = portal.specs(), {**GENIE, **({"form_key": key} if key else {})}
    status, answer = portal.send("genie", form)
    assert status == 500
    assert f"Spec #{before + 1} was captured, but the triage log could not be written" in answer["error"]
    assert str(portal.store.root) not in answer["error"]
    assert portal.specs() == before + 1
    if key:
        assert portal.send("genie", form) == (status, answer)
        assert portal.specs() == before + 1
