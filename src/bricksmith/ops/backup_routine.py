"""The ``code-backup`` routine: ``ops backup-code`` as routine findings.

The routine plans the declared backup (``[ops.backup]``) through the run's explicit execution context. A declared
folder that selects no file is a critical ``backup_empty`` finding and the run ``failed``; files skipped (too large,
wrong extension, Git folder) are an info ``backup_skipped`` finding and never block. Read-only by default: the plan
changes nothing, so a preview run proves the selection, not a backup. With ``apply = true`` the archives are written
to the volume and a folder whose selection was not written is a critical ``backup_unwritten`` finding. That a backup
ran recently is the ledger's job: ``routine status --fail-on-overdue`` fails when the last successful run of a
routine that applies is older than its ``every``.

Options (``[routines.code-backup] options``): ``apply`` (default ``false``) and ``date`` (``YYYY-MM-DD`` folder name,
default today's UTC date by the run's clock).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.routines.model import ATTENTION, FAILED, OK, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE

if TYPE_CHECKING:
    from bricksmith.ops.backup import BackupReport
    from bricksmith.routines.model import RoutineContext

EMPTY = "backup_empty"
UNWRITTEN = "backup_unwritten"
SKIPPED = "backup_skipped"


def _clients(context: RoutineContext) -> tuple[Any, Any]:
    """Return the workspace source and the volume client of the explicit context; tests replace this."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.io.volumes import files_api_client  # noqa: PLC0415
    from bricksmith.ops.backup import SdkWorkspaceSource  # noqa: PLC0415

    if context.execution is None:
        msg = "backing up code needs an explicit execution context"
        raise ValidationError(msg)
    clients = Clients(context.execution)
    return SdkWorkspaceSource(clients.workspace()), files_api_client(clients)


def _findings(report: BackupReport) -> list[RoutineFinding]:
    found: list[RoutineFinding] = []
    for folder in report.folders:
        if not folder.selected and not folder.written:
            found.append(RoutineFinding(EMPTY, "critical", folder.folder, "no file selected for the archive"))
        elif report.applied and not folder.written:
            found.append(RoutineFinding(UNWRITTEN, "critical", folder.folder, f"{folder.archive} was not written"))
        if folder.skipped:
            detail = f"{len(folder.skipped)} file(s) skipped: {', '.join(sorted({s.reason for s in folder.skipped}))}"
            found.append(RoutineFinding(SKIPPED, "info", folder.folder, detail))
    return found


def code_backup(context: RoutineContext) -> RoutineResult:
    """Plan (or with ``apply`` write) the declared code backup; see the module docstring for the verdict."""
    from bricksmith.ops.backup import build_config, load_backup_settings, plan_backup, run_backup  # noqa: PLC0415

    apply, date = context.options.get("apply", False), context.options.get("date", "")
    if not isinstance(apply, bool) or not isinstance(date, str):
        msg = "code-backup options: apply must be true or false and date a string"
        raise ValidationError(msg)
    day = date or context.clock().date().isoformat()
    try:
        config = build_config(load_backup_settings(context.root), {})
        source, volume = _clients(context)
        report = run_backup(source, volume, config, date=day) if apply else plan_backup(source, config, date=day)
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the code backup cannot run: {error}")
    findings = _findings(report)
    critical = sum(1 for f in findings if f.severity == "critical")
    mode = "written" if report.applied else "planned"
    summary = f"{len(report.folders)} folder(s) {mode} to {report.volume} for {report.date}: {critical} critical"
    if critical:
        return RoutineResult(FAILED, tuple(findings), (), summary)
    return RoutineResult(ATTENTION if findings else OK, tuple(findings), (), summary)
