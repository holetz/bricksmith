"""``bricksmith credentials``: store, locate and delete a local credential on a fake keyring; no value is printed."""

from __future__ import annotations

import io
import json

import pytest

from bricksmith.cli.groups import GROUPS
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK
from bricksmith.io import cli

VALUE = "cli-cred-4be1-synthetic"


class FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[service, username] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.store[service, username]


@pytest.fixture
def keyring(monkeypatch: pytest.MonkeyPatch) -> FakeKeyring:
    backend = FakeKeyring()
    monkeypatch.setattr(cli, "BACKEND", backend)
    monkeypatch.delenv("BRICKSMITH_SECRET_APP__TOKEN", raising=False)
    return backend


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_the_group_is_registered() -> None:
    assert "bricksmith.io.cli" in GROUPS


def test_set_stores_the_stdin_value_and_never_echoes_it(
    keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(VALUE + "\n"))
    code, out = run(capsys, "credentials", "set", "app/token")
    assert code == EXIT_OK
    assert keyring.store == {("bricksmith", "app/token"): VALUE}
    assert "stored secret:app/token in keyring service bricksmith" in out
    assert VALUE not in out


def test_set_refuses_an_empty_value(
    keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    code, out = run(capsys, "credentials", "set", "app/token")
    assert code != EXIT_OK
    assert "empty" in out
    assert keyring.store == {}


def test_which_names_the_source_only(
    keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run(capsys, "credentials", "which", "app/token", "--json")
    assert code == EXIT_CONFIG
    assert json.loads(out)["found"] is False
    monkeypatch.setenv("BRICKSMITH_SECRET_APP__TOKEN", VALUE)
    code, out = run(capsys, "credentials", "which", "secret:app/token")
    assert (code, out.strip()) == (EXIT_OK, "secret:app/token is answered by env")
    keyring.store["bricksmith", "app/token"] = VALUE
    code, out = run(capsys, "credentials", "which", "app/token", "--json")
    assert code == EXIT_OK
    assert json.loads(out) == {"found": True, "ref": "secret:app/token", "source": "keyring"}
    assert VALUE not in out


def test_delete_removes_the_credential(keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]) -> None:
    keyring.store["other", "app/token"] = VALUE
    code, out = run(capsys, "credentials", "delete", "app/token", "--service", "other")
    assert (code, out.strip()) == (EXIT_OK, "deleted secret:app/token from keyring service other")
    assert keyring.store == {}
    code, out = run(capsys, "credentials", "delete", "app/token", "--service", "other")
    assert (code, out.strip()) == (EXIT_OK, "secret:app/token was not stored")
