"""`cq git workarea` — resolve and create one subject folder of the work area.

The resolution and the writes (the folder, the shared link) are `quenching.common.workarea.ensure`'s;
this verb prints them.
"""
from __future__ import annotations

import os

from quenching.common.git import _git
from quenching.common.output import emit, refuse
from quenching.common.paths import native_path
from quenching.common.workarea import WorkAreaRefusal, ensure


def cmd_workarea(args) -> int:
    repo = native_path(_git(os.getcwd(), "rev-parse", "--show-toplevel").strip())
    if not repo:
        return refuse({"code": "git-workarea-not-repository",
                       "message": "the current directory is not inside a git repository"},
                      args.json)
    try:
        payload = ensure(repo, args.subject, spec=args.spec, slug_text=args.slug)
    except WorkAreaRefusal as exc:
        return refuse(exc.err, args.json)
    human = payload["path"]
    if not payload["declared"]:
        human += "\n(shared.workArea is not declared: the legacy .quenching/ of this checkout)"
    if payload.get("warning"):
        human += f"\n[warning: {payload['warning']}]"
    if payload.get("layout"):
        human += "\n" + "\n".join(f"  {line}" for line in payload["layout"].values())
    emit(args.json, payload, human)
    return 0
