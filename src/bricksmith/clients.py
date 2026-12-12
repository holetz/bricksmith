"""Injectable, lazy client providers; heavy integrations are imported only when a client is built."""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from bricksmith.env import normalize_host, require_profile_defined
from bricksmith.errors import ConfigError, MissingExtraError

if TYPE_CHECKING:
    from types import ModuleType

    from bricksmith.context import ExecutionContext

# Concrete client types live in optional packages that are not imported here.
type Client = Any
type Provider = Callable[[ExecutionContext], Client]
KINDS = ("spark", "workspace", "tracking", "secrets", "io")


def import_extra(module: str, extra: str) -> ModuleType:
    """Import ``module`` or raise an error naming the extra that provides it."""
    try:
        return importlib.import_module(module)
    except ImportError:
        msg = f"module {module!r} is not installed; install it with: pip install 'bricksmith[{extra}]'"
        raise MissingExtraError(msg) from None


def _check_profile(context: ExecutionContext) -> None:
    if context.profile is not None:
        require_profile_defined(context.profile, os.environ)


def _in_runtime(context: ExecutionContext) -> bool:
    """Tell whether this code runs inside a Databricks runtime with no profile or host selected (a job task)."""
    return context.profile is None and context.host is None and bool(os.environ.get("DATABRICKS_RUNTIME_VERSION"))


def _sdk_config(context: ExecutionContext) -> Client:
    _check_profile(context)
    core = import_extra("databricks.sdk.core", "sdk")
    if context.profile is not None:
        return core.Config(profile=context.profile)
    if _in_runtime(context):
        return core.Config()  # the runtime's own authentication
    if context.host is None:
        msg = "no profile or workspace host is configured for this context"
        raise ConfigError(msg)
    return core.Config(host=context.host)


def _spark(context: ExecutionContext) -> Client:
    if _in_runtime(context):  # inside the workspace the session already exists; Connect is for a remote caller
        sql = import_extra("pyspark.sql", "spark")
        return sql.SparkSession.builder.getOrCreate()
    config = _sdk_config(context)
    connect = import_extra("databricks.connect", "spark")
    # Connect rejects an SDK config combined with builder compute parameters, so compute rides on the config.
    if context.compute == "serverless":
        config.serverless_compute_id = "auto"
    else:
        # A profile may set serverless_compute_id=auto, which Connect refuses next to a cluster id. Assigning
        # None would store the string "None", so the key is dropped the way Connect itself does.
        config.as_dict().pop("serverless_compute_id", None)
        config.cluster_id = context.compute.removeprefix("cluster:")
    builder = connect.DatabricksSession.builder.sdkConfig(config)
    return builder.getOrCreate()


def _workspace(context: ExecutionContext) -> Client:
    sdk = import_extra("databricks.sdk", "sdk")
    return sdk.WorkspaceClient(config=_sdk_config(context))


def tracking_uris(context: ExecutionContext) -> tuple[str, str]:
    """Return the (tracking, Unity Catalog registry) URIs of ``context``; they name the profile, never a host."""
    suffix = f"://{context.profile}" if context.profile else ""
    return f"databricks{suffix}", f"databricks-uc{suffix}"


def _exported_host_matches(host: str) -> bool:
    """Tell whether the exported ``DATABRICKS_HOST`` names the workspace ``host``; an unparsable value never matches."""
    exported = os.environ.get("DATABRICKS_HOST", "").strip()
    if not exported:
        return False
    try:
        return normalize_host(exported) == host
    except ConfigError:
        return False


def _check_tracking_workspace(context: ExecutionContext) -> None:
    """Refuse a context whose workspace MLflow would resolve from the environment or the DEFAULT profile.

    A tracking URI names a profile, never a host, so a host-only context reaches its workspace only when the
    environment already exports that same host.
    """
    if context.profile is not None or _in_runtime(context):
        return
    if context.host is None:
        msg = "no profile or workspace host is configured for this context"
        raise ConfigError(msg)
    if not _exported_host_matches(context.host):
        msg = (
            f"tracking needs a profile, or DATABRICKS_HOST exported as {context.host}; "
            "the workspace host alone does not select the MLflow workspace"
        )
        raise ConfigError(msg)


def _tracking(context: ExecutionContext) -> Client:
    _check_profile(context)
    _check_tracking_workspace(context)
    mlflow = import_extra("mlflow", "mlops")
    tracking, registry = tracking_uris(context)
    return mlflow.MlflowClient(tracking_uri=tracking, registry_uri=registry)


class Clients:
    """Per-instance client cache for one context; supply ``providers`` to inject fakes."""

    def __init__(self, context: ExecutionContext, providers: Mapping[str, Provider] | None = None) -> None:
        """Bind ``context`` and optional provider overrides keyed by client kind."""
        unknown = set(providers or {}) - set(KINDS)
        if unknown:
            msg = f"unknown client kinds: {', '.join(sorted(unknown))}"
            raise ConfigError(msg)
        self.context = context
        self._providers: dict[str, Provider] = {
            "spark": _spark,
            "workspace": _workspace,
            "tracking": _tracking,
            "secrets": lambda _: self.workspace().secrets,
            "io": lambda _: self.workspace().files,
            **(providers or {}),
        }
        self._cache: dict[str, Client] = {}

    def get(self, kind: str) -> Client:
        """Return the client of ``kind``, creating it on first use."""
        if kind not in self._cache:
            self._cache[kind] = self._providers[kind](self.context)
        return self._cache[kind]

    def spark(self) -> Client:
        """Return the Spark session."""
        return self.get("spark")

    def workspace(self) -> Client:
        """Return the workspace client."""
        return self.get("workspace")

    def tracking(self) -> Client:
        """Return the model-tracking client."""
        return self.get("tracking")

    def secrets(self) -> Client:
        """Return the secrets client."""
        return self.get("secrets")

    def io(self) -> Client:
        """Return the file I/O client."""
        return self.get("io")
