"""A persistent `<phase>:<blob sha> -> lean row fields` cache for `list --lean`.

A blob is immutable, but the stage and the records `derive_labels` yields also depend on the
phase the document sits in (an archive move keeps the blob), so the key carries both. What
`derive_info` + `derive_labels` produce for one key never changes unless the derivation does. The cache therefore lives beside the object store (never
tracked, shared by every worktree) and is keyed by a fingerprint of the schema and of the sources
that derive a row, taken when this module is imported, so it names the code that is loaded and not
what is on disk at call time: editing any of them drops the whole file. Every failure degrades to "no cache" — the listing
is always computable without it."""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable

from quenching.specs import schema as _schema

_SPECS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PARSE_DIR = os.path.join(_SPECS_DIR, "parse")
_COMMON_DIR = os.path.join(os.path.dirname(_SPECS_DIR), "common")
_CACHE_NAME = "quenching-specs-lean-cache.json"


def _fingerprint() -> str:
    h = hashlib.sha1()
    for path in [os.path.join(_schema.ASSET_DIR, "schema.json"),
                 *(os.path.join(_PARSE_DIR, n) for n in sorted(os.listdir(_PARSE_DIR))
                   if n.endswith(".py")),
                 _schema.__file__,
                 os.path.join(_SPECS_DIR, "backends", "git.py"),  # declares the row's fields
                 os.path.join(_COMMON_DIR, "frontmatter.py"),
                 os.path.join(_COMMON_DIR, "text.py")]:
        try:
            with open(path, "rb") as fh:
                h.update(fh.read())
        except OSError:
            h.update(b"?")
    return h.hexdigest()


# A long-running `cq mcp` outlives edits: a later read of the disk would vouch for code it never loaded.
_PRINT = _fingerprint()


def lean_key(phase: str, blob: str) -> str:
    return f"{phase}:{blob}"


class LeanCache:
    def __init__(self, directory: str | None) -> None:
        self.path = os.path.join(directory, _CACHE_NAME) if directory else None
        self.rows: dict[str, dict] = {}
        self.dirty = False
        self.print = _PRINT
        if self.path:
            try:
                with open(self.path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and data.get("print") == self.print \
                        and isinstance(data.get("rows"), dict):
                    self.rows = data["rows"]
            except (OSError, ValueError):
                pass

    def get(self, key: str, fields: Iterable[str]) -> dict | None:
        """The row under `key` when it carries every one of `fields`, else None."""
        row = self.rows.get(key)
        return row if isinstance(row, dict) and all(name in row for name in fields) else None

    def put(self, key: str, row: dict) -> None:
        self.rows[key] = row
        self.dirty = True

    def save(self, keep: set[str]) -> None:
        """Write once, atomically, pruned to the keys the current tip still carries."""
        if not self.path or not (self.dirty or len(self.rows) != len(keep & set(self.rows))):
            return
        rows = {k: r for k, r in self.rows.items() if k in keep}
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"print": self.print, "rows": rows}, fh, separators=(",", ":"))
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
