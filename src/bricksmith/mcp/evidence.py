"""The evidence lookup of the MCP server: the stored numbers evidence of each contract, fingerprints verified.

Evidence is what ``bricksmith quality numbers --evidence-dir`` stores as ``<dir>/<contract>/<fingerprint>.json``. A file
whose fingerprint does not match its content (or that is not evidence at all) is listed as invalid with the reason and
never counted as a pass. The lookup reads files only; it needs no workspace.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.mcp.tools import Tool

if TYPE_CHECKING:
    from bricksmith.mcp.tools import Arguments

DEFAULT_LIMIT = 5
MAX_LIMIT = 20
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def _entry(path: Path) -> dict[str, Any]:
    from bricksmith.quality.numbers import NumbersEvidence  # noqa: PLC0415 - loaded where used

    modified = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
    base: dict[str, Any] = {"fingerprint": path.stem, "modified": modified}
    try:
        evidence = NumbersEvidence.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, BricksmithError) as error:
        message = error.message if isinstance(error, BricksmithError) else f"{type(error).__name__}: {error}"
        return {**base, "valid": False, "passed": False, "error": message}
    folder = _UNSAFE.sub("_", evidence.contract)
    if path.stem != evidence.fingerprint:
        message = f"file name {path.stem!r} does not match the evidence fingerprint {evidence.fingerprint!r}"
        return {**base, "valid": False, "passed": False, "error": message}
    if path.parent.name != folder:
        message = f"folder {path.parent.name!r} does not match the evidence contract folder {folder!r}"
        return {**base, "valid": False, "passed": False, "error": message}
    return {
        **base,
        "valid": True,
        "passed": evidence.passed,
        "measures": [{"name": m.name, "status": m.status, "reason": m.reason} for m in evidence.measures],
    }


def _inside(path: Path, root: Path) -> bool:
    """Whether ``path``, symlinks followed, lies inside the resolved ``root``; anything unresolvable is outside."""
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return False


def _files(folder: Path, root: Path) -> list[Path]:
    """Return the ``*.json`` files of ``folder`` that stay inside ``root`` (escaping symlinks skipped), newest first."""
    inside = [p for p in folder.glob("*.json") if p.is_file() and _inside(p, root)]
    return sorted(inside, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def evidence_lookup(directory: Path, arguments: Arguments) -> dict[str, Any]:
    """Return the stored evidence of ``contract`` newest first, or every contract with its latest evidence."""
    if not directory.is_dir():
        msg = f"no evidence directory at {directory}: start the server with --evidence-dir DIR"
        raise ValidationError(msg)
    root = directory.resolve()
    contract = arguments.get("contract")
    if contract is None:
        contracts = []
        for folder in sorted(p for p in directory.iterdir() if p.is_dir() and _inside(p, root)):
            files = _files(folder, root)
            if files:
                contracts.append({"contract": folder.name, "files": len(files), "latest": _entry(files[0])})
        return {"contracts": contracts}
    name = _UNSAFE.sub("_", str(contract))
    folder = directory / name
    if not name.strip(".") or not folder.is_dir() or not _inside(folder, root):
        msg = f"no stored evidence for contract {name!r}"
        raise ValidationError(msg)
    limit = int(arguments.get("limit", DEFAULT_LIMIT))
    if not 1 <= limit <= MAX_LIMIT:
        msg = f"limit must be between 1 and {MAX_LIMIT}"
        raise ValidationError(msg)
    files = _files(folder, root)
    return {"contract": name, "files": len(files), "evidence": [_entry(p) for p in files[:limit]]}


def evidence_tools(directory: Path | str | None) -> tuple[Tool, ...]:
    """Return the evidence tool over ``directory`` (``None``: it answers that no directory was given)."""
    root = None if directory is None else Path(directory)

    def handler(arguments: Arguments) -> dict[str, Any]:
        if root is None:
            msg = "this tool needs an evidence directory: start the server with --evidence-dir DIR"
            raise ValidationError(msg)
        return evidence_lookup(root, arguments)

    return (
        Tool(
            "evidence_lookup",
            "Read stored numbers evidence: latest per contract, or one contract's history; fingerprints checked.",
            {
                "contract": {"type": "string", "description": "contract name; omit to list contracts"},
                "limit": {"type": "integer", "description": f"newest files, 1..{MAX_LIMIT} (default {DEFAULT_LIMIT})"},
            },
            handler,
        ),
    )


__all__ = ["evidence_lookup", "evidence_tools"]
