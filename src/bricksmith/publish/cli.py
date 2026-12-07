"""The ``publish`` command: preview a staged run's publication group, and swap it with ``--apply``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, EXIT_VALIDATION, AuthorizationError, PlanError, UsageError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.context import ExecutionContext
    from bricksmith.publish.hold import HoldRecord, Notice
    from bricksmith.publish.plan import PublishPlan, PublishRecord
    from bricksmith.publish.swap import Publisher
    from bricksmith.quality.publication_gate import GateReport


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


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_hold(path: str) -> HoldRecord | None:
    from bricksmith.publish.hold import HoldRecord  # noqa: PLC0415 - keeps parser construction light

    target = Path(path)
    if not target.is_file():
        return None
    try:
        return HoldRecord.from_json(target.read_text(encoding="utf-8"))
    except (ValueError, KeyError, TypeError) as error:
        msg = f"{path} is not a hold record: {error}"
        raise PlanError(msg) from None


def _require_hold(path: str | None) -> HoldRecord:
    if not path:
        msg = "--hold FILE is required"
        raise UsageError(msg)
    record = _read_hold(path)
    if record is None:
        msg = f"no hold record at {path}"
        raise PlanError(msg)
    return record


def _write_hold(path: str, record: HoldRecord) -> None:
    Path(path).write_text(record.to_json(), encoding="utf-8")


def _tell(args: argparse.Namespace, notice: Notice) -> None:
    from bricksmith.publish.hold import FileNotifier  # noqa: PLC0415

    if args.notify:
        FileNotifier(args.notify).send(notice)


def _load_gate(path: str) -> GateReport:
    from bricksmith.quality.publication_gate import GateReport  # noqa: PLC0415 - loaded only when a gate is used

    return GateReport.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _matches(record: HoldRecord, plan: PublishPlan, report: GateReport) -> bool:
    from bricksmith.publish.hold import check_matches  # noqa: PLC0415

    try:
        check_matches(record, plan, report)
    except PlanError:
        return False
    return True


def _gate_stop(args: argparse.Namespace, plan: PublishPlan, report: GateReport) -> tuple[int | None, HoldRecord | None]:
    """Judge the group against the gate: ``(exit code, None)`` when it stops, ``(None, released hold)`` to go on."""
    from bricksmith.publish.hold import HELD, RELEASED, evaluate_hold, notice_for  # noqa: PLC0415

    record = evaluate_hold(plan, report, at=_now())
    if record is None:
        return None, None
    existing = _read_hold(args.hold)
    if existing is not None and _matches(existing, plan, report):
        if existing.state == RELEASED:
            return None, existing
        if existing.state != HELD:
            msg = f"the group is {existing.state}; it cannot be published from this hold"
            raise AuthorizationError(msg)
        record = existing
        note = "still held: release it with a named person and a reason, or discard it"
    elif args.apply:
        _write_hold(args.hold, record)
        _tell(args, notice_for(record, args.hold))
        note = ""
    else:
        note = "preview: would hold this group; nothing is written without --apply"
    text = notice_for(record, args.hold).text + (f"\n{note}" if note else "")
    emit(args, {**record.to_dict(), "applied": args.apply}, text)
    return EXIT_VALIDATION, None


def _plan(args: argparse.Namespace) -> PublishPlan:
    from bricksmith.publish.plan import build_publish_plan, load_groups  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.report import RunReport  # noqa: PLC0415
    from bricksmith.runner.service import check_staging_rule, read_plan  # noqa: PLC0415

    if not args.plan:
        msg = "--plan FILE is required"
        raise UsageError(msg)
    if args.gate_report and not args.hold:
        msg = "--hold FILE is required with --gate-report"
        raise UsageError(msg)
    staged = read_plan(args.plan)
    check_staging_rule(staged, args.project)
    report = RunReport.from_json(Path(args.report).read_text(encoding="utf-8")) if args.report else None
    return build_publish_plan(staged, report=report, group=args.group, groups=load_groups(args.project))


def _publish(args: argparse.Namespace) -> int:
    from bricksmith.protection import require_origin  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.publish.plan import PUBLISHED  # noqa: PLC0415
    from bricksmith.publish.swap import publish  # noqa: PLC0415

    plan = _plan(args)
    released = None
    if args.gate_report:
        gate = _load_gate(args.gate_report)
        code, released = _gate_stop(args, plan, gate)
        if code is not None:
            return code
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
    if record.outcome != PUBLISHED:
        return EXIT_RUN_FAILED
    if released is not None:
        _finish_hold(args, released)
    return EXIT_OK


def _finish_hold(args: argparse.Namespace, released: HoldRecord) -> None:
    from bricksmith.publish.hold import mark_published, notice_for  # noqa: PLC0415

    published = mark_published(released)
    _write_hold(args.hold, published)
    _tell(args, notice_for(published, args.hold))


def _release(args: argparse.Namespace) -> int:
    from bricksmith.publish.hold import notice_for, release  # noqa: PLC0415

    record = release(_require_hold(args.hold), by=args.by, reason=args.reason, at=_now())
    _write_hold(args.hold, record)
    notice = notice_for(record, args.hold)
    _tell(args, notice)
    emit(
        args,
        record.to_dict(),
        notice.text + "\npublish it with: bricksmith publish --plan … --gate-report … --hold … --apply",
    )
    return EXIT_OK


def _discard(args: argparse.Namespace) -> int:
    from bricksmith.protection import require_origin  # noqa: PLC0415
    from bricksmith.publish.hold import discard, notice_for  # noqa: PLC0415

    record = _require_hold(args.hold)
    updated = discard(record, by=args.by, reason=args.reason, at=_now())
    consumed = {d.consumed for d in record.destinations}
    clash = sorted(d.staging for d in record.destinations if d.staging in consumed)
    if clash:
        msg = f"the hold record names a consumed table as staging: {', '.join(clash)}; nothing is dropped"
        raise PlanError(msg)
    context = context_from_args(args)
    backend = publisher_factory(context)
    staging = [d.staging for d in record.destinations]
    if not args.apply:
        lines = [f"discard group {record.group}  (preview, nothing changes without --apply)"]
        lines += [f"drop  {name}  ({'exists' if backend.exists(name) else 'absent'})" for name in staging]
        emit(args, {"applied": False, "drop": staging, "group": record.group}, "\n".join(lines))
        return EXIT_OK
    require_origin(args.project, context, "write")
    for name in staging:
        backend.drop(name)
    _write_hold(args.hold, updated)
    notice = notice_for(updated, args.hold)
    _tell(args, notice)
    emit(
        args,
        {**updated.to_dict(), "applied": True, "dropped": staging},
        notice.text + f"\ndropped {len(staging)} staging tables",
    )
    return EXIT_OK


def _add_decision(
    actions: argparse._SubParsersAction[argparse.ArgumentParser], name: str, help_text: str
) -> argparse.ArgumentParser:
    action = actions.add_parser(name, help=help_text, parents=[global_parent()])
    action.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    action.add_argument("--hold", required=True, help="the hold record file written when the gate held the group")
    action.add_argument("--by", required=True, help="the name of the person deciding (recorded, not authenticated)")
    action.add_argument("--reason", required=True, help="why")
    action.add_argument("--notify", help="append the notice to this file as a JSON line")
    return action


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``publish``."""
    command = subparsers.add_parser(
        "publish",
        help="publish a staged run's tables to their consumed names together or not at all (preview without --apply)",
        parents=[global_parent()],
    )
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--plan", help="the staged plan the run applied (run plan --stage --out)")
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
    command.add_argument(
        "--gate-report", help="the publication gate's report (quality gate --report-out); a held group does not publish"
    )
    command.add_argument("--hold", help="the hold record file: written when the gate holds the group, read on release")
    command.add_argument("--notify", help="append each notice (held, released, published) to this file as a JSON line")
    command.add_argument("--apply", action="store_true", help="swap the tables; without it only print the preview")
    command.set_defaults(handler=_publish)
    actions = command.add_subparsers(dest="publish_action")
    _add_decision(
        actions, "release", "release a held group to a named person's account; publishing is the next command"
    )
    drop = _add_decision(
        actions, "discard", "discard a held group and drop its staging tables (preview without --apply)"
    )
    drop.add_argument("--apply", action="store_true", help="drop the staging tables; without it only list them")
    actions.choices["release"].set_defaults(handler=_release)
    drop.set_defaults(handler=_discard)
