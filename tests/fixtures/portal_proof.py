"""Mask local details out of a portal page before it is screenshotted, and refuse a page that still leaks one.

The live proof serves a temporary project, so the footer, the Help guide and the Settings file view print its
absolute path (which can carry a home directory), a panel can print the workspace host, and the jobs screen prints
the disposable job's id. Published evidence may keep only the Free warehouse id, so the screenshot step rewrites those
strings in the page and then checks the text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Replaces every text node, form value and label attribute that holds one of ``needles``.
MASK_JS = """
({ replacements }) => {
  const swap = (text) => replacements.reduce((s, [needle, neutral]) => s.split(needle).join(neutral), text);
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) node.nodeValue = swap(node.nodeValue);
  for (const el of document.querySelectorAll("*")) {
    if ("value" in el && typeof el.value === "string" && el.value) el.value = swap(el.value);
    for (const name of ["title", "aria-label", "placeholder"]) {
      const current = el.getAttribute(name);
      if (current) el.setAttribute(name, swap(current));
    }
  }
}
"""
#: The visible text of the page plus every form value and label attribute, one string per line.
READ_JS = """
() => {
  const lines = [document.body.innerText];
  for (const el of document.querySelectorAll("*")) {
    if ("value" in el && typeof el.value === "string" && el.value) lines.push(el.value);
    for (const name of ["title", "aria-label", "placeholder"]) {
      const current = el.getAttribute(name);
      if (current) lines.push(current);
    }
  }
  return lines.join("\\n");
}
"""
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
#: What a masked workspace object id (a job id) reads as on a published screenshot.
NEUTRAL_ID = "1234567890"


def forms(path: Path) -> list[str]:
    """The raw and resolved spellings of ``path``, longest first so a parent never masks half of a child."""
    return sorted({str(path), str(path.resolve())}, key=len, reverse=True)


def replacements(project: Path, host: str | None = None, ids: Sequence[str] = ()) -> list[list[str]]:
    """The ``[needle, neutral]`` pairs: the project path, the workspace host when one is known, then each object id."""
    pairs = [[form, "/project"] for form in forms(project)]
    if host:
        pairs.append([host.removeprefix("https://").removeprefix("http://").rstrip("/"), "workspace.example"])
        pairs.append([host.rstrip("/"), "https://workspace.example"])
    pairs.extend([item, NEUTRAL_ID] for item in ids if item)
    return pairs


def leaks(text: str, project: Path, host: str | None = None, ids: Sequence[str] = ()) -> list[str]:
    """The local details still present in ``text``: the project path, the home directory, the host, an id, an email."""
    banned = [*forms(project), str(Path.home()), *ids]
    if host:
        banned.append(host.removeprefix("https://").removeprefix("http://").rstrip("/"))
    found = [item for item in banned if item and item in text]
    found.extend(EMAIL.findall(text))
    return found


def mask_results(value: Any, project: Path, host: str | None = None, ids: Sequence[str] = ()) -> Any:  # noqa: ANN401
    """``value`` with every string (dict keys included) rewritten through the same needles the screenshots use."""
    pairs = replacements(project, host, ids)
    ordered = sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)

    def swap(text: str) -> str:
        for needle, neutral in ordered:
            text = text.replace(needle, neutral)
        return text

    def walk(item: Any) -> Any:  # noqa: ANN401
        if isinstance(item, str):
            return swap(item)
        if isinstance(item, dict):
            return {swap(str(key)): walk(child) for key, child in item.items()}
        if isinstance(item, list | tuple):
            return [walk(child) for child in item]
        return item

    return walk(value)


def publish_results(
    results: Any,  # noqa: ANN401
    path: Path,
    project: Path,
    host: str | None = None,
    ids: Sequence[str] = (),
) -> None:
    """Mask ``results``, refuse (``AssertionError``, nothing written) when a local detail is left, then write JSON."""
    text = json.dumps(mask_results(results, project, host, ids), indent=2, sort_keys=True)
    found = leaks(text, project, host, ids)
    assert not found, f"results.json still shows local details, not published: {found}"
    path.write_text(text, encoding="utf-8")


def mask_and_check(page: Any, project: Path, host: str | None = None, ids: Sequence[str] = ()) -> None:  # noqa: ANN401
    """Rewrite the local details in ``page`` and raise ``AssertionError`` when any is left."""
    page.evaluate(MASK_JS, {"replacements": replacements(project, host, ids)})
    found = leaks(page.evaluate(READ_JS), project, host, ids)
    assert not found, f"the page still shows local details before the screenshot: {found}"
