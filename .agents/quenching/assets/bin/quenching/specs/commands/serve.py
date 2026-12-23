"""`cq specs serve` — an alias of `cq portal serve` (spec 2695): the same project portal, over the
store of the root this command resolved. `cq` lends `portal.store` to the `specs` pillar too, so
the portal finds the store whichever door opened it."""
from __future__ import annotations

import os


def cmd_serve(args, root: str, out) -> int:  # noqa: ARG001 — the dispatch signature of every verb
    from quenching.portal.server import cmd_serve as portal_serve
    # The portal serves the repository of the current directory: `--root` moves it there.
    os.chdir(root)
    # A write may reach git on the human's click: a credential prompt must never wait behind it.
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
    return portal_serve(args)
