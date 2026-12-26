"""``bricksmith portal``: serve the project portal, open it in the browser, or print every panel's summary.

``serve`` binds its socket before starting the server, so the address it reports is already accepting connections.
With ``--json`` the standard output carries exactly one line, the child contract a desktop app reads::

    {"ok": true, "url": "http://127.0.0.1:<port>/auth?nonce=<n>", "port": <port>, "pid": <pid>}
    {"ok": false, "code": "<code>", "message": "<why>"}

The codes are ``port-in-use``, ``missing-extra``, ``config``, ``usage`` and ``not-loopback``; the exit is non-zero
with the second form. A parent that passes ``BRICKSMITH_PORTAL_TOKEN`` in the environment holds the run's token and
can read the API with ``Authorization: Bearer``. FastAPI and uvicorn load only when the verb runs (``portal`` extra).
"""

from __future__ import annotations

import errno
import json
import os
import socket
import sys
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import (
    EXIT_CONFIG,
    EXIT_OK,
    EXIT_UNEXPECTED,
    EXIT_USAGE,
    BricksmithError,
    MissingExtraError,
    UsageError,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from fastapi import FastAPI

    from bricksmith.portal.config import PortalConfig
    from bricksmith.portal.registry import Registry

LOOPBACK = ("127.0.0.1", "::1", "localhost")


class StartError(BricksmithError):
    """The portal could not start; ``code`` is the handshake's."""

    def __init__(self, message: str, *, code: str, exit_code: int = EXIT_CONFIG) -> None:
        """Keep the handshake code and the exit code."""
        super().__init__(message)
        self.code, self.exit_code = code, exit_code


def _project(args: argparse.Namespace) -> Path:
    project = Path(args.project).resolve()
    if not project.is_dir():
        msg = f"--project {args.project}: not a directory"
        raise StartError(msg, code="usage", exit_code=EXIT_USAGE)
    return project


def settings(args: argparse.Namespace) -> tuple[Path, PortalConfig, Registry]:
    """Return the project, its ``[portal]`` settings with the flags applied, and the registry they enable."""
    from bricksmith.portal.config import load, with_flags  # noqa: PLC0415 - kept off the CLI's start-up path
    from bricksmith.portal.registry import Registry  # noqa: PLC0415

    project = _project(args)
    config = with_flags(
        load(project),
        profile=getattr(args, "profile", None),
        warehouse=getattr(args, "warehouse", None),
        panels=getattr(args, "panel", None),
        refresh_seconds=getattr(args, "refresh_seconds", None),
    )
    return project, config, Registry.load(enabled=config.panels)


def _bind(host: str, port: int) -> socket.socket:
    """Bind and listen on ``host:port`` (port 0 picks a free one); a taken port is ``port-in-use``."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1" if host == "localhost" else host, port))
        sock.listen(128)
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            msg = f"port {port} on {host} is already in use"
            raise StartError(msg, code="port-in-use") from None
        msg = f"cannot listen on {host}:{port}: {error.strerror or error}"
        raise StartError(msg, code="usage", exit_code=EXIT_USAGE) from None
    return sock


def build(args: argparse.Namespace) -> tuple[FastAPI, socket.socket, str]:
    """Return the portal app, its listening socket and the link a browser opens (a nonce link in local mode)."""
    from bricksmith.app.access import Access, parse_role_groups  # noqa: PLC0415 - kept off the CLI's start-up path
    from bricksmith.app.cache import ReadCache  # noqa: PLC0415
    from bricksmith.clients import import_extra  # noqa: PLC0415

    project, config, registry = settings(args)
    import_extra("fastapi", "portal")
    import_extra("uvicorn", "portal")
    from bricksmith.portal.server import create_portal  # noqa: PLC0415 - imports FastAPI
    from bricksmith.portal.session import Session, link  # noqa: PLC0415

    common = {"project": project, "config": config, "read_only": args.read_only, "cache": ReadCache()}
    if args.on_behalf_of:
        if not args.allow_host:
            msg = "--on-behalf-of needs --allow-host: the host name the platform proxy forwards"
            raise StartError(msg, code="usage", exit_code=EXIT_USAGE)
        roles = parse_role_groups(args.role_group or [])
        groups = None
        if roles:
            from bricksmith.app.cli import groups_for  # noqa: PLC0415 - the monitoring app's group reader

            groups = groups_for(os.environ.get("DATABRICKS_HOST", ""))
        port = int(os.environ.get("DATABRICKS_APP_PORT") or args.port)
        sock = _bind("0.0.0.0", port)  # noqa: S104 - an app listens for the platform proxy
        app = create_portal(
            registry, allowed_hosts=tuple(args.allow_host), on_behalf_of=True, access=Access(roles, groups_for=groups),
            **common,
        )  # fmt: skip
        return app, sock, f"http://0.0.0.0:{sock.getsockname()[1]}"
    if args.host not in LOOPBACK:
        msg = f"--host {args.host}: a local portal listens on loopback only ({', '.join(LOOPBACK)})"
        raise StartError(msg, code="not-loopback", exit_code=EXIT_USAGE)
    if args.role_group or args.allow_host:
        msg = "--role-group and --allow-host need --on-behalf-of"
        raise StartError(msg, code="usage", exit_code=EXIT_USAGE)
    try:
        session = Session.from_environment()
    except ValueError as error:
        raise StartError(str(error), code="config") from None
    sock = _bind(args.host, args.port)
    port = sock.getsockname()[1]
    shown = "[::1]" if args.host == "::1" else args.host
    hosts = (f"{shown}:{port}", f"127.0.0.1:{port}", f"localhost:{port}")
    app = create_portal(registry, allowed_hosts=hosts, session=session, **common)
    return app, sock, link(session, args.host, port)


def _code(error: BricksmithError) -> str:
    if isinstance(error, StartError):
        return error.code
    if isinstance(error, MissingExtraError):
        return "missing-extra"
    if isinstance(error, UsageError):
        return "usage"
    return "config"


def _serve(args: argparse.Namespace, *, browse: bool = False) -> int:
    try:
        app, sock, url = build(args)
    except BricksmithError as error:
        if not args.json:
            raise
        line = {"ok": False, "code": _code(error), "message": error.message}
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
        return error.exit_code or EXIT_UNEXPECTED
    port = sock.getsockname()[1]
    app.state.portal.warm()  # the first page and the first tray poll find the summaries cached
    if args.json:
        sys.stdout.write(json.dumps({"ok": True, "url": url, "port": port, "pid": os.getpid()}) + "\n")
    else:
        sys.stdout.write(f"project portal on port {port} (Ctrl+C stops it)\nopen: {url}\n")
    sys.stdout.flush()
    if browse or args.open:
        webbrowser.open(url)
    import uvicorn  # noqa: PLC0415 - checked by build(); loaded where used

    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    server.run(sockets=[sock])
    return EXIT_OK


def _waiting(aggregate: Mapping[str, Any]) -> str:
    """Say how many items wait: a floor when something was not read, and no number when that floor is zero."""
    count = aggregate["waiting"]
    if not any(row["unread"] or row["partial"] for row in aggregate["panels"]):
        return f"{count} waiting"
    return f"at least {count} waiting" if count else "how many wait is not known"


def _panels(args: argparse.Namespace) -> int:
    from bricksmith.portal.panel import PortalContext  # noqa: PLC0415 - kept off the CLI's start-up path

    project, config, registry = settings(args)
    aggregate = registry.aggregate(PortalContext(project, config))
    whole = aggregate["state"] if aggregate["set_up"] else "nothing is set up"
    lines = [f"{whole} · {_waiting(aggregate)} · {project.name}"]
    for row in aggregate["panels"]:
        why = f" ({row['reason']})" if row["reason"] else ""
        state = "not set up" if row["unset"] else row["state"]
        lines.append(f"  {state:<10} {row['id']:<16} {row['text'] or row['title']}{why}")
    emit(args, aggregate, "\n".join(lines))
    return EXIT_OK


def _options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    parser.add_argument("--warehouse", help="SQL warehouse id the data panels read (overrides [portal] warehouse)")
    parser.add_argument("--panel", action="append", help="show only this panel id (repeatable; overrides [portal])")
    parser.add_argument("--refresh-seconds", type=int, help="how often the shell refreshes (overrides [portal])")


def _serve_options(parser: argparse.ArgumentParser) -> None:
    _options(parser)
    parser.add_argument("--host", default="127.0.0.1", help="loopback address to bind (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="port to bind (default 0: a free port)")
    parser.add_argument("--read-only", action="store_true", help="refuse every change through the portal")
    parser.add_argument("--open", action="store_true", help="open the portal in the browser once it listens")
    parser.add_argument("--on-behalf-of", action="store_true", help="run as a Databricks App: authorize the caller")
    parser.add_argument(
        "--allow-host", action="append", default=[], help="with --on-behalf-of: a Host the proxy sends (repeatable)"
    )
    parser.add_argument(
        "--role-group",
        action="append",
        default=[],
        metavar="ROLE=GROUP[,GROUP]",
        help="with --on-behalf-of: map a workspace group to viewer, operator or approver (repeatable)",
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``portal`` and its verbs."""
    group = subparsers.add_parser("portal", help="the project portal: one shell over the project's fronts")
    verbs = group.add_subparsers(dest="command", required=True)
    serve = verbs.add_parser("serve", help="serve the portal (local, or a Databricks App)", parents=[global_parent()])
    _serve_options(serve)
    serve.set_defaults(handler=_serve)
    opener = verbs.add_parser("open", help="serve the portal and open it in the browser", parents=[global_parent()])
    _serve_options(opener)
    opener.set_defaults(handler=lambda args: _serve(args, browse=True))
    panels = verbs.add_parser("panels", help="print every panel's summary, without a server", parents=[global_parent()])
    _options(panels)
    panels.set_defaults(handler=_panels)


__all__ = ["StartError", "build", "register", "settings"]
