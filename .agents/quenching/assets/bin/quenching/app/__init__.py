"""The `app` pillar — opens the quenching-desktop app on a project, when it is installed."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

from quenching.common.output import NoAbbrevParser, emit, refuse
from quenching.common.version import VERSION
from quenching.portal import registry
from quenching.portal.registry import PortalRefusal

DESKTOP_SCHEMA = 1
APP_BINARY = "quenching-desktop"


def desktop_path() -> pathlib.Path:
    """`desktop.json`, beside the registry: the app writes it on every start, `cq` only reads it."""
    return registry.registry_path().with_name("desktop.json")


def build_parser() -> NoAbbrevParser:
    p = NoAbbrevParser(prog="cq app", description="open the quenching-desktop app")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    sub = p.add_subparsers(dest="cmd")
    sp = sub.add_parser("open", help="open the app on a project; the browser is the caller's fallback")
    sp.add_argument("--project", metavar="FOLDER", default=".",
                    help="a folder inside the repository to open (default: the current directory)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    return p


def installed_app() -> str | None:
    """The app's executable: the path the app recorded in `desktop.json`, else `quenching-desktop`
    on the PATH, else None."""
    try:
        data = json.loads(desktop_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("schemaVersion") == DESKTOP_SCHEMA:
        exe = data.get("exe")
        if isinstance(exe, str) and os.path.isfile(exe) and os.access(exe, os.X_OK):
            return exe
    return shutil.which(APP_BINARY)


def launch(exe: str, name: str) -> None:
    """Start the app detached from this process: a running instance gets the project through its
    single-instance hand-off and the new process exits at once."""
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([exe, "--project", name], **kwargs)


def open_project(folder: str) -> dict:
    """Register the repository holding `folder`, mark it recent, and launch the app on it."""
    exe = installed_app()
    if exe is None:
        raise PortalRefusal("app-not-installed",
                            "quenching-desktop is not installed (no desktop.json and none on the "
                            "PATH); open the portal in the browser with `cq portal serve --open`")
    added = registry.add(folder)
    name = added["project"]["name"]
    registry.touch(name)
    launch(exe, name)
    return {"project": name, "path": added["project"]["path"], "exe": exe}


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"cq app {VERSION}")
        return 0
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.error("choose open")
    try:
        result = open_project(args.project)
    except PortalRefusal as exc:
        return refuse({"code": exc.code, "exit": 2, "message": exc.message}, args.json)
    except OSError as exc:
        return refuse({"code": "app-launch-failed", "exit": 2,
                       "message": f"the app could not be started: {exc}"}, args.json)
    emit(args.json, {"ok": True, **result}, f"opened {result['project']} in {result['exe']}")
    return 0
