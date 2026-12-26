"""The Databricks AI Gateway provider: explicit profile, SDK headers per request, serving-endpoints route."""

from __future__ import annotations

import configparser
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from bricksmith.ai import AITimeoutError, DatabricksGatewayProvider, Message
from bricksmith.ai.base import AISettingError
from bricksmith.ai.databricks import WorkspaceAuth, sdk_config
from bricksmith.errors import ConfigError, MissingExtraError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


@dataclass
class FakeResponse:
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    def read(self) -> bytes:
        return self.body

    def iter_lines(self) -> Iterator[bytes]:
        yield from self.body.splitlines(keepends=True)


@dataclass
class FakeTransport:
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def post(self, url: str, headers: Mapping[str, str], body: bytes, *, timeout: float) -> FakeResponse:
        assert json.loads(body)["model"] == "gateway-route"
        assert timeout > 0
        self.calls.append((url, dict(headers)))
        answer = {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        return FakeResponse(200, json.dumps(answer).encode())


class FakeConfig:
    """Stands in for databricks.sdk.core.Config: a host and a token that changes on every call."""

    def __init__(self, profile: str) -> None:
        self.profile = profile
        self.host = "https://ws.example.test/"
        self.calls = 0

    def authenticate(self) -> dict[str, str]:
        self.calls += 1
        return {"Authorization": f"Bearer token-{self.calls}"}


@pytest.mark.parametrize("profile", ["", "  ", "DEFAULT", "default"])
def test_missing_or_default_profile_is_refused(profile: str) -> None:
    with pytest.raises(ConfigError):
        DatabricksGatewayProvider(profile, model="gateway-route", config_factory=FakeConfig)


def test_calls_serving_endpoints_with_fresh_headers_each_time() -> None:
    built: list[str] = []

    def factory(profile: str) -> FakeConfig:
        built.append(profile)
        return FakeConfig(profile)

    transport = FakeTransport()
    provider = DatabricksGatewayProvider("dev", model="gateway-route", transport=transport, config_factory=factory)
    assert built == []  # nothing resolved before the first call
    messages = [Message("user", "hi")]
    provider.complete(messages)
    completion = provider.complete(messages)

    assert built == ["dev"]
    assert completion.usage.provider == "databricks"
    assert [url for url, _ in transport.calls] == ["https://ws.example.test/serving-endpoints/chat/completions"] * 2
    assert [h["Authorization"] for _, h in transport.calls] == ["Bearer token-1", "Bearer token-2"]


def test_endpoint_base_overrides_the_workspace_route() -> None:
    transport = FakeTransport()
    provider = DatabricksGatewayProvider(
        "dev",
        model="gateway-route",
        endpoint_base="https://gateway.example.test/v1",
        transport=transport,
        config_factory=FakeConfig,
    )
    provider.complete([Message("user", "hi")])
    assert transport.calls[0][0] == "https://gateway.example.test/v1/chat/completions"


def test_workspace_auth_reads_host_and_headers() -> None:
    auth = WorkspaceAuth("dev", config_factory=FakeConfig)
    assert auth.host == "https://ws.example.test"
    assert auth.headers() == {"Authorization": "Bearer token-1"}


def test_sdk_config_without_the_extra_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from bricksmith import clients  # noqa: PLC0415

    def missing(module: str, extra: str) -> object:
        msg = f"{module} needs bricksmith[{extra}]"
        raise MissingExtraError(msg)

    monkeypatch.setattr(clients, "import_extra", missing)
    with pytest.raises(MissingExtraError, match=r"bricksmith\[ai\]"):
        sdk_config("dev")


@pytest.mark.parametrize("base", ["https://gateway.example.test/v1", None])
@pytest.mark.parametrize("error", [ValueError("no x profile"), OSError("denied"), configparser.Error("no section")])
def test_a_profile_the_sdk_cannot_load_names_its_key(base: str | None, error: Exception) -> None:
    def refuse(_profile: str) -> object:
        raise error

    provider = DatabricksGatewayProvider("x", model="m", endpoint_base=base, config_factory=refuse, name="gw")
    with pytest.raises(AISettingError, match=str(error)) as refused:
        provider.complete([Message("user", "hi")])
    assert refused.value.setting == "[ai.providers.gw] profile"


@pytest.mark.parametrize(("base", "key"), [("https://gateway.example.test/v1", "endpoint_base"), (None, "profile")])
def test_an_address_that_does_not_answer_names_the_key_it_came_from(base: str | None, key: str) -> None:
    class Unreachable(FakeTransport):
        def post(self, url: str, headers: Mapping[str, str], body: bytes, *, timeout: float) -> FakeResponse:  # noqa: ARG002
            raise AITimeoutError(url)

    provider = DatabricksGatewayProvider(
        "dev", model="m", endpoint_base=base, transport=Unreachable(), config_factory=FakeConfig, name="gw"
    )
    with pytest.raises(AITimeoutError) as refused:
        provider.complete([Message("user", "hi")])
    assert refused.value.setting == f"[ai.providers.gw] {key}"
