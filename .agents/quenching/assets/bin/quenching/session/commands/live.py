"""`live` — the live Claude Code sessions, fixed fields only (see `quenching.session.live`).

Every row gains `questionOmitted`: the pending question of a session outside the current repository,
or outside the one `--cwd` names, is dropped, so no text of another project enters the caller's
context."""
from __future__ import annotations

import json
import os
from pathlib import Path

from quenching.common.output import OK, refuse
from quenching.session.worktrees import list_worktrees, same_repository
from quenching.session.live import read_live
from quenching.session.transcript import projects_root


def _projects(configured, root: Path) -> Path:
    """Transcripts live beside the sessions when only the Claude root is configured."""
    if configured and not os.environ.get("QUENCHING_TRANSCRIPTS_ROOT"):
        return root / "projects"
    return projects_root()


def _omit_foreign_questions(rows: list[dict], here: str | None) -> None:
    """Null the question of each session outside `here`'s repository; None keeps what
    `read_live` already omitted."""
    for row in rows:
        omit = (here is not None and row["pendingQuestion"] is not None
                and not same_repository(row["cwd"], here))
        row["questionOmitted"] = omit or row.get("questionOmitted", False)
        if omit:
            row["pendingQuestion"] = None


def cmd_live(args) -> int:
    configured = os.environ.get("QUENCHING_CLAUDE_ROOT")
    root = Path(configured) if configured else Path.home() / ".claude"
    if not (root / "sessions").is_dir():
        return refuse({"code": "se-no-sessions", "message": f"no sessions directory at {root}"},
                      args.json)
    cwds = None
    if args.cwd:
        cwds = [row["path"] for row in list_worktrees(args.cwd)] or [args.cwd]
    out = read_live(root, projects=_projects(configured, root), cwds=cwds,
                    asked=args.cwd)
    _omit_foreign_questions(out["sessions"], None if args.cwd else os.getcwd())
    out["ok"] = True
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        for row in out["sessions"]:
            print(f"{row['sessionId']}  {row['state']:<8} {row['cwd']}")
            if row["pendingQuestion"]:
                print(f"  ? {row['pendingQuestion']}")
            if row["questionOmitted"]:
                print("  ? (question omitted: outside this repository; --cwd PATH shows it)")
        print(f"{len(out['sessions'])} live session(s)")
    return OK
