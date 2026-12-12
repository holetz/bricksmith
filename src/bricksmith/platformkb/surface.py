"""The platform surface: the Databricks features, tables and paths a project uses, matched against release records.

The library's own surface is the data file ``surface.toml`` shipped in the wheel. A project's surface adds the
``[[platform.watch]]`` items of ``bricksmith.toml`` and one ``runtime`` item per distinct ``spark_version`` of the job
clusters the project declares.

```toml
[[platform.watch]]
id = "serverless-gpu"
kind = "feature"              # system-table, rest-path, sdk-method, feature or runtime
stage = "ga"                  # the stage the project assumes (default: ga)
terms = ["serverless gpu"]    # case-insensitive whole phrases looked for in a record
used_by = ["my_project.train"]
```
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, replace
from importlib import resources
from pathlib import Path
from typing import Any

from bricksmith.billing.tables import STAGE as BILLING_STAGE
from bricksmith.dab.spec import load_settings
from bricksmith.errors import ConfigError, ValidationError
from bricksmith.platformkb.model import STAGES
from bricksmith.tasks.project import PROJECT_FILE

KINDS = ("system-table", "rest-path", "sdk-method", "feature", "runtime")
_ITEM_KEYS = {"id", "kind", "stage", "terms", "used_by"}
_VERSION = re.compile(r"^(\d+(?:\.\d+)*)")


@dataclass(frozen=True)
class SurfaceItem:
    """One thing the project uses: what it is, the stage it assumes, the phrases that name it and who uses it."""

    id: str
    kind: str
    stage: str
    terms: tuple[str, ...]
    used_by: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "id": self.id,
            "kind": self.kind,
            "stage": self.stage,
            "terms": list(self.terms),
            "used_by": list(self.used_by),
        }


def _strings(value: object, where: str, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(entry, str) and entry.strip() for entry in value):
        msg = f"{where}: {key} must be a list of non-empty strings"
        raise ValidationError(msg)
    return tuple(entry.strip() for entry in value)


def parse_items(rows: object, where: str) -> tuple[SurfaceItem, ...]:
    """Validate a list of item tables and return the items; the first problem is a ``validation_error``."""
    if not isinstance(rows, list):
        msg = f"{where} must be an array of tables"
        raise ValidationError(msg)
    items: list[SurfaceItem] = []
    for index, row in enumerate(rows):
        here = f"{where}[{index}]"
        if not isinstance(row, dict):
            msg = f"{here} must be a table"
            raise ValidationError(msg)
        unknown = sorted(set(row) - _ITEM_KEYS)
        if unknown:
            msg = f"{here}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_ITEM_KEYS))}"
            raise ValidationError(msg)
        identifier, kind, stage = row.get("id"), row.get("kind", "feature"), row.get("stage", "ga")
        if not isinstance(identifier, str) or not identifier.strip():
            msg = f"{here}: id must be a non-empty string"
            raise ValidationError(msg)
        if kind not in KINDS:
            msg = f"{here}: kind must be one of {', '.join(KINDS)}"
            raise ValidationError(msg)
        if stage not in STAGES:
            msg = f"{here}: stage must be one of {', '.join(STAGES)}"
            raise ValidationError(msg)
        terms = _strings(row.get("terms", [identifier]), here, "terms")
        used_by = _strings(row.get("used_by", []), here, "used_by")
        items.append(SurfaceItem(identifier.strip(), kind, stage, terms, used_by))
    ids = [item.id for item in items]
    if len(set(ids)) != len(ids):
        msg = f"{where}: item ids must be unique"
        raise ValidationError(msg)
    return tuple(items)


def library_surface() -> tuple[SurfaceItem, ...]:
    """Return the surface the library itself uses, from the manifest shipped in the wheel.

    The stage of a billing table is the one :data:`bricksmith.billing.tables.STAGE` states.
    """
    text = resources.files("bricksmith.platformkb").joinpath("surface.toml").read_text(encoding="utf-8")
    items = parse_items(tomllib.loads(text).get("item", []), "surface.toml: item")
    return tuple(replace(item, stage=BILLING_STAGE.get(item.id, item.stage)) for item in items)


def runtime_version(spark_version: str) -> str | None:
    """Return the ``major.minor`` a cluster ``spark_version`` such as ``15.4.x-scala2.12`` names, else ``None``."""
    found = _VERSION.match(spark_version.strip())
    return found.group(1) if found else None


def version_key(version: str) -> tuple[int, ...]:
    """Return a runtime version such as ``17.3 LTS`` as comparable integers; non-numeric text gives ``()``."""
    found = _VERSION.match(version.strip())
    return tuple(int(part) for part in found.group(1).split(".")) if found else ()


def runtime_items(project: Path | str) -> tuple[SurfaceItem, ...]:
    """Return one ``runtime`` item per distinct ``spark_version`` of the clusters the project declares."""
    items: dict[str, SurfaceItem] = {}
    for cluster in load_settings(project).clusters.values():
        version = runtime_version(cluster.spark_version)
        if version is None or version in items:
            continue
        items[version] = SurfaceItem(
            f"runtime:{version}",
            "runtime",
            "ga",
            (f"databricks runtime {version}", f"dbr {version}"),
            (PROJECT_FILE,),
        )
    return tuple(items.values())


def watch_items(project: Path | str) -> tuple[SurfaceItem, ...]:
    """Return the ``[[platform.watch]]`` items of the project's ``bricksmith.toml``."""
    path = Path(project) / PROJECT_FILE
    if not path.is_file():
        return ()
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("platform", {})
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    if not isinstance(table, dict):
        msg = "[platform] must be a table"
        raise ValidationError(msg)
    return parse_items(table.get("watch", []), "[platform] watch")


def project_surface(project: Path | str = ".") -> tuple[SurfaceItem, ...]:
    """Return the library surface, plus the project's watch items and one runtime item per declared runtime."""
    library = library_surface()
    taken = {item.id for item in library}
    extra = [item for item in (*watch_items(project), *runtime_items(project)) if item.id not in taken]
    return (*library, *extra)
