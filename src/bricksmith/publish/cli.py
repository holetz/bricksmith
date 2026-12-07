"""The ``publish`` command: preview a staged run's publication group, and swap it with ``--apply``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, AuthorizationError, UsageError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.context import ExecutionContext
    from bricksmith.publish.plan import PublishPlan, PublishRecord
    from bricksmith.publish.swap import Publisher


def _spark_publisher(context: ExecutionContext) -> Publisher:
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used
    from bricksmith.publish.spark import SparkPublisher  # noqa: PLC0415

    return SparkPublisher(Clients(context).spark())


#: Builds the publisher of the explicit context (Delta through Spark); tests replace it.
publisher_factory: Callable[[ExecutionContext], Publisher] = _spark_publisher


def _ungranted(plan: PublishPlan, authorize: list[str]) -> list[str]:
    from bricksmith.publish.plan import PUBLISH  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.service import grants_from  # noqa: PLC0415

    granted = {(g.object, op) for g in grants_from(authorize) for op in g.operations}
    return [d.consumed for d in plan.destinations if d.protected and (d.consumed, PUBLISH) not in granted]


def _version(value: int | None) -> str:
    return "absent" if value is None else str(value)


def _preview(args: argparse.Namespace, plan: PublishPlan, backend: Publisher, ungranted: list[str]) -> int:
    rows: list[dict[str, Any]] = []
    lines = [f"group {plan.group}  ({len(plan.destinations)} tables; preview, nothing changes without --apply)"]
    for d in plan.destinations:
        version, ready = backend.version(d.consumed), backend.exists(d.staging)
        rows.append({**d.to_dict(), "current_version": version, "staging_exists": ready})
        note = "" if ready else "  staging missing"
        note += f"  protected: needs --authorize {d.consumed}:publish" if d.consumed in ungranted else ""
        lines.append(f"publish  {d.consumed} <- {d.staging}  version {_version(version)}  task {d.task_id}{note}")
    emit(args, {**plan.to_dict(), "applied": False, "destinations": rows}, "\n".join(lines))
    return EXIT_OK


def _summary(record: PublishRecord) -> str:
    lines = [
        f"{d.state:12} {d.consumed} <- {d.staging}  previous version {_version(d.previous_version)}"
        + (f"\n             {d.error}" if d.error else "")
        + (f"\n             finish by hand: {d.undo}" if d.undo else "")
        for d in record.destinations
    ]
    if record.error:
        lines.append(f"error      {record.error}")
    lines.append(f"outcome    {record.outcome}  (group {record.group})")
    return "\n".join(lines)


def _rollback_preview(args: argparse.Namespace, record: PublishRecord, backend: Publisher) -> int:
    from bricksmith.publish.swap import ROLLBACKABLE, check_rollbackable  # noqa: PLC0415 - keeps parser construction light

    check_rollbackable(record)
    rows: list[dict[str, Any]] = []
    lines = [f"rollback of group {record.group}  (preview, nothing changes without --apply)"]
    for d in reversed(record.destinations):
        acts = d.state in ROLLBACKABLE
        statement = backend.undo_statement(d.consumed, d.previous_version)
        rows.append(
            {**d.to_dict(), "action": statement if acts else None, "current_version": backend.version(d.consumed)}
        )
        lines.append(f"{'undo' if acts else 'leave':6} {d.consumed}  {d.state}" + (f"  {statement}" if acts else ""))
    emit(args, {**record.to_dict(), "applied": False, "destinations": rows}, "\n".join(lines))
    return EXIT_OK


def _rollback(args: argparse.Namespace) -> int:
    from bricksmith.errors import ConfigError  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.protection import require_origin  # noqa: PLC0415
    from bricksmith.publish.plan import ROLLED_BACK, PublishRecord  # noqa: PLC0415
    from bricksmith.publish.swap import rollback  # noqa: PLC0415

    path = Path(args.record)
    try:
        record = PublishRecord.from_json(path.read_text(encoding="utf-8"))
    except OSError as error:
        msg = f"cannot read the publish record {path}: {error.strerror or error}"
        raise UsageError(msg) from None
    except (ValueError, KeyError, TypeError, AttributeError):
        msg = f"{path} is not a publish record (write one with publish --out)"
        raise ConfigError(msg) from None
    context = context_from_args(args)
    backend = publisher_factory(context)
    if not args.apply:
        return _rollback_preview(args, record, backend)
    require_origin(args.project, context, "write")
    out = Path(args.out) if args.out else path

    def keep(updated: PublishRecord) -> None:
        out.write_text(updated.to_json(), encoding="utf-8")

    result = rollback(record, backend, on_record=keep)
    emit(args, result.to_dict(), _summary(result))
    return EXIT_OK if result.outcome == ROLLED_BACK else EXIT_RUN_FAILED


def _publish(args: argparse.Namespace) -> int:
    from bricksmith.protection import require_origin  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.publish.plan import PUBLISHED, build_publish_plan, load_groups, load_min_retention_days  # noqa: PLC0415
    from bricksmith.publish.swap import publish  # noqa: PLC0415
    from bricksmith.runner.report import RunReport  # noqa: PLC0415
    from bricksmith.runner.service import check_staging_rule, read_plan  # noqa: PLC0415

    if args.action == "rollback":
        if not args.record:
            msg = "publish rollback needs the publish record (publish --out RECORD)"
            raise UsageError(msg)
        return _rollback(args)
    if args.record:
        msg = f"unexpected argument {args.record!r}; to undo a publication use: publish rollback RECORD"
        raise UsageError(msg)
    if not args.plan:
        msg = "publish needs --plan (the staged plan the run applied), or: publish rollback RECORD"
        raise UsageError(msg)
    staged = read_plan(args.plan)
    check_staging_rule(staged, args.project)
    report = RunReport.from_json(Path(args.report).read_text(encoding="utf-8")) if args.report else None
    plan = build_publish_plan(staged, report=report, group=args.group, groups=load_groups(args.project))
    ungranted = _ungranted(plan, args.authorize)
    context = context_from_args(args)
    backend = publisher_factory(context)
    if not args.apply:
        return _preview(args, plan, backend, ungranted)
    if ungranted:
        msg = f"protected destinations need --authorize <table>:publish: {', '.join(ungranted)}"
        raise AuthorizationError(msg)
    require_origin(args.project, context, "write")
    out = Path(args.out) if args.out else None

    def keep(record: PublishRecord) -> None:
        if out is not None:
            out.write_text(record.to_json(), encoding="utf-8")

    record = publish(
        plan,
        backend,
        on_record=keep,
        drop_staging=args.drop_staging,
        min_retention_days=load_min_retention_days(args.project),
    )
    emit(args, record.to_dict(), _summary(record))
    return EXIT_OK if record.outcome == PUBLISHED else EXIT_RUN_FAILED


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``publish``."""
    command = subparsers.add_parser(
        "publish",
        help="publish a staged run's tables to their consumed names together or not at all, or roll a published group "
        "back (preview without --apply)",
        parents=[global_parent()],
    )
    command.add_argument(
        "action",
        nargs="?",
        choices=["rollback"],
        help="rollback: restore every table of a published group to the versions in its publish record",
    )
    command.add_argument("record", nargs="?", help="with rollback: the publish record (publish --out)")
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--plan", help="the staged plan the run applied (run plan --stage --out); needed to publish")
    command.add_argument(
        "--report", help="the run report (run apply --report); every task writing a member must have succeeded"
    )
    command.add_argument(
        "--group", default="", help="a group of [publish.groups] in bricksmith.toml (default: every staged table)"
    )
    command.add_argument(
        "--authorize", action="append", default=[], metavar="TABLE:publish", help="grant publishing a protected table"
    )
    command.add_argument(
        "--out",
        help="write the publish record (previous versions, states) here, before the first swap and after each; "
        "with rollback, the updated record (default: overwrite the given one)",
    )
    command.add_argument("--drop-staging", action="store_true", help="drop the staging tables after a full publication")
    command.add_argument("--apply", action="store_true", help="swap the tables; without it only print the preview")
    command.set_defaults(handler=_publish)
