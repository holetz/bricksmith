"""The ``publish`` command: preview a staged run's publication group, and swap it with ``--apply``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, AuthorizationError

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


def _publish(args: argparse.Namespace) -> int:
    from bricksmith.protection import require_origin  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.publish.plan import PUBLISHED, build_publish_plan, load_groups  # noqa: PLC0415
    from bricksmith.publish.swap import publish  # noqa: PLC0415
    from bricksmith.runner.report import RunReport  # noqa: PLC0415
    from bricksmith.runner.service import check_staging_rule, read_plan  # noqa: PLC0415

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

    record = publish(plan, backend, on_record=keep, drop_staging=args.drop_staging)
    emit(args, record.to_dict(), _summary(record))
    return EXIT_OK if record.outcome == PUBLISHED else EXIT_RUN_FAILED


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``publish``."""
    command = subparsers.add_parser(
        "publish",
        help="publish a staged run's tables to their consumed names together or not at all (preview without --apply)",
        parents=[global_parent()],
    )
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--plan", required=True, help="the staged plan the run applied (run plan --stage --out)")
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
        "--out", help="write the publish record (previous versions, states) here, before the first swap and after each"
    )
    command.add_argument("--drop-staging", action="store_true", help="drop the staging tables after a full publication")
    command.add_argument("--apply", action="store_true", help="swap the tables; without it only print the preview")
    command.set_defaults(handler=_publish)
