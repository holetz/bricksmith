"""Whether the session a slot lock names is still running.

Claude Code lists its running sessions in `<config>/sessions/<pid>.json`. OpenCode serves every
session from one process, so only the last write it made for the session says anything. Where
neither answers (another host, a session neither lists, no store), the age of the lock decides:
a young one is presumed live. Only an entry whose process is gone is a positive sign of an end;
every other death is by silence, and the session may come back.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import time
from pathlib import Path

CLAUDE_ID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# Fixed names: OpenCode 2's tables and OpenCode 1's.
TABLES = (("session_v2", "id"), ("session", "id"), ("session_message", "session_id"),
          ("session_part", "session_id"), ("message", "session_id"), ("part", "session_id"))
LIVE, ENDED, SILENT = "live", "ended", "silent"


def _claude(session: str) -> bool | None:
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "sessions"
    if not CLAUDE_ID.fullmatch(session) or not root.is_dir():
        return None
    from quenching.session.live import _alive

    listed = None
    for path in root.glob("*.json"):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(info, dict) and info.get("sessionId") == session:
            if _alive(info.get("pid")):
                return True
            listed = False
    return listed


def _opencode(session: str, window_s: float) -> bool | None:
    from quenching.session.commands.cache import opencode_db

    path = opencode_db(None)
    if not session.startswith("ses_") or not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            stamps = [db.execute(f"SELECT max(time_updated) FROM {table} WHERE {key} = ?",  # noqa: S608
                                 (session,)).fetchone()[0]
                      for table, key in TABLES if table in tables]
        finally:
            db.close()
        stamps = [s for s in stamps if s is not None]
        return time.time() - max(stamps) / 1000 < window_s if stamps else None
    except (sqlite3.Error, TypeError):
        return None


def judge(holder: dict, window_minutes: int, lock_is_recent) -> str:
    """`LIVE`, `ENDED` or `SILENT` for `holder` (`{session, host, date}`). `lock_is_recent`
    answers where the session itself cannot be asked."""
    session = holder.get("session") or ""
    if holder.get("host") == socket.gethostname():
        try:
            listed = _claude(session)
            if listed is not None:
                return LIVE if listed else ENDED
            wrote = _opencode(session, window_minutes * 60)
        except ImportError:  # a target deployed without the session pillar
            wrote = None
        if wrote is not None:
            return LIVE if wrote else SILENT
    return LIVE if lock_is_recent(holder) else SILENT
