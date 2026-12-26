"""The names the palette searches and the account: from kept answers alone, per person, with no read of any source."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work.models import SpecSummary
from tests.unit.portal.test_portal_home_now import BEARER, CONFIG, HOST, TOKEN, Sources
from tests.unit.portal.test_portal_jobsource import job

if TYPE_CHECKING:
    from pathlib import Path

SECRET = "watering-can"  # noqa: S105 - invented, inside the error text of the fakes


class Work:
    """A work source that counts its listings."""

    def __init__(self) -> None:
        self.calls, self.failing = 0, False
        self.rows = [SpecSummary("7", "Label the seed drawers"), SpecSummary("8", "Old", phase="archive")]

    def specs(self) -> list[SpecSummary]:
        self.calls += 1
        if self.failing:
            msg = f"https://ana:{SECRET}@seeds.invalid refused"
            raise RuntimeError(msg)
        return self.rows

    def waiting(self) -> list[Any]:
        return []


class Kept(Sources):
    """The sources of Home's tests, with a Tasks panel beside them."""

    def __init__(self, project: Path, monkeypatch: pytest.MonkeyPatch, config: PortalConfig = CONFIG) -> None:
        super().__init__(project, monkeypatch)
        self.specs = Work()
        self.panels = [*self.panels, Tasks(cast("Any", self.specs))]
        self.registry = Registry(self.panels)
        self.ctx = PortalContext(project, config, identity="ana@example.com")
        self.api.jobs = [job(1, "Water the beds", None)]
        self.api.runs = {1: []}

    @property
    def all_reads(self) -> tuple[int, ...]:
        return (*self.reads, self.specs.calls)


@pytest.fixture(autouse=True)
def _profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One profile, ``free``, on this machine."""
    path = tmp_path / "databrickscfg"
    path.write_text("[free]\nhost = https://seeds.invalid\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(path))


def _client(kept: Kept, config: PortalConfig = CONFIG, **options: Any) -> TestClient:  # noqa: ANN401
    session = None if options.get("on_behalf_of") else Session(TOKEN)
    app = create_portal(
        kept.registry, project=kept.project, config=config, allowed_hosts=(HOST,), session=session, **options
    )
    return TestClient(app, base_url=f"http://{HOST}")


def _portal(client: TestClient) -> Any:  # noqa: ANN401 - the portal behind the app
    return cast("Any", client.app).state.portal


def _kinds(client: TestClient, headers: dict[str, str] = BEARER) -> dict[str, dict[str, Any]]:
    found = client.get("/api/find", headers=headers)
    assert found.status_code == 200
    assert SECRET not in found.text
    return {kind["kind"]: kind for kind in found.json()["kinds"]}


def _fill(client: TestClient) -> None:
    """Compute the summaries of the local caller, as the panel list does."""
    _portal(client).summaries.panels_wait = 60
    assert client.get("/api/panels", headers=BEARER).status_code == 200


def test_before_any_read_no_kind_is_read_and_nothing_is_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    found = _kinds(_client(kept))
    assert [(k, v["read"], v["panel"]) for k, v in found.items()] == [
        ("specs", "no", "tasks"),
        ("jobs", "no", "jobs"),
        ("datasets", "no", "stability"),
    ]
    assert kept.all_reads == (0, 0, 0, 0)


def test_each_kind_lists_what_was_kept_and_reads_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    client = _client(kept)
    _fill(client)
    before = kept.all_reads
    found = _kinds(client)
    assert _kinds(client) == found
    assert kept.all_reads == before
    assert found["specs"]["items"] == [{"id": "7", "name": "Label the seed drawers"}]  # an archived spec is not open
    assert found["jobs"]["items"] == [{"id": 1, "name": "Water the beds", "href": "#/jobs/1"}]
    assert found["jobs"]["cap"] == 0
    assert found["datasets"]["items"] == [{"id": "beds", "name": "beds", "note": "Soil"}]
    assert {v["behind"] for v in found.values()} == {False}


def test_a_capped_job_list_says_its_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    kept.api.jobs = [job(n, f"Bed {n}", None) for n in range(60)]
    kept.api.runs = {n: [] for n in range(60)}
    client = _client(kept)
    _fill(client)
    found = _kinds(client)["jobs"]
    assert (len(found["items"]), found["cap"]) == (50, 50)


def test_a_failed_read_and_a_failed_read_after_a_good_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    client = _client(kept)
    _fill(client)
    monkeypatch.setattr(kept.api, "list", kept.fail)
    kept.failing = kept.specs.failing = True
    who = _portal(client).local.email
    answers = _portal(client).answers
    ctx = PortalContext(kept.project, CONFIG, identity=who, answers=answers)
    for panel in kept.panels:
        kept.registry.summary(panel, ctx)
    after = _kinds(client)
    assert {k: (v["read"], v["behind"], len(v["items"])) for k, v in after.items()} == {
        "specs": ("yes", True, 1),
        "jobs": ("yes", True, 1),
        "datasets": ("yes", True, 1),
    }
    other = _client(kept)  # a portal that never read well
    for panel in kept.panels:
        kept.registry.summary(panel, PortalContext(kept.project, CONFIG, identity=who, answers=_portal(other).answers))
    assert {v["read"] for v in _kinds(other).values()} == {"failed"}


def test_not_set_up_wrongly_set_and_not_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    none = _kinds(_client(kept, PortalConfig()))
    assert (none["jobs"]["read"], none["datasets"]["read"]) == ("unset", "unset")
    wrong = PortalConfig(profile="free", warehouse="wh1", tables={"monitoring": {"scope": SECRET}})
    assert _kinds(_client(kept, wrong))["datasets"] == {
        "kind": "datasets",
        "panel": "stability",
        "title": "Stability",
        "read": "wrong",
    }
    kept.registry = Registry([p for p in kept.panels if p.id != "jobs"])
    assert list(_kinds(_client(kept))) == ["specs", "datasets"]
    assert kept.all_reads == (0, 0, 0, 0)


def test_an_answer_of_another_shape_fails_that_kind_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    client = _client(kept)
    _fill(client)
    portal = _portal(client)
    portal.answers.run("jobs", portal.local.email, lambda: {"other": SECRET})
    found = _kinds(client)
    assert found["jobs"]["read"] == "failed"
    assert found["specs"]["read"] == "yes"


def _person(email: str) -> dict[str, str]:
    return {"x-forwarded-email": email, "x-forwarded-access-token": f"token-of-{email}"}


def test_two_people_at_once_never_get_each_others_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    client = _client(kept, on_behalf_of=True)
    portal = _portal(client)
    for name in ("ana", "bo"):
        ctx = portal.context(portal.access.identity(f"{name}@example.com", "t", on_behalf_of=True), "t")
        kept.specs.rows = [SpecSummary("1", f"Only {name}")]
        kept.registry.summary(cast("Any", kept.registry.get("tasks")), ctx)

    def ask(name: str) -> tuple[list[str], str]:
        headers = _person(f"{name}@example.com")
        titles = [i["name"] for i in _kinds(client, headers)["specs"]["items"]]
        return titles, client.get("/api/account", headers=headers).json()["login"]

    with ThreadPoolExecutor(8) as pool:
        for name, (titles, login) in zip(["ana", "bo"] * 20, pool.map(ask, ["ana", "bo"] * 20), strict=True):
            assert (titles, login) == ([f"Only {name}"], f"{name}@example.com")
    assert _kinds(client, _person("cy@example.com"))["specs"]["read"] == "no"
    assert client.get("/api/find").status_code == 401
    assert client.get("/api/account").status_code == 401


def test_the_account_says_who_how_and_the_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    client = _client(kept)
    local = _portal(client).local
    assert client.get("/api/account", headers=BEARER).json() == {
        "name": local.name,
        "login": local.email,
        "profile": {"state": "set", "name": "free"},
        "on_behalf_of": False,
    }
    assert client.get("/api/account", headers=BEARER).status_code == 200
    assert client.get("/api/account").status_code == 401
    none = _client(kept, PortalConfig()).get("/api/account", headers=BEARER).json()
    assert none["profile"] == {"state": "unset"}
    wrong = _client(kept, PortalConfig(profile=SECRET)).get("/api/account", headers=BEARER)
    assert wrong.json()["profile"] == {"state": "wrong"}
    assert SECRET not in wrong.text
    assert kept.all_reads == (0, 0, 0, 0)


def test_the_panel_list_never_carries_a_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Kept(tmp_path, monkeypatch)
    client = _client(kept, on_behalf_of=True)
    headers = _person("ana@example.com")
    assert client.get("/api/panels", headers=headers).json()["person"] == ""
    assert client.get("/api/account", headers=headers).json()["on_behalf_of"] is True
