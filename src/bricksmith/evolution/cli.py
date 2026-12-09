"""The ``schema`` command group: diff, plan, apply, guard, maintain, relocate, codemod and column renames."""

from __future__ import annotations

import dataclasses
import functools
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from bricksmith.evolution.declaration import load_declaration, load_live_snapshot, task_declaration
from bricksmith.evolution.diff import diff_schemas
from bricksmith.evolution.maintenance import OPERATIONS, plan_maintenance, run_maintenance
from bricksmith.evolution.planner import EvolutionPolicy, plan_migration

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.evolution.declaration import Declaration
    from bricksmith.evolution.model import TableSchema


def _spark(args: argparse.Namespace) -> object:
    from bricksmith.clients import Clients  # noqa: PLC0415 - keeps parser construction light

    return Clients(context_from_args(args)).spark()


def _policy(args: argparse.Namespace, base: EvolutionPolicy) -> EvolutionPolicy:
    return dataclasses.replace(
        base,
        narrowing="checked" if args.narrowing else base.narrowing,
        incompatible="checked" if args.incompatible else base.incompatible,
        destructive=base.destructive or args.allow_destructive,
    )


def _declared(args: argparse.Namespace) -> Declaration:
    """Load ``--declared``, or read the declaration of the Table task ``table`` names and target its table."""
    if args.declared:
        return load_declaration(args.declared)
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - discovery only when a task id is given

    args.table, declaration = task_declaration(load_graph(args.project), args.table)
    return declaration


def _live(args: argparse.Namespace) -> TableSchema:
    if args.live:
        return load_live_snapshot(args.live)
    from bricksmith.evolution.apply import read_live  # noqa: PLC0415 - Spark only when reading a table

    return read_live(_spark(args), args.table)


def _diff(args: argparse.Namespace) -> int:
    declaration = _declared(args)
    policy = _policy(args, declaration.policy)
    changes = diff_schemas(declaration.schema, _live(args), policy.renames)
    text = "\n".join(f"{c.kind} {c.path}: {c.before} -> {c.after}" for c in changes) or "no differences"
    emit(args, {"changes": [c.to_dict() for c in changes], "table": args.table}, text)
    return EXIT_VALIDATION if changes and args.check else EXIT_OK


def _plan(args: argparse.Namespace) -> int:
    declaration = _declared(args)
    plan = plan_migration(args.table, declaration.schema, _live(args), _policy(args, declaration.policy))
    emit(args, plan.to_dict(), plan.to_text())
    return EXIT_OK if plan.ok else EXIT_VALIDATION


def _apply(args: argparse.Namespace) -> int:
    from bricksmith.evolution.apply import migrate  # noqa: PLC0415 - Spark only when applying

    declaration = _declared(args)
    result = migrate(_spark(args), args.table, declaration.schema, _policy(args, declaration.policy))
    text = result.plan.to_text() + ("\napplied" if result.applied else "")
    emit(args, result.to_dict(), text)
    return EXIT_OK


def _maintain(args: argparse.Namespace) -> int:
    declaration = _declared(args)
    plan = plan_maintenance(args.table, declaration.maintenance, tuple(args.only) if args.only else None)
    if args.run:
        run_maintenance(_spark(args), plan)  # type: ignore[arg-type]
    emit(
        args,
        {**plan.to_dict(), "ran": args.run},
        plan.to_text() + ("\nran" if args.run else "\n(plan only; add --run)"),
    )
    return EXIT_OK


def _guard(args: argparse.Namespace) -> int:
    from bricksmith.evolution.guard import guard, load_consumers  # noqa: PLC0415 - git and discovery only when guarding

    consumers = load_consumers(args.consumers) if args.consumers else None
    report = guard(args.project, args.base, consumers)
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def _relocation_clients(args: argparse.Namespace) -> tuple[object, object]:
    """Return the Spark session and workspace client of the explicit context (replaced by fakes in tests)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - keeps parser construction light

    clients = Clients(context_from_args(args))
    return clients.spark(), clients.workspace()


def _relocate(args: argparse.Namespace) -> int:
    from bricksmith.evolution.relocate import (  # noqa: PLC0415 - Spark only when relocating
        Journal,
        apply_relocation,
        default_journal,
        load_relocation_map,
        plan_live,
    )

    relocation = load_relocation_map(args.map)
    journal = Journal.read(args.journal or default_journal(args.map))
    spark, workspace = _relocation_clients(args)
    plan = plan_live(spark, relocation, workspace=workspace, journal=journal)
    ran: tuple[str, ...] = ()
    if args.apply and plan.ok:
        ran = tuple(f"{s.source} -> {s.target}" for s in apply_relocation(spark, plan, journal))
    suffix = "\napplied: " + ", ".join(ran) if ran else ("" if args.apply else "\n(preview only; add --apply)")
    emit(args, {**plan.to_dict(), "applied": list(ran), "journal": str(journal.path)}, plan.to_text() + suffix)
    return EXIT_OK if plan.ok else EXIT_VALIDATION


def _codemod(args: argparse.Namespace) -> int:
    from bricksmith.evolution.codemod import DEFAULT_INCLUDE, apply_codemod, plan_codemod  # noqa: PLC0415
    from bricksmith.evolution.relocate import load_relocation_map  # noqa: PLC0415

    plan = plan_codemod(args.root, load_relocation_map(args.map), tuple(args.include or DEFAULT_INCLUDE))
    written = apply_codemod(plan) if args.apply else ()
    suffix = "\nwritten" if args.apply else "\n(preview only; add --apply)"
    emit(args, {**plan.to_dict(), "written": list(written)}, plan.to_text() + suffix)
    return EXIT_OK


def _schema_reader(spark: object) -> Callable[[str], TableSchema]:
    """Return the live-schema reader of ``spark`` (replaced by a fake in tests)."""
    from bricksmith.evolution.apply import read_live  # noqa: PLC0415 - Spark only when reading live tables

    return functools.partial(read_live, spark)


def _rename_columns(args: argparse.Namespace) -> int:
    from bricksmith.evolution.column_rename import (  # noqa: PLC0415 - Spark only when renaming
        RenameJournal,
        apply_column_renames,
        apply_refusals,
        default_journal,
        load_column_rename_map,
        plan_live,
        rehearse,
    )

    rename_map = load_column_rename_map(args.map)
    journal = RenameJournal.read(args.journal or default_journal(args.map))
    spark, workspace = _relocation_clients(args)
    read = _schema_reader(spark)
    plan = plan_live(spark, rename_map, workspace=workspace, read=read)
    payload: dict[str, object] = {**plan.to_dict(), "journal": str(journal.path)}
    if args.rehearse:
        results = rehearse(spark, plan, journal, read=read)
        payload["rehearsals"] = [r.to_dict() for r in results]
        lines = [
            f"rehearsal {r.table} on {r.clone}: {'passed' if r.passed else 'failed: ' + r.reason}" for r in results
        ]
        lines += [f"not rehearsed: {step}" for r in results for step in r.not_rehearsed]
        emit(args, payload, "\n".join([plan.to_text(), *lines]))
        return EXIT_OK if all(r.passed for r in results) else EXIT_VALIDATION
    if args.apply:
        ran = apply_column_renames(spark, plan, journal, read=read)
        tables = journal.data.get("tables", {})
        restore = [str(e["restore"]) for e in tables.values() if e.get("restore")]
        payload.update(applied=list(ran), restore=restore)
        text = "\n".join([plan.to_text(), *(f"applied: {r}" for r in ran), *(f"restore with: {r}" for r in restore)])
        emit(args, payload, text)
        return EXIT_OK
    gate = apply_refusals(plan, journal)
    payload["apply_refusals"] = list(gate)
    lines = [f"apply would refuse: {r}" for r in gate if r not in plan.refusals]
    emit(args, payload, "\n".join([plan.to_text(), *lines, "(preview only; add --rehearse, then --apply)"]))
    return EXIT_OK if not plan.refusals else EXIT_VALIDATION


def _rename_codemod(args: argparse.Namespace) -> int:
    from bricksmith.evolution.codemod import DEFAULT_INCLUDE, apply_codemod  # noqa: PLC0415
    from bricksmith.evolution.column_codemod import plan_column_codemod  # noqa: PLC0415
    from bricksmith.evolution.column_rename import default_journal, load_column_rename_map  # noqa: PLC0415

    exclude = (args.map, args.journal or default_journal(args.map))
    include = tuple(args.include or DEFAULT_INCLUDE)
    plan = plan_column_codemod(args.root, load_column_rename_map(args.map), include, exclude=exclude)
    written = apply_codemod(plan.plan) if args.apply else ()
    suffix = "\nwritten" if args.apply else "\n(preview only; add --apply)"
    emit(args, {**plan.to_dict(), "written": list(written)}, plan.to_text() + suffix)
    return EXIT_OK


def _common(parser: argparse.ArgumentParser, *, policy: bool) -> None:
    parser.add_argument("table", help="three-part table name, or a Table task id when --declared is omitted")
    parser.add_argument("--declared", help="declaration file (.toml or .json); omit it to use the task's attributes")
    parser.add_argument("--project", default=".", help="project root for a task id (default: .)")
    if policy:
        parser.add_argument("--narrowing", action="store_true", help="allow narrowing after a lossless check")
        parser.add_argument("--incompatible", action="store_true", help="allow incompatible families after a check")
        parser.add_argument("--allow-destructive", action="store_true", help="allow dropping columns")


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``schema`` group."""
    group = subparsers.add_parser("schema", help="schema evolution and maintenance", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("diff", help="compare declared and live state", parents=[global_parent()])
    _common(diff, policy=True)
    diff.add_argument("--live", help="read the live state from a snapshot file instead of the workspace")
    diff.add_argument("--check", action="store_true", help="exit 4 when there are differences")
    diff.set_defaults(handler=_diff)
    plan = commands.add_parser("plan", help="plan the migration (no effects)", parents=[global_parent()])
    _common(plan, policy=True)
    plan.add_argument("--live", help="read the live state from a snapshot file instead of the workspace")
    plan.set_defaults(handler=_plan)
    apply = commands.add_parser("apply", help="plan, apply and verify the migration", parents=[global_parent()])
    _common(apply, policy=True)
    apply.set_defaults(handler=_apply)
    guard = commands.add_parser(
        "guard",
        help="fail a change that removes or retypes a published column, or removes a view a consumer still reads",
        parents=[global_parent()],
    )
    guard.add_argument("--base", required=True, help="git ref to compare the working tree with (a branch, tag or sha)")
    guard.add_argument("--project", default=".", help="project root (default: .)")
    guard.add_argument(
        "--consumers",
        help='JSON file mapping a consumer label to the logical names it reads, e.g. {"dashboard:sales": ["orders"]}',
    )
    guard.set_defaults(handler=_guard)
    maintain = commands.add_parser("maintain", help="plan (and with --run, run) maintenance", parents=[global_parent()])
    _common(maintain, policy=False)
    maintain.add_argument("--only", action="append", choices=OPERATIONS, help="restrict to one operation (repeatable)")
    maintain.add_argument("--run", action="store_true", help="run the maintenance; without it only the plan is shown")
    maintain.set_defaults(handler=_maintain)
    relocate = commands.add_parser(
        "relocate",
        help="rename or move tables from a map, keeping Delta history (default: preview)",
        parents=[global_parent()],
    )
    relocate.add_argument("map", help="relocation map (.toml or .json) with a [moves] table of source = target")
    relocate.add_argument("--journal", help="progress journal for resuming (default: <map stem>.journal.json)")
    relocate.add_argument("--apply", action="store_true", help="run the moves (default: preview only)")
    relocate.set_defaults(handler=_relocate)
    codemod = commands.add_parser(
        "codemod",
        help="rewrite references to moved tables in a repository (default: preview)",
        parents=[global_parent()],
    )
    codemod.add_argument("map", help="the same relocation map")
    codemod.add_argument("--root", default=".", help="directory to rewrite (default: .)")
    codemod.add_argument("--include", action="append", help="file name pattern to scan (repeatable)")
    codemod.add_argument("--apply", action="store_true", help="write the files (default: print the diff)")
    codemod.set_defaults(handler=_codemod)
    columns = commands.add_parser(
        "rename-columns",
        help="rename columns across tables from a map: preview, --rehearse on clones, then --apply",
        parents=[global_parent()],
    )
    columns.add_argument("map", help='rename map (.toml or .json) with [tables."c.s.t"] old = new and rehearsal_schema')
    columns.add_argument("--journal", help="rehearsal and progress journal (default: <map stem>.journal.json)")
    mode = columns.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="rehearse every table on a shallow clone and record it")
    mode.add_argument("--apply", action="store_true", help="apply after a passing rehearsal (default: preview only)")
    columns.set_defaults(handler=_rename_columns)
    rename_codemod = commands.add_parser(
        "rename-codemod",
        help="rewrite references to renamed columns in files that name a mapped table (default: preview)",
        parents=[global_parent()],
    )
    rename_codemod.add_argument("map", help="the same rename map")
    rename_codemod.add_argument("--journal", help="the map's journal, never rewritten (default: beside the map)")
    rename_codemod.add_argument("--root", default=".", help="directory to rewrite (default: .)")
    rename_codemod.add_argument("--include", action="append", help="file name pattern to scan (repeatable)")
    rename_codemod.add_argument("--apply", action="store_true", help="write the files (default: print the diff)")
    rename_codemod.set_defaults(handler=_rename_codemod)
