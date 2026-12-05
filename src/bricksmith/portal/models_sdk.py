"""A read-only registry client over the Databricks SDK, for a portal running on behalf of the user.

MLflow's Databricks authentication reads process-wide environment, so it cannot carry one caller's forwarded token
safely. This client answers the four read calls :class:`bricksmith.mlops.store.ModelStore` makes (and the panel's
listing) from the Unity Catalog registered-models and model-versions APIs of a ``WorkspaceClient`` built from that
token. Unity Catalog's SDK objects carry no tags, so the bricksmith tags (state, review events, alias history) are
read from the MLflow Unity Catalog REST endpoints through the same authenticated client; when that read fails the
tags are empty and the model is still listed.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

_REGISTERED = "/api/2.0/mlflow/unity-catalog/registered-models/get"
_VERSION = "/api/2.0/mlflow/unity-catalog/model-versions/get"
_NAME = re.compile(r"^name\s*=\s*'([^']*)'$")


class Listing(list[Any]):
    """A result list with the MLflow paging attribute: this reader lists everything in one call."""

    token: str | None = None


def _tags(items: object) -> dict[str, str]:
    """Return ``{key: value}`` from the REST ``[{"key", "value"}]`` shape; anything else is empty."""
    if not isinstance(items, list):
        return {}
    return {str(i["key"]): str(i.get("value", "")) for i in items if isinstance(i, dict) and "key" in i}


class SdkRegistryClient:
    """The registry reads of one caller, over a ``WorkspaceClient`` (or a fake)."""

    def __init__(self, workspace: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Keep the caller's workspace client."""
        self.workspace = workspace

    def _rest(self, path: str, query: dict[str, str]) -> dict[str, Any]:
        try:
            found = self.workspace.api_client.do("GET", path, query=query)
        except Exception:  # noqa: BLE001 - tags are best effort; the model stays visible without them
            return {}
        return found if isinstance(found, dict) else {}

    def search_registered_models(self, **_: object) -> Listing:
        """List the registered models the caller can see (the reader filters the scopes by name prefix)."""
        return Listing(
            SimpleNamespace(
                name=str(m.full_name),
                aliases={str(a.alias_name): int(a.version_num) for a in (m.aliases or [])},
                tags={},
            )
            for m in self.workspace.registered_models.list()
        )

    def search_model_versions(self, filter_string: str) -> list[SimpleNamespace]:
        """Return the versions of the model named by ``name = '<full name>'`` (no tags: read them per version)."""
        found = _NAME.match(filter_string.strip())
        if found is None:
            msg = f"unsupported version filter: {filter_string!r}"
            raise ValueError(msg)
        return [
            SimpleNamespace(version=str(v.version), run_id=v.run_id or "")
            for v in self.workspace.model_versions.list(found.group(1))
        ]

    def get_registered_model(self, name: str) -> SimpleNamespace:
        """Return the model with its aliases and tags; a missing model raises (the store maps it to ``None``)."""
        model = self.workspace.registered_models.get(name)
        rest = self._rest(_REGISTERED, {"name": name}).get("registered_model") or {}
        return SimpleNamespace(
            name=str(model.full_name or name),
            aliases={str(a.alias_name): int(a.version_num) for a in (model.aliases or [])},
            tags=_tags(rest.get("tags")),
        )

    def get_model_version(self, name: str, version: str) -> SimpleNamespace:
        """Return one version with its run, status and tags."""
        info = self.workspace.model_versions.get(name, int(version))
        rest = self._rest(_VERSION, {"name": name, "version": str(version)}).get("model_version") or {}
        return SimpleNamespace(
            version=str(info.version), run_id=info.run_id or "", status="READY", tags=_tags(rest.get("tags"))
        )


__all__ = ["Listing", "SdkRegistryClient"]
