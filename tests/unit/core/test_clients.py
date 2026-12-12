"""Clients are lazy, injectable and per instance; invalid input never reaches a provider."""

from __future__ import annotations

import pytest

from bricksmith import clients as clients_module
from bricksmith.clients import Clients, import_extra
from bricksmith.context import ExecutionContext, resolve_context
from bricksmith.errors import ConfigError, MissingExtraError, ValidationError
from bricksmith.params import parse_window


def test_fakes_are_created_lazily_once_per_instance() -> None:
    calls: list[str] = []
    ctx = resolve_context(environ={})

    def fake(context: ExecutionContext) -> object:
        calls.append(context.environment)
        return object()

    clients = Clients(ctx, {"spark": fake})
    assert calls == []
    assert clients.spark() is clients.spark()
    assert calls == ["free"]
    other = Clients(ctx, {"spark": fake})
    assert other.spark() is not clients.spark()


def test_secrets_and_io_derive_from_injected_workspace() -> None:
    class Workspace:
        secrets = "S"
        files = "F"

    clients = Clients(resolve_context(environ={}), {"workspace": lambda _: Workspace()})
    assert (clients.secrets(), clients.io()) == ("S", "F")


def test_unknown_kind_rejected() -> None:
    with pytest.raises(ConfigError):
        Clients(resolve_context(environ={}), {"bogus": lambda _: object()})


def test_missing_extra_names_the_extra() -> None:
    with pytest.raises(MissingExtraError, match=r"bricksmith\[sdk\]"):
        import_extra("bricksmith_not_installed_module", "sdk")


def test_invalid_input_fails_before_any_client_is_created() -> None:
    created: list[str] = []
    ctx = resolve_context(environ={})
    clients = Clients(ctx, {"spark": lambda _: created.append("spark")})
    with pytest.raises(ValidationError, match="start"):
        parse_window(start="2026-01-01")
    assert clients is not None
    assert created == []


def test_cluster_compute_clears_serverless_inherited_from_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    # A profile may carry serverless_compute_id=auto; Connect refuses a config with both compute kinds.
    class Config:
        # Mirrors the SDK: attributes live in one dict and assignment stringifies, so None becomes "None".
        def __init__(self) -> None:
            self._inner: dict[str, str] = {"serverless_compute_id": "auto"}

        def as_dict(self) -> dict[str, str]:
            return self._inner

        def __getattr__(self, name: str) -> str | None:
            return self.__dict__["_inner"].get(name)

        def __setattr__(self, name: str, value: object) -> None:
            if name == "_inner":
                object.__setattr__(self, name, value)
            else:
                self._inner[name] = str(value)

    seen: list[Config] = []

    class Builder:
        def sdkConfig(self, config: Config) -> Builder:  # noqa: N802 - mirrors the Connect builder
            seen.append(config)
            return self

        def getOrCreate(self) -> str:  # noqa: N802 - mirrors the Connect builder
            return "session"

    class Connect:
        class DatabricksSession:
            builder = Builder()

    monkeypatch.setattr(clients_module, "_sdk_config", lambda _: Config())
    monkeypatch.setattr(clients_module, "import_extra", lambda *_: Connect)
    ctx = resolve_context(environ={}, compute="cluster:0000-000000-synthetic")
    assert Clients(ctx).spark() == "session"
    assert (seen[0].cluster_id, seen[0].serverless_compute_id) == ("0000-000000-synthetic", None)


def test_a_job_task_in_the_runtime_uses_the_ambient_session_and_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    context = resolve_context(environ={})
    assert not clients_module._in_runtime(context)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    monkeypatch.setenv("DATABRICKS_RUNTIME_VERSION", "client.4.0")
    assert clients_module._in_runtime(context)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    selected = resolve_context(environ={"BRICKSMITH_FREE_PROFILE": "free"})
    assert not clients_module._in_runtime(selected)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001


class _FakeMlflow:
    """Stand-in for the mlflow module that records how its client was built."""

    built: list[tuple[str, str]]

    def __init__(self) -> None:
        self.built = []

    def MlflowClient(self, *, tracking_uri: str, registry_uri: str) -> str:  # noqa: N802
        self.built.append((tracking_uri, registry_uri))
        return "client"


@pytest.fixture
def fake_mlflow(monkeypatch: pytest.MonkeyPatch) -> _FakeMlflow:
    fake = _FakeMlflow()
    monkeypatch.setattr(clients_module, "import_extra", lambda *_: fake)
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    monkeypatch.delenv("DATABRICKS_RUNTIME_VERSION", raising=False)
    return fake


HOST_CONTEXT = ExecutionContext("free", host="https://a.cloud.databricks.com")


def test_tracking_refuses_a_host_only_context_when_the_environment_names_no_workspace(fake_mlflow: _FakeMlflow) -> None:
    with pytest.raises(ConfigError, match=r"https://a\.cloud\.databricks\.com"):
        Clients(HOST_CONTEXT).tracking()
    assert fake_mlflow.built == []


@pytest.mark.parametrize(
    "exported", ["https://b.cloud.databricks.com", "not a host", "https://user:secret@a.cloud.databricks.com"]
)
def test_tracking_refuses_a_host_only_context_when_the_exported_host_differs(
    monkeypatch: pytest.MonkeyPatch, fake_mlflow: _FakeMlflow, exported: str
) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", exported)
    with pytest.raises(ConfigError) as caught:
        Clients(HOST_CONTEXT).tracking()
    assert "secret" not in str(caught.value)
    assert fake_mlflow.built == []


@pytest.mark.parametrize(
    "exported",
    ["https://a.cloud.databricks.com", "HTTPS://A.cloud.databricks.com/", " https://a.cloud.databricks.com "],
)
def test_tracking_accepts_a_host_only_context_when_the_exported_host_is_the_same(
    monkeypatch: pytest.MonkeyPatch, fake_mlflow: _FakeMlflow, exported: str
) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", exported)
    assert Clients(HOST_CONTEXT).tracking() == "client"
    assert fake_mlflow.built == [("databricks", "databricks-uc")]


def test_tracking_refuses_a_context_with_neither_profile_nor_host(fake_mlflow: _FakeMlflow) -> None:
    with pytest.raises(ConfigError, match="no profile or workspace host"):
        Clients(resolve_context(environ={})).tracking()
    assert fake_mlflow.built == []


def test_tracking_builds_for_a_profile_and_for_the_runtime(
    monkeypatch: pytest.MonkeyPatch, fake_mlflow: _FakeMlflow
) -> None:
    monkeypatch.setattr(clients_module, "require_profile_defined", lambda *_: None)
    Clients(ExecutionContext("free", profile="free")).tracking()
    monkeypatch.setenv("DATABRICKS_RUNTIME_VERSION", "client.4.0")
    Clients(resolve_context(environ={})).tracking()
    assert fake_mlflow.built == [("databricks://free", "databricks-uc://free"), ("databricks", "databricks-uc")]
