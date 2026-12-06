"""The ``[sandbox]`` table of ``bricksmith.toml``: which declared target is the developer sandbox and how long it keeps.

```toml
[sandbox]
target = "dev"        # a target declared under [targets]
ttl_days = 14         # a tagged object expires this many days after its last tagged write
untagged_days = 30    # an object with no owner tag is swept once unchanged for this many days
```
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from bricksmith.errors import ConfigError
from bricksmith.tasks.project import PROJECT_FILE, load_project

DEFAULT_TTL_DAYS = 14
DEFAULT_UNTAGGED_DAYS = 30
_KEYS = {"target", "ttl_days", "untagged_days"}
_WHERE = f"{PROJECT_FILE}: [sandbox]"


@dataclass(frozen=True)
class SandboxConfig:
    """The sandbox target and its retention."""

    target: str
    ttl_days: int = DEFAULT_TTL_DAYS
    untagged_days: int = DEFAULT_UNTAGGED_DAYS


def _days(table: dict[str, object], key: str, default: int) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"{_WHERE}: {key} must be a positive whole number of days"
        raise ConfigError(msg)
    return value


def load_sandbox(root: Path | str = ".") -> SandboxConfig | None:
    """Return the project's sandbox, or ``None`` when ``bricksmith.toml`` declares no ``[sandbox]`` table.

    ``target`` must name a target declared under ``[targets]``.
    """
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    table = data.get("sandbox")
    if table is None:
        return None
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        msg = f"{_WHERE}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ConfigError(msg)
    target = table.get("target")
    if not isinstance(target, str) or not target:
        msg = f"{_WHERE}: target must name a declared target"
        raise ConfigError(msg)
    declared = load_project(root).targets
    if target not in declared:
        msg = f"{_WHERE}: target {target!r} is not declared under [targets]"
        raise ConfigError(msg)
    if declared[target].protected:
        msg = f"{_WHERE}: target {target!r} is protected and cannot be the developer sandbox"
        raise ConfigError(msg)
    return SandboxConfig(
        target=target,
        ttl_days=_days(table, "ttl_days", DEFAULT_TTL_DAYS),
        untagged_days=_days(table, "untagged_days", DEFAULT_UNTAGGED_DAYS),
    )
