"""The how-to page publishes the exact schema the code serves, and the docs index lists the page."""

from __future__ import annotations

import json
import re
from pathlib import Path

from bricksmith.description import SUPPORTED_VERSIONS, description_schema

DOCS = Path(__file__).resolve().parents[3] / "docs" / "how-to"
PAGE = DOCS / "project-description.md"


def test_the_published_schema_is_the_served_schema() -> None:
    text = PAGE.read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)\n```", text, flags=re.DOTALL)
    assert len(blocks) == 1
    assert blocks[0] == json.dumps(description_schema(), indent=2, sort_keys=True)


def test_the_page_states_the_supported_versions_and_is_listed() -> None:
    text = PAGE.read_text(encoding="utf-8")
    supported = ", ".join(str(item) for item in SUPPORTED_VERSIONS)
    assert f"Supported: **{supported}**." in text
    assert "(project-description.md)" in (DOCS / "index.md").read_text(encoding="utf-8")
