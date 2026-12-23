"""The `portal` pillar — `cq portal serve`, the project portal over the store of the current project."""
from __future__ import annotations

import argparse

from quenching.common.output import NoAbbrevParser
from quenching.common.version import VERSION


def build_parser() -> argparse.ArgumentParser:
    p = NoAbbrevParser(prog="cq portal",
                       description="serve the project portal over the current project's specs")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    sub = p.add_subparsers(dest="cmd")
    sp = sub.add_parser("serve", help="one loopback portal over the project of the current directory")
    sp.add_argument("--port", type=int, default=0, help="port (default: a free one)")
    sp.add_argument("--host", default="127.0.0.1", help="loopback address only")
    sp.add_argument("--read-only", action="store_true", dest="read_only",
                    help="disable every write route on the server")
    sp.add_argument("--open", action="store_true", help="open the URL in the browser")
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    return p


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"cq portal {VERSION}")
        return 0
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.error("choose serve")
    from quenching.portal.server import cmd_serve
    return cmd_serve(args)
