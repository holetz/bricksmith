"""The ``[platform]`` table: defaults, overrides and refusals."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.platformkb.config import load_config

if TYPE_CHECKING:
    from pathlib import Path


def test_no_file_gives_the_defaults(tmp_path: Path) -> None:
    config = load_config(tmp_path)
    assert config.dir == tmp_path / "platform"
    assert [s.name for s in config.sources] == ["databricks-docs", "databricks-sdk-py", "databricks-cli"]
    assert config.sources[0].url == "https://docs.databricks.com/aws/en/feed.xml"
    assert [s.kind for s in config.sources] == ["rss", "atom", "atom"]


def test_cloud_selects_the_release_notes_feed(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[platform]\ncloud = "gcp"\n', encoding="utf-8")
    assert load_config(tmp_path).sources[0].url == "https://docs.databricks.com/gcp/en/feed.xml"


def test_declared_sources_replace_the_defaults(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[platform]\ndir = "kb"\n[[platform.sources]]\nname = "mine"\n'
        'url = "https://example.org/f.xml"\nkind = "atom"\n',
        encoding="utf-8",
    )
    config = load_config(tmp_path)
    assert config.dir == tmp_path / "kb"
    assert [(s.name, s.kind) for s in config.sources] == [("mine", "atom")]


def test_config_file_resolves_dir_against_its_own_folder(tmp_path: Path) -> None:
    folder = tmp_path / "docs" / "platform"
    folder.mkdir(parents=True)
    (folder / "platform.toml").write_text('[platform]\ndir = "."\n', encoding="utf-8")
    assert load_config(tmp_path, folder / "platform.toml").dir == folder / "."


@pytest.mark.parametrize(
    "text",
    [
        "[platform]\nbogus = 1\n",
        '[platform]\ncloud = "azure"\n',
        '[[platform.sources]]\nname = "x"\nurl = "http://example.org/f.xml"\n',
        '[[platform.sources]]\nname = "x"\nurl = "https://example.org/f.xml"\nkind = "json"\n',
        '[[platform.sources]]\nname = "X y"\nurl = "https://example.org/f.xml"\n',
        '[[platform.sources]]\nname = "x"\nurl = "https://a/f"\n[[platform.sources]]\nname = "x"\nurl = "https://b/f"\n',
        "platform = 3\n",
        '[[platform.watch]]\nkind = "feature"\n',
        '[[platform.watch]]\nid = "a"\nkind = "nope"\n',
    ],
)
def test_invalid_tables_are_refused(tmp_path: Path, text: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(tmp_path)


def test_a_missing_named_config_and_bad_toml_are_config_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path, tmp_path / "absent.toml")
    (tmp_path / "bricksmith.toml").write_text("[platform", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_watch_items_are_accepted(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[[platform.watch]]\nid = "serverless-gpu"\nterms = ["serverless gpu"]\n', encoding="utf-8"
    )
    assert load_config(tmp_path).dir == tmp_path / "platform"
