"""Who reads ``bricksmith.toml`` as it is: a caller who may save, and nobody else; an assistant never does."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.cache import ReadCache
from bricksmith.portal.config import load
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal

if TYPE_CHECKING:
    from pathlib import Path

HOST = "portal.example"
CURRENT = "/api/panels/settings/current"
SAVE = "/api/panels/settings/save"
JSON = {"content-type": "application/json"}
HIDDEN = "hunter2-invented"
TEXT = f"""# mine
[portal]
profile = "free"
warehouse = "https://someone:{HIDDEN}@wh.example"

[portal.sessions]
opencode_url = "https://someone:{HIDDEN}@web.example"

[ai.providers.local]
kind = "openai"
base_url = "http://x"
model = "https://someone:{HIDDEN}@models.example"
"""
ROLES = {"viewer": ("readers",), "operator": ("operators",), "approver": ("approvers",)}


class People:
    """The workspace groups of each caller, by token; a test changes them while the portal runs."""

    def __init__(self) -> None:
        self.groups = {"tok-viewer": "readers", "tok-operator": "operators", "tok-approver": "approvers"}

    def __call__(self, token: str | None) -> list[str]:
        return [self.groups[token or ""]]


@pytest.fixture(autouse=True)
def _settings_access_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One profile, ``free``, on this machine."""
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))


def _project(root: Path, text: str = TEXT) -> Path:
    (root / "bricksmith.toml").write_text(text, encoding="utf-8")
    return root


def _client(root: Path, people: People | None = None, **options: Any) -> TestClient:  # noqa: ANN401
    access = Access(ROLES, groups_for=people) if people else Access()
    registry = Registry.load(builtins=("bricksmith.portal.panels.settings",), plugins=[])
    app = create_portal(
        registry, project=root, config=load(root), allowed_hosts=(HOST,), on_behalf_of=True, access=access,
        cache=ReadCache(), **options,
    )  # fmt: skip
    return TestClient(app, base_url=f"https://{HOST}")


def _as(who: str) -> dict[str, str]:
    return {EMAIL_HEADER: "ana@example.com", TOKEN_HEADER: f"tok-{who}", "origin": f"https://{HOST}"}


@pytest.mark.parametrize("who", ["viewer", "operator"])
def test_a_caller_who_may_not_save_reads_the_file_with_the_secrets_hidden(tmp_path: Path, who: str) -> None:
    answer = _client(_project(tmp_path), People()).get(CURRENT, headers=_as(who))
    assert answer.status_code == 200
    assert HIDDEN not in answer.text
    found = answer.json()
    assert found["hidden"] is True
    assert "# mine" in found["text"]
    assert "@web.example" in found["text"]
    assert (found["portal"]["profile"], found["portal"]["refresh_seconds"], found["restart"]) == ("free", 60, False)


def test_a_profile_this_machine_does_not_have_is_told_by_its_state(tmp_path: Path) -> None:
    client = _client(_project(tmp_path, f'[portal]\nprofile = "{HIDDEN}"\n'), People())
    found = client.get(CURRENT, headers=_as("viewer")).json()["portal"]
    assert (found["profile"], found["profile_state"]) == (None, "wrong")
    assert client.get(CURRENT, headers=_as("approver")).json()["portal"]["profile"] == HIDDEN


def test_an_approver_and_everybody_with_roles_off_read_the_file_as_it_is(tmp_path: Path) -> None:
    root = _project(tmp_path)
    for people in (People(), None):
        found = _client(root, people).get(CURRENT, headers=_as("approver")).json()
        assert (found["hidden"], found["text"]) == (False, TEXT)


def test_a_lower_role_never_gets_the_answer_kept_for_a_higher_one(tmp_path: Path) -> None:
    people = People()
    client = _client(_project(tmp_path), people)
    assert HIDDEN in client.get(CURRENT, headers=_as("approver")).text
    people.groups["tok-approver"] = "readers"  # the same person, now a viewer, while the answer is still kept
    assert HIDDEN not in client.get(CURRENT, headers=_as("approver")).text


def test_a_refused_save_gives_no_diff_and_no_text(tmp_path: Path) -> None:
    root = _project(tmp_path)
    client = _client(root, People())
    body = json.dumps({"refresh_seconds": 45, "dry_run": True})
    for who in ("viewer", "operator"):
        refused = client.post(SAVE, headers={**_as(who), **JSON}, content=body)
        assert refused.status_code == 403
        assert HIDDEN not in refused.text
    wrong = client.post(SAVE, headers={**_as("approver"), **JSON}, content=json.dumps({"ai_default": "nobody"}))
    assert (wrong.status_code, HIDDEN in wrong.text) == (422, False)
    panels = client.post(SAVE, headers={**_as("approver"), **JSON}, content=json.dumps({"panels": [HIDDEN]}))
    assert (panels.status_code, HIDDEN in panels.text) == (422, False)
    assert client.post(SAVE, headers={**_as("approver"), **JSON}, content=body).json()["changed"] is True
    assert (root / "bricksmith.toml").read_text(encoding="utf-8") == TEXT


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (TEXT + "[portal", "not be valid TOML"),  # cut while it was written
        (f'[portal]\nwarehouse = "https://someone:{HIDDEN}@wh.example\n', "not be valid TOML"),
        (TEXT + "\n[portal.brand]\naccent = 3\n", "accent must be"),
    ],
)
def test_a_file_that_does_not_load_keeps_its_secrets_from_a_viewer(tmp_path: Path, text: str, said: str) -> None:
    root = _project(tmp_path)
    client = _client(root, People())
    _project(root, text)
    answer = client.get(CURRENT, headers=_as("viewer"))
    assert said in answer.json()["problem"]
    assert HIDDEN not in answer.text
    assert HIDDEN not in client.get(CURRENT, headers=_as("approver")).json()["problem"]


def test_a_file_that_cannot_be_read_is_a_failure_and_never_an_empty_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = _project(tmp_path)
    client = _client(root, People())
    (root / "bricksmith.toml").write_bytes(HIDDEN.encode() + b"\xff\xfe")
    for who in ("viewer", "approver"):
        answer = client.get(CURRENT, headers=_as(who))
        assert (answer.status_code, answer.json()["error"]) == (503, "the read failed: UnicodeDecodeError")
    (root / "bricksmith.toml").unlink()
    gone = client.get(CURRENT, headers=_as("viewer")).json()
    assert (gone["exists"], gone["text"], gone["hidden"]) == (False, "", True)
    assert HIDDEN not in caplog.text


def test_the_assistant_never_reads_the_file_whoever_asks(tmp_path: Path) -> None:
    root = _project(tmp_path)
    for people in (People(), None):
        client = _client(root, people)
        app: Any = client.app
        portal, chat = app.state.portal, app.state.assistant
        who = portal.access.identity("ana@example.com", "tok-approver", on_behalf_of=True)
        said = chat.run_tool({"panel": "settings", "read": "current"}, portal.context(who, "tok-approver"))
        found = json.loads(said)
        assert "text" not in found
        assert "never given to the assistant" in found["left_out"]
        assert HIDDEN not in said
        assert "# mine" not in said
