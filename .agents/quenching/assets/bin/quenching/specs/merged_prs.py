"""The PRs this machine already saw MERGED, kept across runs of the portal.

`MERGED` is the one state of a PR that never changes, so asking the provider again each time the
portal starts buys nothing. The file sits under the user's cache root, one per repository that
answers, never in the tree. It only spares a lookup of `DeferredLookups`: nothing is written to the
store on its word, and a file that cannot be read or written is no cache at all."""
from __future__ import annotations

import hashlib
import json
import os

from quenching.common.cache import cache_path
from quenching.common.io import write_text

VERSION = 1


def _path(repository: str) -> str:
    return cache_path("pr", hashlib.sha256(repository.encode()).hexdigest()[:32] + ".json")


def load(repository: str) -> dict[str, tuple[str, str, str]]:
    """`{PR: (state, head branch, head commit)}` of `repository` (its URL or `owner/name`)."""
    try:
        with open(_path(repository), encoding="utf-8") as fh:
            held = json.load(fh)
        rows = held["merged"].items() if held["version"] == VERSION else ()
        return {pr: ("MERGED", str(head), str(commit)) for pr, (head, commit) in rows}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def add(repository: str, pr: str, answer: tuple[str, str, str]) -> None:
    """Keep one MERGED answer beside the ones held. Of two processes writing at once one may lose
    its line, and that PR is asked again."""
    held = {**load(repository), pr: answer}
    path = _path(repository)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_text(path, json.dumps({"version": VERSION, "merged": {k: v[1:] for k, v in held.items()}}))
    except OSError:
        pass
