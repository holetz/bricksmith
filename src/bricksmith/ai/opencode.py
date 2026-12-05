"""The OpenCode provider entry that points at the local AI proxy, printed or merged into a config file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Sequence

SCHEMA = "https://opencode.ai/config.json"
PROVIDER_ID = "bricksmith"


def opencode_entry(port: int, models: Sequence[str], *, provider_id: str = PROVIDER_ID) -> dict[str, object]:
    """Return a config fragment declaring the proxy as an OpenAI-compatible provider."""
    return {
        "$schema": SCHEMA,
        "provider": {
            provider_id: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Databricks via bricksmith proxy",
                "options": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "unused"},
                "models": {model: {"name": model} for model in models},
            }
        },
    }


def merge_entry(path: Path | str, entry: dict[str, object]) -> dict[str, object]:
    """Merge ``entry``'s providers into the JSON file at ``path``, keeping every other key, and write it."""
    target = Path(path)
    current: dict[str, object] = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
        except ValueError:
            msg = f"{target} is not plain JSON (comments are not merged); add the printed entry by hand"
            raise ConfigError(msg) from None
        if not isinstance(loaded, dict):
            msg = f"{target} must hold a JSON object"
            raise ConfigError(msg)
        current = loaded
    providers = current.get("provider", {})
    if not isinstance(providers, dict):
        msg = f"{target}: provider must be an object"
        raise ConfigError(msg)
    new_providers = entry["provider"]
    assert isinstance(new_providers, dict)  # noqa: S101 - built by opencode_entry
    merged = {**current, "provider": {**providers, **new_providers}}
    merged.setdefault("$schema", SCHEMA)
    target.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8", newline="\n")
    return merged
