"""The ``[platform]`` table: where the store lives and which feeds ``platform sync`` reads.

```toml
[platform]
dir = "platform"            # the store directory, relative to the file holding the table (default: platform)
cloud = "aws"               # selects the default release-notes feed: aws or gcp (default: aws)

[[platform.watch]]          # optional: an item of the platform surface the project uses (see surface.py)
id = "serverless-gpu"
terms = ["serverless gpu"]

[[platform.sources]]        # optional: replaces the default sources
name = "databricks-docs"
url = "https://docs.databricks.com/aws/en/feed.xml"
kind = "rss"                # rss or atom
```

The table lives in ``bricksmith.toml``, or in the file ``--config`` names. With no sources declared the defaults are the
release-notes feed of the cloud and the release feeds of the Python SDK and the CLI.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.tasks.project import PROJECT_FILE

KINDS = ("rss", "atom")
CLOUDS = {"aws": "https://docs.databricks.com/aws/en/feed.xml", "gcp": "https://docs.databricks.com/gcp/en/feed.xml"}
DEFAULT_DIR = "platform"
_KEYS = {"dir", "cloud", "sources", "watch"}
_SOURCE_KEYS = {"name", "url", "kind"}
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_WHERE = "[platform]"


@dataclass(frozen=True)
class Source:
    """One release feed."""

    name: str
    url: str
    kind: str = "rss"


@dataclass(frozen=True)
class PlatformConfig:
    """The store directory and the feeds to read."""

    dir: Path
    sources: tuple[Source, ...]


def _default_sources(cloud: str) -> tuple[Source, ...]:
    return (
        Source("databricks-docs", CLOUDS[cloud], "rss"),
        Source("databricks-sdk-py", "https://github.com/databricks/databricks-sdk-py/releases.atom", "atom"),
        Source("databricks-cli", "https://github.com/databricks/cli/releases.atom", "atom"),
    )


def _source(table: object, index: int) -> Source:
    where = f"{_WHERE} sources[{index}]"
    if not isinstance(table, dict):
        msg = f"{where} must be a table"
        raise ValidationError(msg)
    unknown = sorted(set(table) - _SOURCE_KEYS)
    if unknown:
        msg = f"{where}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_SOURCE_KEYS))}"
        raise ValidationError(msg)
    name, url, kind = table.get("name"), table.get("url"), table.get("kind", "rss")
    if not isinstance(name, str) or not _NAME.match(name):
        msg = f"{where}: name must be lowercase letters, digits, dots, dashes or underscores"
        raise ValidationError(msg)
    if not isinstance(url, str) or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        msg = f"{where}: url must be an https URL"
        raise ValidationError(msg)
    if kind not in KINDS:
        msg = f"{where}: kind must be one of {', '.join(KINDS)}"
        raise ValidationError(msg)
    return Source(name, url, kind)


def parse_config(table: dict[str, Any], base: Path) -> PlatformConfig:
    """Build the configuration from a ``[platform]`` table; a relative ``dir`` resolves against ``base``."""
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        msg = f"{_WHERE}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ValidationError(msg)
    directory = table.get("dir", DEFAULT_DIR)
    if not isinstance(directory, str) or not directory:
        msg = f"{_WHERE}: dir must be a non-empty path"
        raise ValidationError(msg)
    cloud = table.get("cloud", "aws")
    if cloud not in CLOUDS and "sources" not in table:
        msg = f"{_WHERE}: cloud {cloud!r} has no default feed ({', '.join(CLOUDS)}); declare [[platform.sources]]"
        raise ValidationError(msg)
    if "watch" in table:
        from bricksmith.platformkb.surface import parse_items  # noqa: PLC0415 - loaded where used

        parse_items(table["watch"], f"{_WHERE} watch")
    declared = table.get("sources")
    if declared is None:
        sources = _default_sources(cloud)
    elif isinstance(declared, list) and declared:
        sources = tuple(_source(item, index) for index, item in enumerate(declared))
        names = [source.name for source in sources]
        if len(set(names)) != len(names):
            msg = f"{_WHERE}: source names must be unique"
            raise ValidationError(msg)
    else:
        msg = f"{_WHERE}: sources must be a non-empty list of tables"
        raise ValidationError(msg)
    return PlatformConfig(base / directory, sources)


def load_config(project: Path | str = ".", config: Path | str | None = None) -> PlatformConfig:
    """Return the configuration from ``config`` or from ``bricksmith.toml`` under ``project``.

    A missing file or a missing ``[platform]`` table gives the defaults. A named ``config`` file must exist.
    """
    path = Path(config) if config else Path(project) / PROJECT_FILE
    if config and not path.is_file():
        msg = f"platform configuration {path} does not exist"
        raise ConfigError(msg)
    table: object = {}
    if path.is_file():
        try:
            table = tomllib.loads(path.read_text(encoding="utf-8")).get("platform", {})
        except tomllib.TOMLDecodeError as error:
            msg = f"{path.name} is not valid TOML: {error}"
            raise ConfigError(msg) from None
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ValidationError(msg)
    return parse_config(table, path.parent if config else Path(project))
