"""The Databricks AI Gateway / serving endpoints through their OpenAI-compatible route."""

from __future__ import annotations

import configparser
from typing import TYPE_CHECKING, Any

from bricksmith.ai.base import AISettingError
from bricksmith.ai.openai_compat import OpenAICompatibleProvider
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.ai.openai_compat import HttpResponse, Transport

DEFAULT_PROFILE = "DEFAULT"


def check_profile(profile: str | None) -> str:
    """Return an explicit profile name; empty or ``DEFAULT`` is refused."""
    if not profile or not profile.strip():
        msg = "the Databricks AI provider needs an explicit profile (--profile or [ai.providers.<name>] profile)"
        raise ConfigError(msg)
    if profile.strip().upper() == DEFAULT_PROFILE:
        msg = "the DEFAULT profile is never used; name the workspace profile explicitly"
        raise ConfigError(msg)
    return profile.strip()


def sdk_config(profile: str) -> Any:  # noqa: ANN401 - databricks.sdk.core.Config is an optional dependency
    """Build the SDK configuration of one explicit profile."""
    from bricksmith.clients import import_extra  # noqa: PLC0415 - keeps the SDK out until a call needs it

    core = import_extra("databricks.sdk.core", "ai")
    return core.Config(profile=check_profile(profile))


class WorkspaceAuth:
    """Fresh workspace headers per request from one explicit profile; the SDK refreshes the token."""

    def __init__(self, profile: str, *, config_factory: Callable[[str], Any] = sdk_config) -> None:
        """Remember the profile; the SDK configuration is built on first use."""
        self.profile = check_profile(profile)
        self._factory = config_factory
        self._config: Any = None

    @property
    def config(self) -> Any:  # noqa: ANN401 - optional dependency type
        """Return the SDK configuration, built once."""
        if self._config is None:
            self._config = self._factory(self.profile)
        return self._config

    @property
    def host(self) -> str:
        """Return the workspace URL without a trailing slash."""
        return str(self.config.host).rstrip("/")

    def headers(self) -> Mapping[str, str]:
        """Return the authentication headers for one request."""
        return dict(self.config.authenticate())


class DatabricksGatewayProvider(OpenAICompatibleProvider):
    """Chat completions on ``<host>/serving-endpoints``; ``model`` is the endpoint or gateway route name."""

    def __init__(  # noqa: PLR0913 - one keyword per documented setting
        self,
        profile: str,
        *,
        model: str,
        endpoint_base: str | None = None,
        transport: Transport | None = None,
        timeout: float = 120.0,
        name: str = "databricks",
        config_factory: Callable[[str], Any] = sdk_config,
    ) -> None:
        """Configure the route; nothing is resolved or sent until the first call.

        A profile the SDK cannot load is an :class:`AISettingError`, so its message stays at the terminal.
        """
        setting = f"[ai.providers.{name}] profile"

        def load(chosen: str) -> Any:  # noqa: ANN401 - optional dependency type
            try:
                return config_factory(chosen)
            except (ValueError, OSError, configparser.Error) as error:  # what the SDK raises for a profile or its file
                raise AISettingError(str(error), setting=setting) from error

        try:
            self.auth = WorkspaceAuth(profile, config_factory=load)
        except ConfigError as error:
            raise AISettingError(error.message, setting=setting) from None
        self.address_key = "endpoint_base" if endpoint_base else "profile"
        super().__init__(
            endpoint_base or "",
            model=model,
            headers_factory=self.auth.headers,
            transport=transport,
            timeout=timeout,
            name=name,
        )

    def _post(self, body: bytes) -> HttpResponse:
        if not self.base_url:
            self.base_url = f"{self.auth.host}/serving-endpoints"
        return super()._post(body)
