"""The submit launcher: a saved load sheet runs as a one-off job with a named compute profile and its ceiling.

:func:`prepare_submit` turns a load sheet into the ``runs/submit`` request: one ``load`` task running the deployed
entrypoint with ``--sheet``, on ``serverless`` (the default) or a cluster declared under ``[bundle.clusters]``, with
the sheet's ceiling as the run's ``timeout_seconds``. It reads, never writes. :func:`submit` acts: it checks the
compute policy (:func:`bricksmith.compute_policy.check_computes`), refuses a second active run of the same target,
uploads the sheet next to the deployed project and submits the run through a :class:`Submitter` port.
:class:`SdkSubmitter` adapts a Databricks ``WorkspaceClient``; tests use an in-memory fake.

The target of a run is the bundle target plus the sorted ids of the tasks the sheet builds; its digest names the run
``bricksmith-submit <target> <digest>``, and an active submit run with that name is a duplicate.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.compute_policy import DEFAULT_COMPUTE, check_computes, job_compute
from bricksmith.dab.adapter import ENVIRONMENT_KEY, _library, _new_cluster  # pyright: ignore[reportPrivateUsage]
from bricksmith.dab.jobs import ENTRY_POINT, PACKAGE, _cluster_resource  # pyright: ignore[reportPrivateUsage]
from bricksmith.errors import UsageError, ValidationError
from bricksmith.runner.load import BUILD, RUN_VERDICT

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.spec import BundleSettings
    from bricksmith.protection import PrincipalLookup
    from bricksmith.runner.load import LoadSheet

#: The prefix of every run this launcher submits; the run name adds the bundle target and the target's digest.
RUN_PREFIX: Final = "bricksmith-submit"
#: The single task of a submitted run.
TASK_KEY: Final = "load"
#: The workspace root every deployed path starts with.
WORKSPACE_ROOT: Final = "/Workspace/"
#: Where, under the deployed project root, the sheet of a submitted run is uploaded.
SHEET_DIR: Final = ".bricksmith/submit"
_DIGEST: Final = 12
_UNSET_ROOT: Final = "<--root>"
_UNSET_WHEEL: Final = "<--wheel>"


class DuplicateRunError(ValidationError):
    """A run of the same target is still active."""

    code = "duplicate_run"


class Submitter(Protocol):
    """What the launcher needs from a workspace."""

    def active_runs(self) -> Mapping[str, int]:
        """Return the active one-off runs, run name to run id."""
        ...

    def upload(self, path: str, data: bytes) -> None:
        """Write ``data`` to the workspace file ``path`` (a ``/Workspace/...`` path), replacing it."""
        ...

    def submit(self, body: Mapping[str, Any]) -> int:
        """Submit the one-off run ``body`` and return its run id."""
        ...


@dataclass(frozen=True)
class SubmitRequest:
    """What a submit would do: the run's name, compute, estimate, ceiling, cost and request body."""

    run_name: str
    target: str
    tasks: tuple[str, ...]
    compute: str
    sheet_path: str
    body: Mapping[str, Any]
    verdict: str
    reason: str
    estimate_seconds: float | None
    ceiling_seconds: int | None
    rate: float | None = None

    @property
    def cost(self) -> tuple[float, float | None] | None:
        """Return the estimated and the most cost at ``rate`` per hour, or ``None`` without a rate or estimate."""
        if self.rate is None or self.estimate_seconds is None:
            return None
        most = self.ceiling_seconds * self.rate / 3600 if self.ceiling_seconds is not None else None
        return self.estimate_seconds * self.rate / 3600, most

    def problems(self) -> tuple[str, ...]:
        """Return why this request cannot be submitted (empty when it can)."""
        found: list[str] = []
        if self.verdict != RUN_VERDICT:
            found.append(f"the load sheet says {self.verdict}: {self.reason}; plan the load again")
        if self.ceiling_seconds is None:
            found.append("the load sheet has no ceiling; plan it with measured tasks or --budget")
        if not self.tasks:
            found.append("the load sheet builds no task")
        if _UNSET_ROOT in self.sheet_path:
            found.append("--root names the workspace path the project was deployed to")
        elif not self.sheet_path.startswith(WORKSPACE_ROOT):
            found.append(f"--root must be a workspace path starting with {WORKSPACE_ROOT}")
        wheel = _wheel_of(self.body)
        if wheel == _UNSET_WHEEL:
            found.append("no wheel: pass --wheel or declare [bundle] wheel")
        elif not _resolvable(wheel):
            found.append(f"wheel {wheel!r} is relative or a glob; pass --wheel with a workspace path or requirement")
        return tuple(found)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        cost = self.cost
        return {
            "body": dict(self.body), "ceiling_seconds": self.ceiling_seconds, "compute": self.compute,
            "cost": None if cost is None else {"estimate": cost[0], "most": cost[1], "rate_per_hour": self.rate},
            "estimate_seconds": self.estimate_seconds, "problems": list(self.problems()), "reason": self.reason,
            "run_name": self.run_name, "sheet_path": self.sheet_path, "target": self.target,
            "tasks": list(self.tasks), "verdict": self.verdict,
        }  # fmt: skip


def built_tasks(sheet: LoadSheet) -> tuple[str, ...]:
    """Return the sorted ids of the tasks the sheet builds (a task with at least one period to build)."""
    return tuple(sorted(t.task_id for t in sheet.tasks if any(p.state == BUILD for p in t.periods)))


def run_name(target: str, tasks: tuple[str, ...]) -> str:
    """Return the run name of ``target`` building ``tasks``: the prefix, the target and a digest of both."""
    digest = hashlib.sha256("\n".join((target, *tasks)).encode()).hexdigest()[:_DIGEST]
    return f"{RUN_PREFIX} {target} {digest}"


def _wheel_of(body: Mapping[str, Any]) -> str:
    for environment in body.get("environments", ()):
        return str(environment["spec"]["dependencies"][0])
    library = body["tasks"][0]["libraries"][0]
    return str(library.get("whl") or library.get("pypi", {}).get("package", ""))


def _resolvable(wheel: str) -> bool:
    """Tell whether ``runs/submit`` can install ``wheel``: an absolute workspace or volume path, or a requirement."""
    if "*" in wheel:
        return False
    if wheel.endswith(".whl"):
        return wheel.startswith(("/Workspace/", "/Volumes/", "dbfs:/"))
    return "/" not in wheel


def _compute_fields(compute: str, settings: BundleSettings, wheel: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the task fields and the body fields of ``compute``."""
    if compute == DEFAULT_COMPUTE:
        spec = {"environment_version": settings.environment_version, "dependencies": [wheel]}
        environment = {"environment_key": ENVIRONMENT_KEY, "spec": spec}
        return {"environment_key": ENVIRONMENT_KEY}, {"environments": [environment]}
    cluster = settings.clusters.get(compute)
    if cluster is None:
        declared = ", ".join(sorted(settings.clusters)) or "none"
        msg = f"unknown compute {compute!r}: use {DEFAULT_COMPUTE} or a [bundle.clusters] name (declared: {declared})"
        raise UsageError(msg)
    return {"new_cluster": _new_cluster(_cluster_resource(cluster)), "libraries": [_library(wheel)]}, {}


def prepare_submit(  # noqa: PLR0913 - the sheet and every launch choice, keyword-only
    sheet: LoadSheet,
    settings: BundleSettings,
    *,
    target: str,
    compute: str = DEFAULT_COMPUTE,
    root: str | None = None,
    wheel: str | None = None,
    env: str | None = None,
    rate: float | None = None,
) -> SubmitRequest:
    """Return the one-off run that would load ``sheet`` on ``compute``; nothing is read remotely or written.

    ``root`` is the workspace path the project was deployed to, ``wheel`` the dependency that carries bricksmith
    (default: ``[bundle] wheel``), ``env`` the environment the job activates and ``rate`` the cost per hour.
    """
    if rate is not None and rate < 0:
        msg = f"the rate must not be negative, got {rate}"
        raise UsageError(msg)
    tasks = built_tasks(sheet)
    name = run_name(target, tasks)
    base = (root or _UNSET_ROOT).rstrip("/")
    sheet_path = f"{base}/{SHEET_DIR}/{name.rsplit(' ', 1)[-1]}.json"
    parameters = ["--project", base, "--target", target]
    if env:
        parameters += ["--env", env]
    parameters += ["--sheet", sheet_path]
    task_fields, body_fields = _compute_fields(compute, settings, wheel or settings.wheel or _UNSET_WHEEL)
    task = {
        "task_key": TASK_KEY,
        "python_wheel_task": {"package_name": PACKAGE, "entry_point": ENTRY_POINT, "parameters": parameters},
        **task_fields,
    }
    body: dict[str, Any] = {"run_name": name, "tasks": [task], **body_fields}
    if sheet.ceiling_seconds is not None:
        body["timeout_seconds"] = sheet.ceiling_seconds
    return SubmitRequest(
        name,
        target,
        tasks,
        compute,
        sheet_path,
        body,
        sheet.verdict,
        sheet.reason,
        sheet.estimate_seconds,
        sheet.ceiling_seconds,
        rate,
    )


def submit(  # noqa: PLR0913 - the request, its sheet, the project and the ports
    request: SubmitRequest,
    sheet: LoadSheet,
    *,
    project_root: Path | str,
    context: ExecutionContext,
    submitter: Submitter,
    lookup: PrincipalLookup | None = None,
) -> int:
    """Check, upload and submit ``request``; return the run id.

    The compute policy and the request's problems are checked first, then the active runs: a refusal uploads and
    submits nothing.
    """
    cluster = "" if request.compute == DEFAULT_COMPUTE else request.compute
    check_computes(project_root, context, [job_compute(cluster)], lookup=lookup)
    problems = request.problems()
    if problems:
        raise ValidationError("; ".join(problems))
    active = submitter.active_runs().get(request.run_name)
    if active is not None:
        msg = f"run {active} of the same target is still active ({request.run_name}); wait for it or cancel it"
        raise DuplicateRunError(msg)
    submitter.upload(request.sheet_path, sheet.to_json().encode())
    return submitter.submit(request.body)


class SdkSubmitter:
    """A :class:`Submitter` over a Databricks ``WorkspaceClient``."""

    def __init__(self, workspace: Any) -> None:  # noqa: ANN401 - a WorkspaceClient
        """Bind ``workspace``."""
        self.workspace = workspace

    def active_runs(self) -> dict[str, int]:
        """List the active one-off runs through ``jobs.list_runs``."""
        from databricks.sdk.service.jobs import RunType  # noqa: PLC0415 - the sdk extra, only when acting

        runs = self.workspace.jobs.list_runs(active_only=True, run_type=RunType.SUBMIT_RUN)
        return {run.run_name: run.run_id for run in runs if run.run_name and run.run_name.startswith(RUN_PREFIX)}

    def upload(self, path: str, data: bytes) -> None:
        """Upload ``data`` to the workspace file ``path``, creating its folder."""
        import io  # noqa: PLC0415 - only when acting

        from databricks.sdk.service.workspace import ImportFormat  # noqa: PLC0415 - the sdk extra

        relative = "/" + path.removeprefix(WORKSPACE_ROOT)
        self.workspace.workspace.mkdirs(relative.rsplit("/", 1)[0])
        self.workspace.workspace.upload(relative, io.BytesIO(data), format=ImportFormat.AUTO, overwrite=True)

    def submit(self, body: Mapping[str, Any]) -> int:
        """Submit ``body`` to ``/api/2.2/jobs/runs/submit`` and return the run id."""
        answer = self.workspace.api_client.do("POST", "/api/2.2/jobs/runs/submit", body=dict(body))
        return int(answer["run_id"])


def sdk_submitter(context: ExecutionContext) -> Submitter:
    """Return the SDK submitter of ``context``'s workspace."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - the workspace client, only when acting

    return SdkSubmitter(Clients(context).workspace())


__all__ = [
    "RUN_PREFIX",
    "DuplicateRunError",
    "SdkSubmitter",
    "SubmitRequest",
    "Submitter",
    "built_tasks",
    "prepare_submit",
    "run_name",
    "sdk_submitter",
    "submit",
]
