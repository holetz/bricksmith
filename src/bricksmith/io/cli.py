"""The ``credentials`` command group: store, delete and locate a local credential; never print a value.

``set`` reads the value from standard input (or a hidden prompt on a terminal), never from an argument, and stores it
in the local OS keyring (extra ``keyring``). ``which`` names the source of the credential chain that answers a
reference. Nothing here writes to a workspace.
"""

from __future__ import annotations

import getpass
import sys
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_CONFIG, EXIT_OK
from bricksmith.io.credentials import DEFAULT_ENV_PREFIX, DEFAULT_SERVICE, EnvSource, KeyringSource, as_ref
from bricksmith.io.errors import SecretError

if TYPE_CHECKING:
    import argparse

    from bricksmith.io.credentials import CredentialSource

#: The keyring backend; ``None`` imports the ``keyring`` package on first use. Tests replace it.
BACKEND: Any = None


def _keyring(args: argparse.Namespace) -> KeyringSource:
    return KeyringSource(service=args.service, backend=BACKEND)


def _read_value() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("value: ")
    return sys.stdin.read().rstrip("\r\n")


def _set(args: argparse.Namespace) -> int:
    ref = as_ref(args.ref)
    _keyring(args).store(ref, _read_value())
    emit(
        args,
        {"ref": str(ref), "service": args.service, "stored": True},
        f"stored {ref} in keyring service {args.service}",
    )
    return EXIT_OK


def _delete(args: argparse.Namespace) -> int:
    ref = as_ref(args.ref)
    deleted = _keyring(args).delete(ref)
    text = f"deleted {ref} from keyring service {args.service}" if deleted else f"{ref} was not stored"
    emit(args, {"deleted": deleted, "ref": str(ref), "service": args.service}, text)
    return EXIT_OK


def _which(args: argparse.Namespace) -> int:
    from bricksmith.io.credentials import WorkspaceSource, chain_resolver  # noqa: PLC0415

    ref = as_ref(args.ref)
    sources: list[CredentialSource] = []
    if args.workspace:
        from bricksmith.cli.common import context_from_args  # noqa: PLC0415
        from bricksmith.clients import Clients  # noqa: PLC0415

        sources.append(WorkspaceSource(Clients(context_from_args(args)).secrets()))
    sources += [_keyring(args), EnvSource(prefix=args.env_prefix)]
    try:
        source = chain_resolver(*sources).which(ref)
    except SecretError as error:
        emit(args, {"found": False, "reason": error.message, "ref": str(ref)}, error.message)
        return EXIT_CONFIG
    emit(args, {"found": True, "ref": str(ref), "source": source}, f"{ref} is answered by {source}")
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``credentials set|delete|which``."""
    group = subparsers.add_parser(
        "credentials", help="store and locate local credentials (keyring, env)", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)
    for name, handler, help_text in (
        ("set", _set, "store a credential in the local keyring; the value is read from stdin or a hidden prompt"),
        ("delete", _delete, "delete a credential from the local keyring"),
        ("which", _which, "name the source that answers a reference; never prints the value"),
    ):
        command = commands.add_parser(name, help=help_text, parents=[global_parent()])
        command.add_argument("ref", help="secret reference: <scope>/<key> or secret:<scope>/<key>")
        command.add_argument("--service", default=DEFAULT_SERVICE, help="keyring service name (default: bricksmith)")
        if name == "which":
            command.add_argument(
                "--env-prefix", default=DEFAULT_ENV_PREFIX, help="environment variable prefix of the env source"
            )
            command.add_argument(
                "--workspace", action="store_true", help="ask workspace secrets first (uses the selected context)"
            )
        command.set_defaults(handler=handler)
