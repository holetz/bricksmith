"""The reader of `rules.json`, the declarative rules the hook bodies judge by (the file the deploy
generates beside the bodies; the TypeScript plugin reads the same one).

A body loads this file by path and asks for what its decision needs: `constants()` for the shared
constants, `git(start)` for the `shared.git` keys of the repository holding `start`, `generated(root)`
for the generated surface. The file is read at most once per process and only when asked, so a
decision that needs no rule pays no read. Absent, unreadable or malformed, every answer is empty and
the body fails open. Imports nothing of `cq` and starts no process.
"""
import json
import os

NAME = "rules.json"
RELATIVE = os.path.join(".agents", "quenching", "assets", "hooks", NAME)
_CACHE: dict = {}
_UNREADABLE: list = []


def _read(path: str) -> dict:
    if path not in _CACHE:
        try:
            with open(path, encoding="utf-8-sig") as handle:
                document = json.load(handle)
        except (OSError, ValueError):
            document = None
            _UNREADABLE.append(path)
        _CACHE[path] = document if isinstance(document, dict) else {}
    return _CACHE[path]


def unreadable() -> list:
    """The `rules.json` paths this process could not read or parse, for a body that warns."""
    return list(_UNREADABLE)


def _walk(start) -> str | None:
    """The `rules.json` of the nearest repository above `start`, or None."""
    if not start:
        return None
    path = os.path.abspath(start)
    while True:
        candidate = os.path.join(path, RELATIVE)
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _section(document: dict, key: str) -> dict:
    value = document.get(key)
    return value if isinstance(value, dict) else {}


def constants(start=None) -> dict:
    """The shared constants: from the file beside the bodies, else from the repository above `start`
    (the working directory when omitted)."""
    beside = os.path.join(os.path.dirname(os.path.abspath(__file__)), NAME)
    path = beside if os.path.isfile(beside) else _walk(start or os.getcwd())
    return _section(_read(path), "constants") if path else {}


def git(start) -> dict:
    """The `shared.git` keys of the repository holding `start`; `{}` when it has no `rules.json`."""
    path = _walk(start)
    return _section(_read(path), "git") if path else {}


def generated(root: str) -> dict:
    """The generated surface (`prefixes`, `files`) the repository at `root` declares."""
    path = os.path.join(root, RELATIVE)
    return _section(_read(path), "generated") if os.path.isfile(path) else {}
