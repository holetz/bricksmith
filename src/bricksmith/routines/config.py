"""The ``[routines]`` tables of ``bricksmith.toml``: which routines a project runs and how often.

```toml
[routines.platform-impact]
every = "7d"
severity = "warning"          # the alert severity of a failed run: info, warning or critical
options = { window_days = 30 }

[routines.finops]
every = "1d"
enabled = false

[routines.team-check]
every = "12h"
use = "package.module:function"   # a project's own routine
```

The table key names the routine and must be a registered one unless ``use`` supplies the implementation.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.routines.model import SEVERITIES
from bricksmith.routines.registry import BUILTINS
from bricksmith.tasks.project import PROJECT_FILE

_KEYS = {"every", "severity", "options", "enabled", "use"}
_WHERE = f"{PROJECT_FILE}: [routines]"
_EVERY = re.compile(r"^(\d+)([smhdw])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
_USE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")


@dataclass(frozen=True)
class RoutineSpec:
    """One declared routine."""

    name: str
    every: timedelta
    every_text: str
    severity: str = "warning"
    options: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    use: str = ""

    @property
    def implementation(self) -> str:
        """Return the ``module:function`` that implements the routine."""
        return self.use or BUILTINS[self.name]

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "enabled": self.enabled,
            "every": self.every_text,
            "implementation": self.implementation,
            "name": self.name,
            "options": dict(self.options),
            "severity": self.severity,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoutineSpec:
        """Rebuild a spec from :meth:`to_dict`."""
        every = str(data["every"])
        use = str(data["implementation"])
        name = str(data["name"])
        return cls(
            name,
            parse_every(every, name),
            every,
            str(data["severity"]),
            dict(data["options"]),
            bool(data["enabled"]),
            "" if BUILTINS.get(name) == use else use,
        )


def parse_every(text: object, name: str) -> timedelta:
    """Return the duration of a cadence such as ``"7d"`` (units ``s m h d w``)."""
    match = _EVERY.match(text) if isinstance(text, str) else None
    if match is None or int(match.group(1)) < 1:
        msg = f'{_WHERE}.{name}: every must be a positive duration such as "12h" or "7d" (units s, m, h, d, w)'
        raise ValidationError(msg)
    return timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})


def _spec(name: str, table: object) -> RoutineSpec:
    where = f"{_WHERE}.{name}"
    if not isinstance(table, dict):
        msg = f"{where} must be a table"
        raise ValidationError(msg)
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        msg = f"{where}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ValidationError(msg)
    use = table.get("use", "")
    if use and (not isinstance(use, str) or not _USE.match(use)):
        msg = f'{where}: use must be "package.module:function"'
        raise ValidationError(msg)
    if not use and name not in BUILTINS:
        msg = f"{where}: {name!r} is not a registered routine ({', '.join(sorted(BUILTINS))}); set use to add your own"
        raise ValidationError(msg)
    if "every" not in table:
        msg = f"{where}: every is required"
        raise ValidationError(msg)
    severity = table.get("severity", "warning")
    if severity not in SEVERITIES:
        msg = f"{where}: severity must be one of {', '.join(SEVERITIES)}"
        raise ValidationError(msg)
    options = table.get("options", {})
    if not isinstance(options, dict):
        msg = f"{where}: options must be a table"
        raise ValidationError(msg)
    enabled = table.get("enabled", True)
    if not isinstance(enabled, bool):
        msg = f"{where}: enabled must be true or false"
        raise ValidationError(msg)
    return RoutineSpec(name, parse_every(table["every"], name), table["every"], severity, dict(options), enabled, use)


def load_routines(root: Path | str = ".") -> dict[str, RoutineSpec]:
    """Return the declared routines by name, ``{}`` when ``bricksmith.toml`` declares no ``[routines]`` table."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    table = data.get("routines")
    if table is None:
        return {}
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ValidationError(msg)
    return {name: _spec(name, body) for name, body in sorted(table.items())}
