"""Diagnose a failed Databricks job run from its run id: failed tasks, cleaned output and the end of each traceback.

:func:`diagnose_run` reads a run (a job run or a single task run) through a workspace client (``jobs.get_run`` and
``jobs.get_run_output``; a real ``WorkspaceClient`` or a fake), picks the failed tasks and cleans each one's error text:
terminal colour codes removed, workspace paths rewritten to repo-relative ones, secrets redacted and only the last lines
of the traceback kept. Nothing in the workspace changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError
from bricksmith.ops.redact import redact_text

if TYPE_CHECKING:
    from collections.abc import Collection

#: How many lines of a traceback the report keeps (its end, where the error is).
TAIL_LINES = 12
_MAX_TEXT = 4000
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_ROOTS = ("src", "tests", "notebooks")
_WORKSPACE = re.compile(r"/(?:Workspace|Repos|Volumes)/[^\s\"'<>():,]+")
_FAILED = frozenset({"FAILED", "TIMEDOUT", "INTERNAL_ERROR", "MAXIMUM_CONCURRENT_RUNS_REACHED", "UPSTREAM_FAILED",
                     "SUCCESS_WITH_FAILURES"})  # fmt: skip


def strip_ansi(text: str) -> str:
    """Remove terminal colour and cursor escape sequences."""
    return _ANSI.sub("", text)


def _repo_relative(match: re.Match[str]) -> str:
    parts = match.group(0).split("/")
    if ".bundle" in parts and "files" in parts[parts.index(".bundle") :]:  # a bundle's synced project root
        return "/".join(parts[parts.index("files", parts.index(".bundle")) + 1 :])
    for index, part in enumerate(parts):
        if part in _ROOTS and index > 1:
            return "/".join(parts[index:])
    return "/".join(parts[-2:]) if len(parts) > 2 else match.group(0)  # noqa: PLR2004 - a path with a folder and a file


def relativize_paths(text: str) -> str:
    """Rewrite workspace paths (``/Workspace/...``, ``/Repos/...``) to repo-relative ones, user names included."""
    return _WORKSPACE.sub(_repo_relative, text)


def clean_text(text: str, limit: int = _MAX_TEXT) -> str:
    """Strip colour codes, rewrite workspace paths and redact secrets; the result is bounded."""
    return redact_text(relativize_paths(strip_ansi(text)), limit=limit)


def tail(text: str, lines: int = TAIL_LINES) -> str:
    """Return the last ``lines`` non-empty lines of ``text``."""
    kept = [line.rstrip() for line in text.splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


def _word(value: object) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value)).upper()


def _failed(state: object) -> bool:
    return _word(getattr(state, "result_state", None)) in _FAILED or _word(
        getattr(state, "life_cycle_state", None)
    ) == ("INTERNAL_ERROR")


@dataclass(frozen=True)
class TaskDiagnosis:
    """One failed task: its run id, a one-line message, the end of its traceback and any logs tail."""

    task_key: str
    run_id: int | None
    result: str
    message: str
    traceback: str
    logs: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready form."""
        return {
            "task_key": self.task_key, "run_id": self.run_id, "result": self.result, "message": self.message,
            "traceback": self.traceback, "logs": self.logs,
        }  # fmt: skip


@dataclass(frozen=True)
class RunDiagnosis:
    """The summary of one run: its state and every failed task."""

    run_id: int
    job_id: int | None
    state: str
    message: str
    url: str
    tasks: tuple[TaskDiagnosis, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready form."""
        return {
            "run_id": self.run_id, "job_id": self.job_id, "state": self.state, "message": self.message,
            "url": self.url, "failed_tasks": [t.to_dict() for t in self.tasks],
        }  # fmt: skip

    def to_text(self) -> str:
        """Return the short human report."""
        lines = [f"run {self.run_id}: {self.state}" + (f" — {self.message}" if self.message else "")]
        if self.url:
            lines.append(f"  {self.url}")
        if not self.tasks:
            lines.append("no failed task found" if self.state == "failed" else "nothing to diagnose")
        for task in self.tasks:
            lines.append(f"- task {task.task_key} (run {task.run_id}): {task.result}")
            if task.message:
                lines.append(f"  {task.message}")
            lines.extend(f"    {row}" for row in task.traceback.splitlines())
        return "\n".join(lines)


def _output(workspace: Any, run_id: object, *, quote_errors: bool) -> tuple[str, str, str]:  # noqa: ANN401 - a client
    """Return the cleaned error, traceback tail and logs tail of one task run's output (empty when unavailable)."""
    if not isinstance(run_id, int):
        return "", "", ""
    try:
        out = workspace.jobs.get_run_output(run_id=run_id)
    except Exception as error:  # noqa: BLE001 - one task without output must not hide the others
        why = clean_text(str(error), 200) if quote_errors else type(error).__name__
        return f"output unavailable: {why}", "", ""
    error = clean_text(str(getattr(out, "error", "") or ""), 500)
    trace = tail(clean_text(str(getattr(out, "error_trace", "") or "")))
    logs = tail(clean_text(str(getattr(out, "logs", "") or "")), 6)
    return error, trace, logs


def _latest_attempts(tasks: list[Any]) -> list[Any]:
    """Keep one entry per task key, the last attempt: a retried task is listed once per attempt in a run."""
    latest: dict[str, Any] = {}
    for task in tasks:
        key = str(getattr(task, "task_key", "") or getattr(task, "run_id", ""))
        attempt = getattr(task, "attempt_number", 0)
        held = latest.get(key)
        if held is None or (isinstance(attempt, int) and attempt >= (getattr(held, "attempt_number", 0) or 0)):
            latest[key] = task
    return list(latest.values())


def diagnose_run(
    workspace: Any,  # noqa: ANN401 - a WorkspaceClient or a fake
    run_id: int,
    *,
    job_ids: Collection[int] | None = None,
    quote_errors: bool = True,
) -> RunDiagnosis:
    """Fetch ``run_id`` (a job run or a task run) and diagnose each of its failed tasks.

    ``job_ids`` narrows the run to those jobs (the portal passes its bundle's); a run of another job is refused before
    any output is read. ``quote_errors=False`` (a screen) names a failed read by the type of its error alone; a command
    keeps the platform's text, cleaned.
    """
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        msg = "run id must be a positive number"
        raise ValidationError(msg)
    try:
        run = workspace.jobs.get_run(run_id=run_id)
    except Exception as error:  # noqa: BLE001 - the SDK's not-found and permission errors become one clear refusal
        why = clean_text(str(error), 200) if quote_errors else type(error).__name__
        msg = f"cannot read run {run_id}: {why}"
        raise ValidationError(msg) from None
    if job_ids is not None and getattr(run, "job_id", None) not in job_ids:
        msg = f"run {run_id} is not a run of this bundle's jobs"
        raise ValidationError(msg)
    state = getattr(run, "state", None)
    result = _word(getattr(state, "result_state", None))
    life = _word(getattr(state, "life_cycle_state", None))
    status = "failed" if _failed(state) else "succeeded" if result == "SUCCESS" else (life or "unknown").lower()
    members = list(getattr(run, "tasks", None) or [])
    if not members:  # a task run id: the run is its own task
        key = str(getattr(getattr(run, "task", None), "task_key", "") or getattr(run, "run_name", "") or run_id)
        members = [run] if _failed(state) else []
        keys = {id(run): key}
    else:
        members = [t for t in _latest_attempts(members) if _failed(getattr(t, "state", None))]
        keys = {id(t): str(getattr(t, "task_key", "") or getattr(t, "run_id", "")) for t in members}
    tasks: list[TaskDiagnosis] = []
    for task in members:
        task_state = getattr(task, "state", None)
        task_id = getattr(task, "run_id", None)
        error, trace, logs = _output(workspace, task_id, quote_errors=quote_errors)
        message = error or clean_text(str(getattr(task_state, "state_message", "") or ""), 500)
        tasks.append(TaskDiagnosis(keys[id(task)], task_id, _word(getattr(task_state, "result_state", None)),
                                   message, trace, logs))  # fmt: skip
    return RunDiagnosis(
        run_id=run_id,
        job_id=getattr(run, "job_id", None),
        state=status,
        message=clean_text(str(getattr(state, "state_message", "") or ""), 500),
        url=str(getattr(run, "run_page_url", "") or ""),
        tasks=tuple(tasks),
    )


__all__ = [
    "TAIL_LINES",
    "RunDiagnosis",
    "TaskDiagnosis",
    "clean_text",
    "diagnose_run",
    "relativize_paths",
    "strip_ansi",
    "tail",
]
