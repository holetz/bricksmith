"""The ``bundle`` command group: offline ``resources``/``validate``, reviewed ``plan``/``apply``, Genie checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.dab import budget, deploy, guard
from bricksmith.dab.genie_preflight import adoptions, ambiguities
from bricksmith.dab.paths import identity_notes
from bricksmith.dab.plan import ON_DESTROY_CHOICES, check_destroy, check_fresh, parse_plan
from bricksmith.dab.plan import render as render_plan
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ConfigError, UsageError, ValidationError
from bricksmith.monitor.cli import from_tables_options
from bricksmith.protection import protected_target, require_origin

#: How far back ``genie-propose --from-tables`` reads the messages and feedback of the thumbs-down backlog.
BACKLOG_DAYS = 180

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.build import Assembly
    from bricksmith.dab.genie_preflight import Inventory
    from bricksmith.dab.genie_quality import GenieQualityPort
    from bricksmith.dab.model import GenieSpaceResource, JobResource, ResourceSet
    from bricksmith.dab.plan import BundlePlan
    from bricksmith.dab.spec import UnitSpec
    from bricksmith.monitor.genie_cost import GenieBudget
    from bricksmith.tasks.project import TargetNames


def _check_unit(project: Path | str, unit: str | None) -> tuple[UnitSpec, ...]:
    """Return the declared units; ``--unit`` must name one of them, and needs units to be declared."""
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps parser construction light

    units = load_settings(project).units
    if unit is not None and unit not in {u.name for u in units}:
        names = ", ".join(u.name for u in units)
        msg = f"unknown deployment unit {unit!r} (units: {names})" if units else "this project declares no units"
        raise UsageError(msg)
    return units


def _assemble(args: argparse.Namespace) -> Assembly:
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    _check_unit(args.project, args.unit)
    return build_resources(args.project, target=args.target, unit=args.unit)


def _owners(assembly: Assembly, payload: dict[str, object]) -> None:
    """Add the unit and the owner map to a payload when the project declares units."""
    if assembly.owners or assembly.unit:
        payload["unit"] = assembly.unit or None
        payload["owners"] = {address: owner.to_dict() for address, owner in assembly.owners.items()}


def _job_lines(job: JobResource) -> list[str]:
    head = f"job {job.key} ({job.name})"
    if job.schedule:
        head += f"  schedule={job.schedule.cron} {job.schedule.timezone}{' paused' if job.schedule.paused else ''}"
    if job.trigger:
        head += f"  trigger={job.trigger.condition}:{','.join(job.trigger.tables)}"
    lines = [head]
    for task in job.tasks:
        needs = ", ".join(f"{d.key}{':' + d.outcome if d.outcome else ''}" for d in task.depends_on) or "-"
        lines.append(f"  {task.kind:10} {task.key}  <- {needs}")
    return lines


def render(resources: ResourceSet) -> str:
    """Return the human-readable plan of a resource set."""
    lines = [f"target: {resources.target or '(all)'}", f"fingerprint: {resources.fingerprint}"]
    lines += [f"catalog {c.key} = {c.name}  {'managed' if c.managed else 'referenced'}" for c in resources.catalogs]
    lines += [
        f"schema {s.key} = {s.catalog}.{s.name}  {'managed' if s.managed else 'referenced'}" for s in resources.schemas
    ]
    lines += [
        f"volume {v.key} = {v.catalog}.{v.schema}.{v.name}  {'managed' if v.managed else 'referenced'}"
        for v in resources.volumes
    ]
    lines += [f"genie_space {g.key} = {g.title!r}  warehouse={g.warehouse_id}" for g in resources.genie_spaces]
    for job in resources.jobs:
        lines += _job_lines(job)
    lines += [f"preserved {entry}  (hand-written; untouched)" for entry in resources.preserved]
    return "\n".join(lines)


def _resources(args: argparse.Namespace) -> int:
    assembly = _assemble(args)
    payload = assembly.resources.to_dict()
    payload["diagnostics"] = [item.to_dict() for item in assembly.diagnostics]
    _owners(assembly, payload)
    head = f"unit: {assembly.unit}\n" if assembly.unit else ""
    text = head + render(assembly.resources) + "".join(f"\n{item.text()}" for item in assembly.diagnostics)
    emit(args, payload, text)
    return EXIT_OK if assembly.ok else EXIT_VALIDATION


def _units(args: argparse.Namespace) -> int:
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415

    units = _check_unit(args.project, None)
    if not units:
        payload: dict[str, object] = {"diagnostics": [], "ok": True, "units": []}
        emit(args, payload, "no deployment units declared: the project is one bundle")
        return EXIT_OK
    assembly = build_resources(args.project, target=args.target)
    pinned = load_settings(args.project).artifact
    listed: list[dict[str, object]] = []
    lines: list[str] = []
    for unit in units:
        owned = [(address, owner.reason) for address, owner in assembly.owners.items() if owner.unit == unit.name]
        after = list(assembly.unit_after.get(unit.name, ()))
        artifact = pinned.reference(unit.version) if pinned and unit.version else ""
        listed.append(
            {
                "after": after,
                "artifact": artifact,
                "name": unit.name,
                "owns": [{"address": a, "reason": r} for a, r in owned],
                "root": unit.root,
                "version": unit.version,
            }
        )
        head = f"unit {unit.name}  root={unit.root}" + (f"  after={','.join(after)}" if after else "")
        head += f"  version={unit.version}" if unit.version else ""
        lines += [head, *(f"  {a}  ({r})" for a, r in owned)]
    lines += [
        f"contract {c.kind}: jobs.{c.consumer} ({c.unit}) -> jobs.{c.producer} ({c.producer_unit})"
        for c in assembly.contracts
    ]
    if assembly.unit_order:
        lines.append(f"deploy order: {', '.join(assembly.unit_order)}")
    lines += [item.text() for item in assembly.diagnostics]
    payload = {
        "contracts": [c.to_dict() for c in assembly.contracts],
        "diagnostics": [i.to_dict() for i in assembly.diagnostics],
        "ok": assembly.ok,
        "order": list(assembly.unit_order),
        "units": listed,
    }
    emit(args, payload, "\n".join(lines))
    return EXIT_OK if assembly.ok else EXIT_VALIDATION


def _validate(args: argparse.Namespace) -> int:
    assembly = _assemble(args)
    resources = assembly.resources
    counts = {
        "catalogs": len(resources.catalogs),
        "errors": len(assembly.errors),
        "genie_spaces": len(resources.genie_spaces),
        "jobs": len(resources.jobs),
        "schemas": len(resources.schemas),
        "volumes": len(resources.volumes),
    }
    payload: dict[str, object] = {"counts": counts, "diagnostics": [i.to_dict() for i in assembly.diagnostics]}
    payload["ok"] = assembly.ok
    _owners(assembly, payload)
    summary = ", ".join(f"{value} {key}" for key, value in counts.items())
    emit(args, payload, "\n".join([*(item.text() for item in assembly.diagnostics), summary]))
    return EXIT_OK if assembly.ok else EXIT_VALIDATION


def _bundle_root(project: Path, unit: str | None) -> Path:
    """Return where the Databricks CLI runs: the project, or the declared root of ``unit``."""
    if unit is None:
        return project
    return project / next(spec.root for spec in _check_unit(project, unit) if spec.name == unit)


def _check_foreign(plan: BundlePlan, project: Path, target: str | None, unit: str) -> None:
    """Fail when the unit's plan lists a resource another unit owns."""
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    owners = build_resources(project, target=target).owners
    foreign = sorted(
        f"{change.key} (unit {owner.unit})"
        for change in plan.changes
        if (owner := owners.get(change.key.removeprefix("resources."))) is not None and owner.unit != unit
    )
    if foreign:
        msg = f"the plan of unit {unit} lists resources other units own: {', '.join(foreign)}"
        raise ValidationError(msg)


def _loader_env(
    project: Path, context: ExecutionContext, target: str | None, unit: str | None, keep: tuple[str, ...] = ()
) -> dict[str, str]:
    """Resolve, by name, the jobs of other units that ``unit`` starts; return the loader's environment.

    ``keep`` lists the addresses a unit migration unbinds from ``unit``: the loader still declares them.
    """
    from bricksmith.dab.adapter import JOB_IDS_ENV, UNIT_KEEP_ENV  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.migrate import PROJECT_UNIT  # noqa: PLC0415 - keeps parser construction light

    if unit == PROJECT_UNIT:
        return {UNIT_KEEP_ENV: json.dumps(list(keep))} if keep else {}
    if unit is None:
        return {}
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    assembly = build_resources(project, target=target, unit=unit, keep=keep)
    wanted = {
        name: owner.unit if (owner := assembly.owners.get(f"jobs.{key}")) else "(no owner)"
        for key, name in assembly.started.items()
    }
    ids = deploy.resolve_jobs(wanted, context)
    env = {JOB_IDS_ENV: json.dumps(ids, sort_keys=True)} if ids else {}
    if keep:
        env[UNIT_KEEP_ENV] = json.dumps(list(keep))
    return env


def _budget_warnings(
    project: Path, context: ExecutionContext, target: str | None, unit: str | None
) -> tuple[list[str], list[dict[str, str]]]:
    """Check the declared budget policies against the workspace; a denied run-as identity raises."""
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps parser construction light

    if not any(job.budget_policy for job in load_settings(project).jobs):
        return [], []
    jobs = build_resources(project, target=target, unit=unit).resources.jobs
    checks = budget.check_jobs(jobs, budget.connect(context))
    return budget.enforce(checks), [check.to_dict() for check in checks]


def _plan(args: argparse.Namespace) -> int:
    context = context_from_args(args)
    project = Path(args.project).resolve()
    target = args.target or context.bundle_target
    units = _check_unit(project, args.unit)
    if units and args.unit is None:
        names = ", ".join(u.name for u in units)
        msg = f"this project declares deployment units ({names}); plan one with --unit"
        raise UsageError(msg)
    loader = _loader_env(project, context, target, args.unit)
    document = deploy.fetch_plan(_bundle_root(project, args.unit), context, target, loader)
    plan = parse_plan(document)
    if args.unit is not None:
        _check_foreign(plan, project, target, args.unit)
    warning = check_destroy(plan, args.on_destroy)
    budget_warnings, budget_checks = _budget_warnings(project, context, target, args.unit)
    if args.save:
        declared = protected_target(project, context)
        revision = guard.head_revision(project) if declared else None
        deploy.save_plan(
            Path(args.save),
            document,
            project=project,
            target=target,
            profile=context.profile,
            revision=revision,
            unit=args.unit,
        )
    payload = plan.to_dict()
    payload["saved"] = args.save
    payload["unit"] = args.unit
    payload["warning"] = warning
    payload["budget_policies"] = budget_checks
    identity = identity_notes(plan)
    payload.update(identity.payload())
    notes = [*identity.lines(), *([warning] if warning else []), *budget_warnings]
    emit(args, payload, "\n".join([render_plan(plan), *notes]))
    return EXIT_OK


def _guard_deploy(
    project: Path, context: ExecutionContext, *, plan_revision: str | None, check_plan: bool = True
) -> tuple[TargetNames, str] | None:
    """Run the deploy guard when the context's target is protected; return what the marker needs afterwards."""
    declared = protected_target(project, context)
    if declared is None:
        return None
    head = guard.check_deploy(project, context, declared, plan_revision=plan_revision, check_plan=check_plan)
    return declared, head


def _check_job_compute(project: Path, context: ExecutionContext, target: str | None, unit: str | None) -> None:
    """Refuse a deploy whose jobs run on compute the target's policy does not allow (read only with a policy)."""
    from bricksmith.compute_policy import check_computes, has_policy, job_compute  # noqa: PLC0415 - keeps parser light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    if not has_policy(project, context):
        return
    assembly = build_resources(project, target=target, unit=unit)
    if not assembly.ok:
        msg = "the bundle has errors, so its compute cannot be checked against the target's compute policy"
        raise ValidationError(msg)
    jobs = assembly.resources.jobs
    check_computes(project, context, [job_compute(job.cluster.key if job.cluster else None) for job in jobs])


def _record_deploy(project: Path, context: ExecutionContext, guarded: tuple[TargetNames, str] | None) -> None:
    if guarded is not None:
        guard.write_marker(project, context, *guarded)


def _gate_genie(  # noqa: PLR0913 - one gate over the guarded deploy, its plan and the payload it fills
    project: Path,
    context: ExecutionContext,
    guarded: tuple[TargetNames, str] | None,
    plan: BundlePlan,
    payload: dict[str, object],
    *,
    target: str | None,
    unit: str | None,
) -> Callable[[], None]:
    """Refuse a protected deploy whose Genie changes lack a passing rehearsal; return what records them afterwards."""
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps parser construction light

    if guarded is None or not load_settings(project).genie_spaces:
        return lambda: None
    from datetime import UTC, datetime  # noqa: PLC0415 - only a guarded Genie deploy needs the clock

    from bricksmith.dab import genie_promotion as promotion  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    declared, head = guarded
    assembly = build_resources(project, target=target, unit=unit)
    if not assembly.ok:
        msg = "the bundle has errors, so its Genie agents cannot be checked against the promotion gate"
        raise ValidationError(msg)
    spaces = assembly.resources.genie_spaces
    ledger = promotion.read_ledger(project, context, declared)
    results = promotion.check_gate(project, spaces, ledger, revision=head, declared=declared)
    payload["genie_gate"] = [result.to_dict() for result in results]
    promotion.enforce(declared, results, promotion.recreations(plan, declared.genie_recreate))
    entries = promotion.deployed_entries(spaces, results, head, datetime.now(UTC))
    if not entries:
        return lambda: None
    return lambda: promotion.write_ledger(project, context, declared, ledger.record(entries))


def _apply(args: argparse.Namespace) -> int:
    saved = deploy.load_plan(Path(args.plan))
    context = context_from_args(args)
    target = args.target or context.bundle_target
    if (context.profile, target) != (saved.profile, saved.target):
        msg = (
            f"the plan was saved for profile {saved.profile!r} and target {saved.target!r}, "
            f"not {context.profile!r} and {target!r}; plan again for this scope"
        )
        raise ValidationError(msg)
    project = Path(args.project or saved.project).resolve()
    bundle_root = _bundle_root(project, saved.unit)
    reviewed = parse_plan(saved.document)
    loader = _loader_env(project, context, target, saved.unit)
    check_fresh(reviewed, parse_plan(deploy.fetch_plan(bundle_root, context, target, loader)))
    if reviewed.destructive and not args.allow_destroy:
        names = ", ".join(f"{c.key} ({c.action})" for c in reviewed.destructive)
        msg = f"the saved plan deletes or recreates {names}; pass --allow-destroy together with --apply to deploy it"
        raise ValidationError(msg)
    payload = reviewed.to_dict()
    payload["applied"] = bool(args.apply)
    payload["unit"] = saved.unit
    if not args.apply:
        note = "preview: remote state unchanged since the plan was saved; nothing deployed (pass --apply)"
        text = f"{render_plan(reviewed)}\n{note}"
        emit(args, payload, text)
        return EXIT_OK
    require_origin(project, context, "deploy")
    _check_job_compute(project, context, target, saved.unit)
    guarded = _guard_deploy(project, context, plan_revision=saved.revision)
    record_genie = _gate_genie(project, context, guarded, reviewed, payload, target=target, unit=saved.unit)
    deploy.deploy_plan(
        saved.document, bundle_root, context, target, auto_approve=bool(reviewed.destructive), extra_env=loader
    )
    _record_deploy(project, context, guarded)
    record_genie()
    emit(args, payload, f"{render_plan(reviewed)}\napplied the saved plan")
    return EXIT_OK


def _status(args: argparse.Namespace) -> int:
    from bricksmith.tasks.project import TargetNames, load_project  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    target = args.target or context.bundle_target
    if not target:
        msg = "select a target with --target or BRICKSMITH_TARGET"
        raise UsageError(msg)
    declared = load_project(project).targets.get(target) or TargetNames(name=target)
    marker = guard.read_marker(project, context, declared)
    payload: dict[str, object] = {"marker": marker.to_dict() if marker else None, "target": target}
    if marker is None:
        emit(args, payload, f"target {target}: no deploy recorded")
        return EXIT_OK
    text = f"target {target}: revision {marker.revision} (branch {marker.branch or '-'}, deployed {marker.deployed_at})"
    emit(args, payload, text)
    return EXIT_OK


def _plan_blocker(  # noqa: PLR0913 - one blocker over the plan, the inventory and the output it fills
    plan: BundlePlan,
    found: Inventory | None,
    spaces: Sequence[GenieSpaceResource],
    *,
    allow_destroy: bool,
    payload: dict[str, object],
    notes: list[str],
) -> str:
    """Return why the plan cannot be applied (a duplicate of a deployed space, a destroy), or an empty string."""
    if found is not None:
        created = [change.key.rsplit(".", 1)[-1] for change in plan.changes if change.action == "create"]
        duplicates = adoptions(created, found, spaces)
        payload["adoptions"] = [item.to_dict() for item in duplicates]
        clashes = ambiguities(created, found, spaces)
        payload["ambiguities"] = [item.to_dict() for item in clashes]
        notes.extend(item.text() for item in (*duplicates, *clashes))
        if clashes:
            return "blocked: several deployed spaces share a declared title; keep one and adopt it, never add another"
        if duplicates:
            return "blocked: adopt the existing spaces above instead of creating duplicates"
    if plan.destructive and not allow_destroy:
        names = ", ".join(f"{c.key} ({c.action})" for c in plan.destructive)
        return f"blocked: the plan deletes or recreates {names}; pass --allow-destroy"
    return ""


def _genie_preflight(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_preflight as preflight  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    target = args.target or context.bundle_target
    assembly = build_resources(project, target=target)
    payload: dict[str, object] = {"applied": False, "created_folders": [], "plan": None, "spaces": []}
    payload["diagnostics"] = [item.to_dict() for item in assembly.diagnostics]
    if not assembly.ok:
        emit(args, payload, "\n".join(item.text() for item in assembly.diagnostics))
        return EXIT_VALIDATION
    spaces = assembly.resources.genie_spaces
    if not spaces:
        emit(args, payload, "no genie spaces are declared for this target; nothing to check")
        return EXIT_OK
    workspace = preflight.connect(context)
    checks = preflight.check_spaces(spaces, workspace)
    notes: list[str] = []
    found = None
    if args.inventory:
        found = preflight.inventory(spaces, workspace.spaces())
        payload["inventory"] = found.to_dict()
        notes.append(found.text())

    def finish(code: int, last: str) -> int:
        payload["spaces"] = [check.to_dict() for check in checks]
        emit(args, payload, "\n".join([*(check.text() for check in checks), *notes, last]))
        return code

    if any(check.blocked for check in checks):
        return finish(EXIT_VALIDATION, "blocked: create the missing tables and functions, then run again")
    document = deploy.fetch_plan(project, context, target)
    plan = parse_plan(document)
    payload["plan"] = plan.to_dict()
    notes.append(render_plan(plan))
    blocker = _plan_blocker(plan, found, spaces, allow_destroy=args.allow_destroy, payload=payload, notes=notes)
    if blocker:
        return finish(EXIT_VALIDATION, blocker)
    if not args.apply:
        return finish(EXIT_OK, "preview: nothing created or deployed (pass --apply)")
    require_origin(project, context, "deploy")
    _check_job_compute(project, context, target, None)
    guarded = _guard_deploy(project, context, plan_revision=None, check_plan=False)
    record_genie = _gate_genie(project, context, guarded, plan, payload, target=target, unit=None)
    checks, created = preflight.create_folders(checks, workspace)
    deploy.deploy_plan(document, project, context, target, auto_approve=bool(plan.destructive))
    _record_deploy(project, context, guarded)
    record_genie()
    payload["created_folders"] = created
    payload["applied"] = True
    return finish(EXIT_OK, "applied: deployed the plan above")


def _genie_grants(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_grants  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    assembly = build_resources(project, target=args.target or context.bundle_target)
    payload: dict[str, object] = {"spaces": []}
    payload["diagnostics"] = [item.to_dict() for item in assembly.diagnostics]
    if not assembly.ok:
        emit(args, payload, "\n".join(item.text() for item in assembly.diagnostics))
        return EXIT_VALIDATION
    spaces = assembly.resources.genie_spaces
    if not spaces:
        emit(args, payload, "no genie spaces are declared for this target; nothing to check")
        return EXIT_OK
    checks = genie_grants.check_grants(spaces, genie_grants.connect(context))
    payload["spaces"] = [check.to_dict() for check in checks]
    missing = sum(len(check.findings) for check in checks)
    last = f"missing grants: {missing}; nothing was granted" if missing else "ok: every consumer holds the grants"
    emit(args, payload, "\n".join([*(check.text() for check in checks), last]))
    return EXIT_VALIDATION if missing else EXIT_OK


def _genie_warehouses(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_warehouses  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    payload: dict[str, object] = {"warehouses": []}
    declared = load_settings(project).genie_warehouses
    if declared is None:
        emit(args, payload, "no [bundle.genie_warehouses] is declared; nothing to check")
        return EXIT_OK
    assembly = build_resources(project, target=args.target or context.bundle_target)
    payload["diagnostics"] = [item.to_dict() for item in assembly.diagnostics]
    if not assembly.ok:
        emit(args, payload, "\n".join(item.text() for item in assembly.diagnostics))
        return EXIT_VALIDATION
    spaces = assembly.resources.genie_spaces
    if not spaces:
        emit(args, payload, "no genie spaces are declared for this target; nothing to check")
        return EXIT_OK
    checks = genie_warehouses.check_warehouses(spaces, declared, genie_warehouses.connect(context))
    payload["warehouses"] = [check.to_dict() for check in checks]
    failed = sum(1 for check in checks if check.status is genie_warehouses.Status.FAILED)
    unknown = sum(1 for check in checks if check.status is genie_warehouses.Status.UNKNOWN)
    last = f"failed: {failed}, unconfirmed: {unknown}; nothing was changed"
    emit(args, payload, "\n".join([*(check.text() for check in checks), last]))
    return EXIT_VALIDATION if failed else EXIT_OK


def _genie_check(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_check as check  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415
    from bricksmith.dab.genie import load_specs  # noqa: PLC0415
    from bricksmith.dab.jobs import Findings  # noqa: PLC0415
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415

    if bool(args.explain) != bool(args.warehouse_id):
        msg = "--explain and --warehouse-id go together: EXPLAIN runs on the warehouse named"
        raise UsageError(msg)
    columns = check.read_columns(Path(args.columns)) if args.columns else None
    context = context_from_args(args) if args.explain else None
    if context is not None and not context.profile:
        msg = "--explain needs an explicit --profile; the DEFAULT profile is never used"
        raise UsageError(msg)
    project = Path(args.project).resolve()
    target = args.target or (context.bundle_target if context else None)
    assembly = build_resources(project, target=target)
    rendered = {space.key: json.loads(space.serialized_space) for space in assembly.resources.genie_spaces}
    declared = [
        spec
        for spec in load_specs(project, load_settings(project).genie_spaces, Findings())  # load errors: in diagnostics
        if target is None or not spec.targets or target in spec.targets
    ]
    explainer = check.connect(context, args.warehouse_id) if context is not None and rendered else None
    lines = [item.text() for item in assembly.diagnostics]
    spaces: list[dict[str, object]] = []
    errors = explained = 0
    for spec in declared:
        findings = Findings()
        check.lint_benchmarks(spec, findings)
        body = rendered.get(spec.key)
        if body is not None:
            check.check_sql(spec.key, body, findings, columns)
            if explainer is not None:
                explained += check.explain_sql(spec.key, body, explainer, findings)
        errors += sum(item.severity == "error" for item in findings.items)
        spaces.append({"key": spec.key, "findings": [item.to_dict() for item in findings.items]})
        lines += [item.text() for item in findings.items] or [f"{spec.key}: ok"]
    ok = assembly.ok and not errors
    payload: dict[str, object] = {"diagnostics": [item.to_dict() for item in assembly.diagnostics]}
    payload.update(explained=explained, ok=ok, spaces=spaces)
    if not declared:
        lines.append("no genie spaces are declared for this target; nothing to check")
    elif ok:
        lines.append(
            "ok: the SQL and benchmarks pass" + (" (warnings above)" if any(s["findings"] for s in spaces) else "")
        )
    else:
        lines.append(f"blocked: {errors + len(assembly.errors)} error(s); nothing was deployed")
    emit(args, payload, "\n".join(lines))
    return EXIT_OK if ok else EXIT_VALIDATION


def _revision(project: Path, given: str | None) -> str:
    """Return ``given``, else the project's git head, else empty (a project outside a checkout has none)."""
    if given:
        return given
    try:
        return guard.head_revision(project)
    except ConfigError:
        return ""


def _adopt(args: argparse.Namespace) -> int:
    from bricksmith.dab import adopt, genie_preflight  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    target = args.target or context.bundle_target
    _check_unit(project, args.unit)
    assembly = _assemble_for(args, project, target)
    payload: dict[str, object] = {"applied": False, "bound": {}, "matches": [], "unit": args.unit}
    payload["diagnostics"] = [item.to_dict() for item in assembly.diagnostics]
    if not assembly.ok:
        emit(args, payload, "\n".join(item.text() for item in assembly.diagnostics))
        return EXIT_VALIDATION
    spaces = assembly.resources.genie_spaces
    if not spaces:
        emit(args, payload, "no genie spaces to adopt")
        return EXIT_OK
    matches = adopt.match(spaces, load_settings(project).adopt, genie_preflight.connect(context).spaces())
    payload["matches"] = [item.to_dict() for item in matches]
    lines = [item.text() for item in matches]
    if any(item.how == adopt.AMBIGUOUS for item in matches):
        lines.append("blocked: declare the id to bind in [adopt], or give the space a unique title")
        emit(args, payload, "\n".join(lines))
        return EXIT_VALIDATION
    if not args.apply:
        lines.append("preview: nothing bound (pass --apply)")
        emit(args, payload, "\n".join(lines))
        return EXIT_OK
    require_origin(project, context, "deploy")
    outcomes = adopt.bind(matches, _bundle_root(project, args.unit), context, target)
    payload.update(applied=True, bound=outcomes)
    lines.extend(f"{address}: {outcome}" for address, outcome in outcomes.items())
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if any(o != "bound" for o in outcomes.values()) else EXIT_OK


def _migrate(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_preflight, migrate  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    target = args.target or context.bundle_target
    before = None if args.from_project else migrate.read_before(Path(args.from_file))
    units = _check_unit(project, None)
    if not units:
        msg = "the working tree declares no deployment units: there is no unit to move resources into"
        raise ConfigError(msg)
    assembly = build_resources(project, target=target)
    if before is None:
        before = migrate.project_before(assembly)
    payload: dict[str, object] = {"applied": False, "diagnostics": [i.to_dict() for i in assembly.diagnostics]}
    if not assembly.ok:
        emit(args, payload, "\n".join(item.text() for item in assembly.diagnostics))
        return EXIT_VALIDATION
    adopted = load_settings(project).adopt
    migration = migrate.plan(before, assembly, units, adopted)
    payload.update(migration.to_dict(), outcomes=[])
    lines = [migration.text()]
    if migration.recreations:
        lines.append("blocked: these moves would be recreated, not moved; nothing was unbound (see recreated above)")
        emit(args, payload, "\n".join(lines))
        return EXIT_VALIDATION
    if not args.apply:
        lines.append("preview: nothing unbound or bound (pass --apply)")
        emit(args, payload, "\n".join(lines))
        return EXIT_OK
    require_origin(project, context, "deploy")
    ids = migrate.resolve(
        migration,
        assembly,
        adopted,
        job_ids=lambda wanted: deploy.resolve_jobs(wanted, context),
        remote=lambda: genie_preflight.connect(context).spaces(),
    )
    outcomes = migrate.execute(
        migration,
        project,
        ids,
        context,
        target,
        environment=lambda unit, keep: _loader_env(project, context, target, unit, keep),
    )
    payload.update(applied=True, outcomes=[{**step.to_dict(), "outcome": outcome} for step, outcome in outcomes])
    lines += [f"{step.action} {step.address}: {outcome}" for step, outcome in outcomes]
    failed = any(outcome not in {"unbound", "bound"} for _, outcome in outcomes)
    if failed:
        lines.append("stopped: rerun `bundle units migrate --apply`, or bind what is left by hand (`bundle adopt`)")
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if failed else EXIT_OK


def _assemble_for(args: argparse.Namespace, project: Path, target: str | None) -> Assembly:
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light

    return build_resources(project, target=target, unit=args.unit)


def _genie_test(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_quality as quality  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.genie import benchmark_keys  # noqa: PLC0415 - keeps parser construction light

    project = Path(args.project).resolve()
    spec = quality.load_space(project, args.space)
    if not spec.sample_questions and not args.benchmark:
        msg = f"space {spec.key!r} declares no sample questions; add some or pass --benchmark"
        raise UsageError(msg)
    context = context_from_args(args)
    port = quality.connect(context)
    space_id = quality.resolve_space(port, spec, args.space_id)
    questions = [item if isinstance(item, str) else item.question for item in spec.sample_questions]
    report = quality.Report(spec.key, space_id, samples=quality.check_samples(port, space_id, questions))
    if args.benchmark:
        history = Path(args.history) if args.history else project / ".bricksmith" / "genie" / spec.key
        report.benchmark = quality.run_benchmark(
            port, (spec.key, space_id), history, timeout=args.timeout, keys=benchmark_keys(spec),
            revision=_revision(project, args.revision), target=args.target or context.bundle_target or "",
        )  # fmt: skip
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def _genie_rehearse(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_quality as quality  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab import genie_rehearsal as rehearsal  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.genie import benchmark_id_keys, benchmark_keys  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    target = args.target or context.bundle_target
    assembly = build_resources(project, target=target)
    if not assembly.ok:
        emit(
            args,
            {"diagnostics": [item.to_dict() for item in assembly.diagnostics]},
            "\n".join(item.text() for item in assembly.diagnostics),
        )
        return EXIT_VALIDATION
    resource = next((item for item in assembly.resources.genie_spaces if item.key == args.space), None)
    if resource is None:
        known = ", ".join(item.key for item in assembly.resources.genie_spaces) or "none"
        msg = f"no declared Genie space has key {args.space!r} for this target (declared: {known})"
        raise UsageError(msg)
    warehouse = args.warehouse_id or resource.warehouse_id
    if "${" in warehouse:
        msg = (
            f"space {resource.key!r} uses the bundle variable {warehouse}; pass --warehouse-id for the rehearsal space"
        )
        raise UsageError(msg)
    label = args.label or target or "local"
    title = rehearsal.rehearsal_title(resource.title, label)
    declared = quality.load_space(project, resource.key)
    keys = benchmark_keys(declared)
    if not args.apply:
        payload = {"applied": False, "benchmarks": sorted(keys.values()), "space": resource.key, "title": title}
        text = f"preview: would create or adopt {title!r} and compare it with {resource.title!r}; nothing was called"
        emit(args, payload, text)
        return EXIT_OK
    port = rehearsal.connect(context)
    plan = rehearsal.plan_rehearsal(resource, label, [(item.id, item.title) for item in port.spaces()])
    history = Path(args.history) if args.history else project / ".bricksmith" / "genie" / resource.key / "rehearsal"
    report = rehearsal.rehearse(
        port, resource, plan, history, warehouse_id=warehouse, keys=keys, id_keys=benchmark_id_keys(declared),
        keep=args.keep, timeout=args.timeout, revision=_revision(project, args.revision), target=target or "",
    )  # fmt: skip
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def _rollback_space_id(port: GenieQualityPort, title: str, given: str | None) -> str:
    """Return ``given``, else the id of the one deployed space titled ``title``."""
    if given:
        return given
    found = [item.id for item in port.spaces() if item.title == title]
    if len(found) != 1:
        what = "no deployed space is" if not found else f"{len(found)} deployed spaces are"
        msg = f"{what} titled {title!r}; pass --space-id"
        raise UsageError(msg)
    return found[0]


def _genie_rollback(args: argparse.Namespace) -> int:
    from dataclasses import replace  # noqa: PLC0415 - keeps parser construction light
    from datetime import UTC, datetime  # noqa: PLC0415 - keeps parser construction light

    from bricksmith.dab import genie_promotion as promotion  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab import genie_rehearsal as rehearsal  # noqa: PLC0415 - keeps parser construction light

    context = context_from_args(args)
    project = Path(args.project).resolve()
    declared = protected_target(project, context)
    if declared is None:
        msg = "genie-rollback needs a protected target, where guarded deploys record each agent's bodies; pass --target"
        raise UsageError(msg)
    ledger = promotion.read_ledger(project, context, declared)
    history = ledger.history(args.space)
    entry = promotion.rollback_entry(history, args.to)
    current = history[-1]
    payload: dict[str, object] = {
        "applied": False,
        "current": current.summary(),
        "history": [item.summary() for item in history],
        "restore": entry.summary(),
        "space": args.space,
        "target": declared.name,
    }
    lines = [f"genie {args.space} on {declared.name}, oldest first:"]
    lines += [
        f"  {'current' if item is current else 'restore' if item is entry else '       '} {item.summary()}"
        for item in history
    ]
    if not args.apply:
        emit(args, payload, "\n".join([*lines, "preview: nothing restored (pass --apply)"]))
        return EXIT_OK
    warehouse = args.warehouse_id or entry.warehouse_id
    if "${" in warehouse:
        msg = f"the recorded body uses the bundle variable {warehouse}; pass --warehouse-id"
        raise UsageError(msg)
    require_origin(project, context, "deploy")
    port = rehearsal.connect(context)
    space_id = _rollback_space_id(port, current.title, args.space_id)
    port.update(space_id, entry.resource(), entry.title, warehouse)
    restored = replace(entry, action=promotion.ROLLBACK, deployed_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    promotion.write_ledger(project, context, declared, ledger.record([restored]))
    payload.update(applied=True, space_id=space_id)
    lines += [
        f"restored space {space_id} to the body deployed at {entry.revision[:12]}",
        "revert the declaration too: the next deploy brings the declared body back, through the promotion gate",
    ]
    emit(args, payload, "\n".join(lines))
    return EXIT_OK


def _genie_import(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_import as importer  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.jobs import Findings  # noqa: PLC0415

    project = Path(args.project).resolve()
    if bool(args.agent) == bool(args.file):
        msg = "name exactly one of an agent id and --file"
        raise UsageError(msg)
    if args.file:
        try:
            document = json.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            msg = f"cannot read {args.file}: {error}"
            raise UsageError(msg) from error
        origin = f"file {Path(args.file).name}"
    else:
        document = importer.connect(context_from_args(args)).read(args.agent)
        origin = f"space {args.agent}"
    findings = Findings()
    spec = importer.import_space(document, findings, args.key) if isinstance(document, dict) else None
    if not isinstance(document, dict):
        findings.error("genie_import_shape", args.key or "agent", "the document is not a JSON object")
    payload: dict[str, object] = {"applied": False, "findings": [item.to_dict() for item in findings.items]}
    lines = [item.text() for item in findings.items]
    if spec is None:
        emit(args, payload, "\n".join([*lines, "blocked: the agent cannot be imported"]))
        return EXIT_VALIDATION
    output = (project / (args.output or f"genie/{spec.key}.py")).resolve()
    if not output.is_relative_to(project) or output.suffix != ".py":
        msg = f"--output must be a .py file inside the project ({project})"
        raise UsageError(msg)
    source = importer.to_python(spec, origin)
    relative = output.relative_to(project).as_posix()
    payload.update(key=spec.key, output=relative, source=source)
    if not args.apply:
        emit(args, payload, "\n".join([*lines, source, f"preview: nothing written (pass --apply to write {relative})"]))
        return EXIT_OK
    if output.exists():
        msg = f"{relative} already exists; choose another --output or remove it first"
        raise UsageError(msg)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(source, encoding="utf-8")
    payload["applied"] = True
    text = f"wrote {relative}; list it under [bundle] genie_spaces in bricksmith.toml to deploy it"
    emit(args, payload, "\n".join([*lines, text]))
    return EXIT_OK


def _doctor_rows(
    args: argparse.Namespace, resource: GenieSpaceResource, window_days: float
) -> tuple[list[dict[str, object]] | None, list[dict[str, object]] | None]:
    """Return the messages and agent cost rows: from the usage tables with ``--from-tables``, else from the files."""
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415 - keeps parser construction light

    from bricksmith.monitor.cli import genie_table_rows, load_rows, reject_files  # noqa: PLC0415

    if not args.from_tables:
        return load_rows(args.messages) if args.messages else None, load_rows(args.cost) if args.cost else None
    reject_files(args, "messages", "cost")
    now = datetime.now(UTC)
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    window = now - timedelta(days=window_days)
    found = genie_table_rows(
        args, {"messages": min(month, window), "agent_cost": month}, warehouse=resource.warehouse_id
    )
    return found["messages"], found["agent_cost"]


def _declared_budgets(
    project: Path, resource: GenieSpaceResource, workspace: object, space_id: str | None
) -> tuple[GenieBudget, ...]:
    """Return the ``[genie.budgets]`` budget of the agent, once per deployed id it may resolve to."""
    from bricksmith.dab.genie_rows import budgets_for  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.monitor.genie_cost import load_budgets  # noqa: PLC0415

    try:
        declared = load_budgets(project)
    except ValidationError as error:
        raise UsageError(error.message) from None
    if space_id:
        ids = [space_id]
    else:
        try:
            ids = [space.id for space in workspace.spaces() if space.title == resource.title]  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - an unreadable listing is GD001's finding, not this lookup's
            ids = []
    return budgets_for(declared, resource.key, ids)


def _genie_doctor(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_doctor as doctor  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.build import build_resources  # noqa: PLC0415
    from bricksmith.monitor.genie_cost import budgets_from  # noqa: PLC0415

    context = context_from_args(args)
    project = Path(args.project).resolve()
    assembly = build_resources(project, target=args.target or context.bundle_target)
    if not assembly.ok:
        emit(args, {"diagnostics": [item.to_dict() for item in assembly.diagnostics]},
             "\n".join(item.text() for item in assembly.diagnostics))  # fmt: skip
        return EXIT_VALIDATION
    resource = next((item for item in assembly.resources.genie_spaces if item.key == args.agent), None)
    if resource is None:
        known = ", ".join(item.key for item in assembly.resources.genie_spaces) or "none"
        msg = f"no genie space {args.agent!r} is declared for this target (declared: {known})"
        raise UsageError(msg)
    try:
        budgets = budgets_from(json.loads(Path(args.budgets).read_text(encoding="utf-8"))) if args.budgets else ()
    except (OSError, ValueError) as error:
        msg = f"cannot read --budgets {args.budgets}: {error}"
        raise UsageError(msg) from error
    history = Path(args.history) if args.history else project / ".bricksmith" / "genie" / resource.key
    workspace, grants = doctor.connect(context)
    limits = doctor.Thresholds(args.max_benchmark_days, args.min_pass_rate, args.max_error_rate, args.window_days)
    messages, cost = _doctor_rows(args, resource, limits.window_days)
    if not args.budgets:
        budgets = _declared_budgets(project, resource, workspace, args.space_id)
    inputs = doctor.Inputs(grants=grants, history=history, messages=messages, cost=cost, budgets=budgets)
    checks = doctor.diagnose(resource, workspace, inputs, space_id=args.space_id, limits=limits)
    broken = doctor.failed(checks)
    payload = {"agent": resource.key, "checks": [check.to_dict() for check in checks], "ok": not broken}
    unproven = sum(1 for check in checks if check.status is doctor.Status.UNKNOWN)
    failures = sum(1 for check in checks if check.status is doctor.Status.FAILED)
    last = f"failed: {failures}, unconfirmed: {unproven}; nothing was changed"
    emit(args, payload, "\n".join([f"genie agent {resource.key}:", *(check.text() for check in checks), last]))
    return EXIT_VALIDATION if broken else EXIT_OK


def _genie_retire(args: argparse.Namespace) -> int:
    from bricksmith.dab import genie_feedback, genie_retire  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415
    from bricksmith.monitor.cli import load_rows  # noqa: PLC0415

    project = Path(args.project).resolve()
    _name, spec = genie_feedback.find_declaration(project, load_settings(project).genie_spaces, args.agent)
    port = genie_retire.connect(context_from_args(args))
    space_id = genie_retire.resolve(port, spec.title, args.space_id)
    history = Path(args.history) if args.history else project / ".bricksmith" / "genie" / spec.key
    messages = load_rows(args.messages) if args.messages else None
    plan = genie_retire.plan_retirement(project, spec.key, space_id, history=history, messages=messages)
    payload: dict[str, object] = {**plan.to_dict(project), "applied": False}
    if not args.apply:
        emit(args, payload, f"{plan.to_text(project)}\npreview: nothing written or trashed (pass --apply to retire)")
        return EXIT_OK
    record = genie_retire.retire(project, plan, port, messages)
    payload["applied"] = True
    emit(
        args,
        payload,
        f"{plan.to_text(project)}\nexported and trashed {space_id}; recorded in {record.relative_to(project)}",
    )
    return EXIT_OK


def _propose_table_rows(args: argparse.Namespace) -> dict[str, list[dict[str, object]]]:
    """Read the messages and the feedback usage tables; the restricted text columns are never read."""
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415 - keeps parser construction light

    from bricksmith.monitor.cli import genie_table_rows, reject_files  # noqa: PLC0415

    reject_files(args, "messages", "feedback")
    start = datetime.now(UTC) - timedelta(days=BACKLOG_DAYS)
    return genie_table_rows(args, {"messages": start, "feedback": start})


def _genie_rows(
    args: argparse.Namespace, project: Path, tables: dict[str, list[dict[str, object]]] | None = None
) -> tuple[list[dict[str, object]], int, str]:
    """Return the triage rows: the ``feedback`` usage table, ``--feedback`` rows, ``--triage``, else the portal's log.

    With ``--from-tables`` the feedback table is the source unless ``--triage`` names the log, which also carries the
    text (question, corrected SQL, instruction) the table does not. The log also gives how many of its lines could not
    be read and what named it; a table source gives zero and no name.
    """
    from bricksmith.monitor.cli import load_rows  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.portal.config import load as load_portal  # noqa: PLC0415
    from bricksmith.portal.genie.triage import TriageStore  # noqa: PLC0415

    if tables is not None and not args.triage:
        return tables["feedback"], 0, ""
    if args.feedback and args.triage:
        msg = "name at most one of --triage and --feedback"
        raise UsageError(msg)
    if args.feedback:
        return load_rows(args.feedback), 0, ""
    path = args.triage or load_portal(project).tables.get("genie", {}).get("triage_path")
    if not path:
        msg = "name the triage: --triage FILE, --feedback FILE, or [portal.genie] triage_path in bricksmith.toml"
        raise UsageError(msg)
    file = Path(str(path)).expanduser()
    if not file.is_absolute():
        file = project / file
    if not file.is_file():
        msg = f"triage log not found: {file}"
        raise UsageError(msg)
    rows, unread = TriageStore(file).read()
    return rows, unread, "--triage" if args.triage else "[portal.genie] triage_path"


def _genie_propose(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime  # noqa: PLC0415 - keeps parser construction light

    from bricksmith.dab import genie_feedback as feedback  # noqa: PLC0415
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415
    from bricksmith.monitor.cli import load_rows  # noqa: PLC0415

    if args.max_age_days is not None and not (args.messages or args.from_tables):
        msg = "--max-age-days needs --messages: the rows of the Genie usage messages table"
        raise UsageError(msg)
    project = Path(args.project).resolve()
    name, spec = feedback.find_declaration(project, load_settings(project).genie_spaces, args.agent)
    table_rows = _propose_table_rows(args) if args.from_tables else None
    rows, unread, log = _genie_rows(args, project, table_rows)
    messages = table_rows["messages"] if table_rows else load_rows(args.messages) if args.messages else None
    found = feedback.propose(spec, rows, args.space_id)
    payload: dict[str, object] = {**found.to_dict(), "declaration": name, "applied": False}
    lines = [found.to_text()]
    if log:
        payload["unread_lines"] = unread
    if unread:
        lines.insert(
            0,
            f"{unread} line(s) of the triage log ({log}) could not be read: a proposal or a count below may miss a "
            "triage, or keep one that a later line replaced",
        )
    breached = False
    if messages is not None:
        backlog = feedback.thumbs_down_backlog(messages, rows, now=datetime.now(UTC), max_age_days=args.max_age_days)
        mine = [item for item in backlog if item.space_id == args.space_id]
        payload["backlog"] = [item.to_dict() for item in mine]
        for item in mine or [feedback.Backlog(args.space_id, 0, None, 0)]:
            age = "-" if item.oldest_days is None else f"{item.oldest_days} day(s)"
            lines.append(f"thumbs-down not triaged: {item.open}, oldest {age}, over the limit {item.over_limit}")
            breached = breached or item.over_limit > 0
    if not args.apply:
        lines.append(f"preview: nothing written (pass --apply to write {name})")
    elif found.proposals:
        feedback.apply_to_file(project / name, spec, found.proposals)
        payload["applied"] = True
        lines.append(f"wrote {len(found.proposals)} proposal(s) to {name}; review the diff and run the formatter")
    else:
        lines.append(f"nothing to write to {name}")
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if breached else EXIT_OK


def _register_genie_check(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-check",
        help="check declared Genie spaces' example and benchmark SQL and lint their benchmarks; offline unless "
        "--explain",
        parents=[global_parent()],
    )
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument(
        "--columns", metavar="FILE", help="JSON of table identifier -> column names; checks qualified column references"
    )
    command.add_argument(
        "--explain",
        action="store_true",
        help="also run EXPLAIN for every statement on --warehouse-id (needs an explicit --profile; nothing is run "
        "for results)",
    )
    command.add_argument("--warehouse-id", help="the SQL warehouse --explain plans on")
    command.set_defaults(handler=_genie_check)


def _register_genie_doctor(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-doctor",
        help="check one declared Genie agent's health in one read-only pass: reachable, warehouse, grants, benchmark "
        "age and pass rate, error rate and budget (codes GD001-GD006)",
        parents=[global_parent()],
    )
    command.add_argument("agent", help="key of the declared agent ([bundle] genie_spaces)")
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--space-id", help="deployed space id (default: the one space titled like the declaration)")
    command.add_argument("--history", help="where benchmark runs are stored (default: .bricksmith/genie/<agent>)")
    command.add_argument("--messages", help="rows of the Genie usage `messages` table (.csv or .jsonl): error rate")
    command.add_argument("--cost", help="rows of the Genie usage agent cost table (.csv or .jsonl): budget status")
    command.add_argument(
        "--budgets",
        help="JSON list of {agent, monthly, thresholds} budgets (agent is the space id); default: [genie.budgets] "
        "of the project, keyed by agent",
    )
    command.add_argument("--max-benchmark-days", type=float, default=14.0, help="oldest acceptable benchmark run")
    command.add_argument("--min-pass-rate", type=float, default=0.8, help="lowest acceptable benchmark pass rate")
    command.add_argument("--max-error-rate", type=float, default=0.1, help="highest acceptable failed-message share")
    command.add_argument("--window-days", type=float, default=7.0, help="days of messages the error rate covers")
    from_tables_options(command)
    command.set_defaults(handler=_genie_doctor)


def _register_genie_retire(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-retire",
        help="export a deployed Genie agent's body, declaration, benchmarks and usage, then trash it and record it "
        "(preview by default)",
        parents=[global_parent()],
    )
    command.add_argument("agent", help="key of the declared agent ([bundle] genie_spaces)")
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--space-id", help="deployed space id (default: the one space titled like the declaration)")
    command.add_argument("--history", help="where benchmark runs are stored (default: .bricksmith/genie/<agent>)")
    command.add_argument("--messages", help="rows of the Genie usage `messages` table (.csv or .jsonl) to export")
    command.add_argument("--apply", action="store_true", help="export, trash and record (default: preview)")
    command.set_defaults(handler=_genie_retire)


def _register_genie_import(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-import",
        help="write a declaration from a deployed Genie agent (preview by default; never writes to the workspace)",
        parents=[global_parent()],
    )
    command.add_argument("agent", nargs="?", help="id of the deployed agent (space id) to read")
    command.add_argument("--file", help="a saved Get Genie Space response or serialized_space body (no workspace call)")
    command.add_argument("--project", default=".", help="project root the declaration is written under (default: .)")
    command.add_argument("--key", help="resource key of the declaration (default: derived from the title)")
    command.add_argument("--output", help="project-relative .py file to write (default: genie/<key>.py)")
    command.add_argument("--apply", action="store_true", help="write the file (default: preview)")
    command.set_defaults(handler=_genie_import)


def _register_genie_rehearse(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-rehearse",
        help="benchmark a candidate Genie space in a rehearsal space and compare it with the published one",
        parents=[global_parent()],
    )
    command.add_argument("--project", default=".", help="root holding bricksmith.toml and databricks.yml (default: .)")
    command.add_argument("--space", required=True, help="key of the declared space ([bundle] genie_spaces)")
    command.add_argument("--label", help="names the rehearsal space (default: the target name)")
    command.add_argument(
        "--warehouse-id", help="warehouse of the rehearsal space (needed when the space uses a variable)"
    )
    command.add_argument("--keep", action="store_true", help="keep the rehearsal space instead of trashing it")
    command.add_argument(
        "--apply", action="store_true", help="create the rehearsal space and run it (default: preview)"
    )
    command.add_argument("--history", help="where runs are stored (default: .bricksmith/genie/<space>/rehearsal)")
    command.add_argument("--revision", help="revision stamped on the stored runs (default: the project's git HEAD)")
    command.add_argument(
        "--timeout", type=float, default=1200.0, help="seconds to wait per benchmark run (default: 1200)"
    )
    command.set_defaults(handler=_genie_rehearse)


def _register_genie_rollback(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-rollback",
        help="restore a Genie agent on a protected target to an earlier deployed body (default: preview)",
        parents=[global_parent()],
    )
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--space", required=True, help="key of the declared space ([bundle] genie_spaces)")
    command.add_argument("--to", help="revision (or its prefix) whose body to restore (default: the previous one)")
    command.add_argument("--space-id", help="deployed space id (default: the one space titled like the current body)")
    command.add_argument("--warehouse-id", help="warehouse to restore with (needed when the body uses a variable)")
    command.add_argument("--apply", action="store_true", help="restore the body (default: preview)")
    command.set_defaults(handler=_genie_rollback)


def _register_genie_test(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-test",
        help="ask a declared Genie space's sample questions, check who ran the SQL and track benchmark regressions",
        parents=[global_parent()],
    )
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--space", required=True, help="key of the declared space ([bundle] genie_spaces)")
    command.add_argument("--space-id", help="deployed space id (default: the one space titled like the declaration)")
    command.add_argument("--benchmark", action="store_true", help="also run a benchmark evaluation and compare it")
    command.add_argument("--history", help="where benchmark runs are stored (default: .bricksmith/genie/<space>)")
    command.add_argument("--revision", help="revision stamped on the stored run (default: the project's git HEAD)")
    command.add_argument(
        "--timeout", type=float, default=1200.0, help="seconds to wait for the benchmark run (default: 1200)"
    )
    command.set_defaults(handler=_genie_test)


def _register_genie_propose(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "genie-propose",
        help="turn triaged Genie feedback into proposed benchmarks, example queries and instruction lines for a "
        "declared agent (preview by default; offline)",
        parents=[global_parent()],
    )
    command.add_argument("agent", help="key of the declared agent ([bundle] genie_spaces)")
    command.add_argument("--space-id", required=True, help="id of the deployed agent the triage rows name")
    command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    command.add_argument("--triage", help="the triage log (default: [portal.genie] triage_path)")
    command.add_argument("--feedback", help="rows of the Genie usage `feedback` table (.csv or .jsonl)")
    command.add_argument(
        "--messages", help="rows of the Genie usage `messages` table (.csv or .jsonl): reports the thumbs-down backlog"
    )
    command.add_argument(
        "--max-age-days",
        type=float,
        help="service level: exit 4 when a thumbs-down nobody triaged is older than this many days",
    )
    from_tables_options(command)
    command.add_argument("--apply", action="store_true", help="write the proposals into the declaration")
    command.set_defaults(handler=_genie_propose)


def _register_units_migrate(units: argparse.ArgumentParser) -> None:
    commands = units.add_subparsers(dest="units_command", required=False)
    migrate = commands.add_parser(
        "migrate",
        help="move resources between units by unbind and bind, from a saved `bundle units --json`; previews unless "
        "--apply",
        parents=[global_parent()],
    )
    source = migrate.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--from", dest="from_file", metavar="FILE", help="`bundle units --json` saved before the change"
    )
    source.add_argument(
        "--from-project",
        dest="from_project",
        action="store_true",
        help="the project deployed as one bundle at its root (no units before): move what the working tree owns "
        "out of it into the declared units",
    )
    migrate.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    migrate.add_argument(
        "--apply",
        action="store_true",
        help="run `databricks bundle deployment unbind` and `bind` in order (default: preview)",
    )
    migrate.set_defaults(handler=_migrate)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``bundle resources`` and ``validate`` (offline) and ``plan`` (a read-only Databricks CLI call)."""
    group = subparsers.add_parser(
        "bundle", help="inspect and validate native bundle resources", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)
    _register_genie_test(commands)
    _register_genie_rehearse(commands)
    _register_genie_rollback(commands)
    _register_genie_import(commands)
    _register_genie_doctor(commands)
    _register_genie_retire(commands)
    for name, handler, text in (
        ("resources", _resources, "print the resource snapshot/plan (JSON with --json)"),
        ("validate", _validate, "validate resources and jobs; exit 4 on errors"),
        ("units", _units, "list each deployment unit and the resources it owns, with the reason; exit 4 on errors"),
    ):
        command = commands.add_parser(name, help=text, parents=[global_parent()])
        command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
        if name != "units":
            command.add_argument("--unit", help="only the resources this deployment unit owns ([units.<name>])")
        else:
            _register_units_migrate(command)
        command.set_defaults(handler=handler)
    plan = commands.add_parser(
        "plan",
        help="review what a deploy would create, change, delete or recreate (read-only Databricks CLI call)",
        parents=[global_parent()],
    )
    plan.add_argument(
        "--project",
        default=".",
        help="bundle root holding databricks.yml, or the project root with --unit (default: .)",
    )
    plan.add_argument("--unit", help="plan this deployment unit, from its declared root ([units.<name>])")
    plan.add_argument("--save", metavar="FILE", help="save the plan (owner-only file) for `bundle apply`")
    plan.add_argument(
        "--on-destroy",
        choices=ON_DESTROY_CHOICES,
        default="fail",
        help="a plan that deletes or recreates a resource: fail (exit 4, default), warn or allow",
    )
    plan.set_defaults(handler=_plan)
    apply = commands.add_parser(
        "apply",
        help="deploy a saved plan if the remote state is unchanged; previews unless --apply",
        parents=[global_parent()],
    )
    apply.add_argument("plan", help="file written by `bundle plan --save`")
    apply.add_argument("--project", help="bundle root (default: the one the plan was saved from)")
    apply.add_argument("--apply", action="store_true", help="run `databricks bundle deploy --plan` (default: preview)")
    apply.add_argument(
        "--allow-destroy", action="store_true", help="allow a saved plan that deletes or recreates a resource"
    )
    apply.set_defaults(handler=_apply)
    status = commands.add_parser(
        "status",
        help="show the revision last deployed to the target, from its remote marker (read-only)",
        parents=[global_parent()],
    )
    status.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    status.set_defaults(handler=_status)
    adopt = commands.add_parser(
        "adopt",
        help="bind existing workspace Genie spaces instead of duplicating them; previews unless --apply",
        parents=[global_parent()],
    )
    adopt.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    adopt.add_argument("--unit", help="adopt the spaces this deployment unit owns ([units.<name>])")
    adopt.add_argument(
        "--apply", action="store_true", help="run `databricks bundle deployment bind` (default: preview)"
    )
    adopt.set_defaults(handler=_adopt)
    genie = commands.add_parser(
        "genie-preflight",
        help="check the tables, functions and folders declared Genie spaces need, then preview the bundle plan",
        parents=[global_parent()],
    )
    genie.add_argument("--project", default=".", help="root holding bricksmith.toml and databricks.yml (default: .)")
    genie.add_argument("--apply", action="store_true", help="create missing folders and deploy (default: preview)")
    genie.add_argument("--allow-destroy", action="store_true", help="allow a plan that deletes or recreates a resource")
    genie.add_argument("--inventory", action="store_true", help="match the deployed spaces to the declarations")
    genie.set_defaults(handler=_genie_preflight)
    grants = commands.add_parser(
        "genie-grants",
        help="check that the consumers of declared Genie spaces hold the grants their answers need (read-only)",
        parents=[global_parent()],
    )
    grants.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    grants.set_defaults(handler=_genie_grants)
    warehouses = commands.add_parser(
        "genie-warehouses",
        help="check that Genie space warehouses carry the declared tags and budget policy (read-only)",
        parents=[global_parent()],
    )
    warehouses.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    warehouses.set_defaults(handler=_genie_warehouses)
    _register_genie_check(commands)
    _register_genie_propose(commands)
