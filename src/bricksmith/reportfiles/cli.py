"""The ``report-file`` command group: validate finished report files; exit 0 passed, 4 failed, 3 not verified."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION
from bricksmith.reportfiles.validators import (
    FAILED,
    PASSED,
    Verdict,
    validate_fields,
    validate_parity,
    validate_references,
    validate_schema,
)

if TYPE_CHECKING:
    import argparse


def _finish(args: argparse.Namespace, verdict: Verdict) -> int:
    emit(args, verdict.to_dict(), verdict.to_text())
    if verdict.verdict == PASSED:
        return EXIT_OK
    return EXIT_VALIDATION if verdict.verdict == FAILED else EXIT_CONFIG


def _schema(args: argparse.Namespace) -> int:
    return _finish(args, validate_schema(Path(args.file), Path(args.schema)))


def _references(args: argparse.Namespace) -> int:
    return _finish(args, validate_references(Path(args.file), args.key))


def _fields(args: argparse.Namespace) -> int:
    return _finish(args, validate_fields(Path(args.file), Path(args.model), args.entity_key, args.field_key))


def _parity(args: argparse.Namespace) -> int:
    return _finish(args, validate_parity(Path(args.file), Path(args.against), args.ignore))


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``report-file schema|references|fields|parity``; each only reads."""
    group = subparsers.add_parser("report-file", help="validate finished report files", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)

    schema = commands.add_parser("schema", help="validate a JSON file against a JSON Schema", parents=[global_parent()])
    schema.add_argument("file", help="the report file")
    schema.add_argument("--schema", required=True, help="the JSON Schema file (needs the report-files extra)")
    schema.set_defaults(handler=_schema)

    references = commands.add_parser("references", help="require unique reference ids", parents=[global_parent()])
    references.add_argument("file", help="the report file")
    references.add_argument("--key", default="id", help="the key holding a reference (default: id)")
    references.set_defaults(handler=_references)

    fields = commands.add_parser("fields", help="require fields to exist in a model", parents=[global_parent()])
    fields.add_argument("file", help="the report file")
    fields.add_argument("--model", required=True, help="JSON file mapping each entity to its field names")
    fields.add_argument("--entity-key", default="entity", help="the key naming an entity (default: entity)")
    fields.add_argument("--field-key", default="field", help="the key naming a field (default: field)")
    fields.set_defaults(handler=_fields)

    parity = commands.add_parser(
        "parity", help="require two files to hold the same document", parents=[global_parent()]
    )
    parity.add_argument("file", help="the report file")
    parity.add_argument("--against", required=True, help="the file to compare with")
    parity.add_argument("--ignore", action="append", default=[], help="a key to drop at any depth; repeatable")
    parity.set_defaults(handler=_parity)
