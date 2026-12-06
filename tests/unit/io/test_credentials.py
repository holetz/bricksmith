"""The credential chain answers from the first source that has a value and never leaks it."""

from __future__ import annotations

import base64
import subprocess
import sys
from types import SimpleNamespace

import pytest

from bricksmith.errors import MissingExtraError
from bricksmith.io import (
    CredentialChain,
    CredentialSource,
    EnvSource,
    KeyringSource,
    Redactor,
    SecretError,
    SecretRef,
    WorkspaceSource,
    chain_resolver,
)
from bricksmith.io.secrets import resolve_params

VALUE = "cv-71d2-synthetic"
REF = SecretRef("app", "db-password")


class NotFoundError(Exception):
    """Stands in for the SDK's not-found error (matched by class name)."""


class PermissionDeniedError(Exception):
    """Stands in for any other SDK failure."""


class FakeSecrets:
    def __init__(self, values: dict[tuple[str, str], str], error: Exception | None = None) -> None:
        self.values = values
        self.error = error

    def get_secret(self, *, scope: str, key: str) -> SimpleNamespace:
        if self.error is not None:
            raise self.error
        if (scope, key) not in self.values:
            msg = f"{scope}/{key} missing"
            raise NotFoundError(msg)
        return SimpleNamespace(value=base64.b64encode(self.values[scope, key].encode()).decode())


class FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[service, username] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.store[service, username]


class BrokenKeyring(FakeKeyring):
    def get_password(self, service: str, username: str) -> str | None:
        msg = f"no backend; asked for {service}/{username} with {VALUE}"
        raise RuntimeError(msg)


def sources(
    workspace: dict[tuple[str, str], str] | None = None,
    keyring: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[WorkspaceSource, KeyringSource, EnvSource]:
    backend = FakeKeyring()
    for username, value in (keyring or {}).items():
        backend.store["bricksmith", username] = value
    return (
        WorkspaceSource(FakeSecrets(workspace or {})),
        KeyringSource(backend=backend),
        EnvSource(env or {}),
    )


def test_the_first_source_with_a_value_wins_in_declared_order() -> None:
    workspace, keyring, env = sources(
        workspace={("app", "db-password"): "from-workspace"},
        keyring={"app/db-password": "from-keyring"},
        env={"BRICKSMITH_SECRET_APP__DB_PASSWORD": "from-env"},
    )
    assert chain_resolver(workspace, keyring, env).resolve(REF) == "from-workspace"
    assert chain_resolver(keyring, workspace, env).resolve(REF) == "from-keyring"
    assert chain_resolver(env, keyring, workspace).resolve(REF) == "from-env"


def test_missing_sources_fall_through_to_the_next() -> None:
    workspace, keyring, env = sources(env={"BRICKSMITH_SECRET_APP__DB_PASSWORD": VALUE})
    chain = chain_resolver(workspace, keyring, env)
    assert chain.resolve("secret:app/db-password") == VALUE
    assert chain.which("app/db-password") == "env"


def test_failing_sources_fall_through_and_are_named_without_values() -> None:
    chain = chain_resolver(
        WorkspaceSource(FakeSecrets({}, error=PermissionDeniedError(f"denied {VALUE}"))),
        KeyringSource(backend=BrokenKeyring()),
        EnvSource({}),
    )
    with pytest.raises(SecretError) as caught:
        chain.resolve(REF)
    message = caught.value.message
    assert "secret:app/db-password not found" in message
    assert "workspace: workspace lookup failed (PermissionDeniedError)" in message
    assert "keyring: keyring get_password failed (RuntimeError)" in message
    assert "env: missing" in message
    assert VALUE not in message


def test_a_failing_source_does_not_block_a_later_value() -> None:
    chain = chain_resolver(
        KeyringSource(backend=BrokenKeyring()), EnvSource({"BRICKSMITH_SECRET_APP__DB_PASSWORD": VALUE})
    )
    assert chain.resolve(REF) == VALUE


def test_returned_values_are_redacted_everywhere() -> None:
    redactor = Redactor()
    _, keyring, _ = sources(keyring={"app/db-password": VALUE})
    chain = chain_resolver(keyring, redactor=redactor)
    assert chain.redactor is redactor
    assert chain(REF) == VALUE
    assert redactor.scrub(f"connect failed with {VALUE}") == "connect failed with <redacted>"
    assert VALUE not in repr(chain)
    assert VALUE not in repr(keyring)
    assert repr(chain) == "CredentialChain(keyring)"


def test_the_chain_is_a_secret_resolver() -> None:
    _, _, env = sources(env={"BRICKSMITH_SECRET_APP__DB_PASSWORD": VALUE})
    redactor = Redactor()
    resolved = resolve_params({"password": "secret:app/db-password", "user": "svc"}, chain_resolver(env), redactor)
    assert resolved == {"password": VALUE, "user": "svc"}
    assert redactor.scrub(VALUE) == "<redacted>"


def test_sources_meet_the_protocol() -> None:
    for source in sources():
        assert isinstance(source, CredentialSource)


def test_env_variable_names_are_deterministic() -> None:
    env = EnvSource({})
    assert env.variable(SecretRef("my.scope", "api-key")) == "BRICKSMITH_SECRET_MY_SCOPE__API_KEY"
    assert EnvSource({}, prefix="APP_").variable(REF) == "APP_APP__DB_PASSWORD"
    assert EnvSource({"BRICKSMITH_SECRET_APP__DB_PASSWORD": ""}).lookup(REF) is None


def test_env_reads_the_process_environment_at_lookup_time(monkeypatch: pytest.MonkeyPatch) -> None:
    env = EnvSource()
    assert env.lookup(REF) is None
    monkeypatch.setenv("BRICKSMITH_SECRET_APP__DB_PASSWORD", VALUE)
    assert env.lookup(REF) == VALUE


def test_workspace_unreadable_value_is_an_error_without_the_value() -> None:
    class Garbled:
        def get_secret(self, *, scope: str, key: str) -> SimpleNamespace:  # noqa: ARG002 - fake signature
            return SimpleNamespace(value="!!not-base64!!")

    with pytest.raises(SecretError, match="unreadable"):
        WorkspaceSource(Garbled()).lookup(REF)


def test_keyring_store_and_delete() -> None:
    backend = FakeKeyring()
    keyring = KeyringSource(service="demo", backend=backend)
    keyring.store(REF, VALUE)
    assert backend.store == {("demo", "app/db-password"): VALUE}
    assert keyring.lookup(REF) == VALUE
    assert keyring.delete(REF) is True
    assert keyring.delete(REF) is False
    with pytest.raises(SecretError, match="empty"):
        keyring.store(REF, "")


def test_a_chain_needs_a_source() -> None:
    with pytest.raises(SecretError, match="at least one source"):
        CredentialChain(())


def test_missing_keyring_package_names_the_extra_and_falls_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)
    keyring = KeyringSource()
    with pytest.raises(MissingExtraError, match=r"bricksmith\[keyring\]"):
        keyring.lookup(REF)
    chain = chain_resolver(keyring, EnvSource({"BRICKSMITH_SECRET_APP__DB_PASSWORD": VALUE}))
    assert chain.resolve(REF) == VALUE


PROBE = """
import sys
import bricksmith, bricksmith.io, bricksmith.io.credentials
assert "keyring" not in sys.modules, "keyring imported eagerly"
"""


def test_imports_stay_free_of_keyring() -> None:
    result = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
