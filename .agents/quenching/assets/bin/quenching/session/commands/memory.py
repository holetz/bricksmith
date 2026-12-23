"""`memory` — the folder where Claude Code keeps the current repository's project memory.

The caller deletes files from the folder this verb names, so it never looks above the repository,
and it says when the folder is not proven to be this repository's alone: two directories such as
`a_b` and `a-b` share one. The proof is the directory its session transcripts recorded. No folder
of another project is ever listed. When both spellings of the same directory hold memories, the
answer is one folder and `other` is the second, each with its own proof."""
from __future__ import annotations

import os
from pathlib import Path

from quenching.common.output import FINDINGS, OK, emit, refuse
from quenching.session.transcript import project_dirs, projects_root, repository_dirs, started_in
from quenching.session.worktrees import _common_dir, _main_path, same_repository


def _places(cwd: Path) -> list[Path]:
    """`cwd` up to its checkout's root, then the main checkout, where a worktree's memory lives."""
    common = _common_dir(os.fspath(cwd))
    main = _main_path(common, os.fspath(cwd)) if common else None
    return list(dict.fromkeys([*repository_dirs(cwd), *([Path(main)] if main else [])]))


def _row(place: Path, project: Path, cwd: Path) -> dict:
    own = foreign = 0
    for transcript in project.glob("*.jsonl"):
        where = started_in(transcript)
        if where is not None:
            here = same_repository(where, cwd)
            own, foreign = own + here, foreign + (not here)
    files = sorted(f.name for f in (project / "memory").glob("*.md"))
    return {"directory": str(project / "memory"), "of": str(place),
            "confirmed": own > 0 and foreign == 0, "ownSessions": own, "foreignSessions": foreign,
            "memories": sum(name != "MEMORY.md" for name in files), "files": files}


def locate(cwd: Path, root: Path) -> dict | None:
    """The nearest folder that holds memory and is proven this repository's; without one, the
    nearest that holds memory, then the nearest empty one. Between the two spellings of one
    directory, the one with memories answers, and the second one with memories goes in `other`."""
    folders = project_dirs(root)
    rows = []
    for place in _places(cwd):
        pair = [_row(place, project, cwd) for project in folders(place) if (project / "memory").is_dir()]
        pair.sort(key=lambda row: (not row["memories"], not row["files"], not row["confirmed"]))
        if len(pair) > 1 and pair[1]["memories"]:
            pair[0]["other"] = {**pair[1], **_doubt(pair[1])}
        rows += pair[:1]
    rows.sort(key=lambda row: (not row["files"], not row["confirmed"]))   # stable: nearest first
    return rows[0] if rows else None


def _doubt(row: dict) -> dict:
    """The code and the message of a folder that is not proven, else nothing."""
    if not row["files"] or row["confirmed"]:
        return {}
    return {"code": "se-memory-unconfirmed",
            "message": ("this folder is not proven to belong to this repository alone "
                        f"({row['ownSessions']} session(s) of it, {row['foreignSessions']} of another "
                        "directory): delete nothing before a person confirms the path")}


def _lines(row: dict) -> list[str]:
    return [f"{row['directory']}  {row['memories']} memories, of {row['of']}", *(f"  {f}" for f in row["files"]),
            *filter(None, [_doubt(row).get("message")])]


def cmd_memory(args) -> int:
    cwd = Path.cwd().resolve()
    row = locate(cwd, projects_root())
    if row is None:
        return refuse({"code": "se-no-memory", "message": f"no memory folder for the repository of {cwd}"},
                      args.json)
    doubt = _doubt(row)
    lines = _lines(row)
    if "other" in row:
        lines += ["also, in the other spelling of the same directory:", *_lines(row["other"])]
    emit(args.json, {"ok": not doubt, **row, **doubt}, "\n".join(lines))
    return FINDINGS if doubt else OK
