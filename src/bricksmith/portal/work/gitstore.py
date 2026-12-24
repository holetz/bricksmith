"""`GitStoreSource`: a read-only fallback over the store branch when no launcher exists."""

from __future__ import annotations

import re
import subprocess
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, NoReturn

from bricksmith.portal.work.health import day
from bricksmith.portal.work.models import (
    ActivityEvent,
    Deliveries,
    Epic,
    EpicMember,
    Progress,
    Schedule,
    SpecDetail,
    SpecSummary,
    Task,
    WriteResult,
    as_str,
    complexity_of,
    counts_in,
    first_person,
    tags_of,
    waiting_in,
)
from bricksmith.portal.work.source import WorkError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.portal.work.models import WaitingItem

DEFINITION_SECTIONS = (
    "Problem",
    "Proposal",
    "Out of Scope",
    "Impact",
    "Validation",
    "Design",
    "Alternatives Considered",
    "Open Decisions",
    "Risks",
    "Tasks",
)
#: Frontmatter keys that describe the spec rather than record an event; they stay out of `record_values`.
_PLAIN_KEYS = frozenset({"title", "date", "verification", "tags", "owner", "assignees", "epic", "workItemType"})
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.DOTALL)
_HEADING = re.compile(r"^## (.+?)\s*$")
_GROUP = re.compile(r"^###\s+(\d+)\.\s*(.*?)\s*$")
_CHECKBOX = re.compile(r"^- \[([ xX!])\]\s+(.*)$")
_COMMIT = re.compile(r"^\s+commit:\s*([0-9a-fA-F]{7,64})\s*$")
_MEMBER = re.compile(r"^(?P<label>S\d+)\s+(?P<title>.*?)(?P<meta>(?:\s+—\s+(?:spec|after):\s*[^—]+)*)\s*$")
_SPEC_REF = re.compile(r"spec:\s*#?(\d+)")
_AFTER = re.compile(r"after:\s*([^—]+)")
#: The box of a task or a member as a word.
_BOX = {" ": "open", "!": "blocked", "x": "done", "X": "done"}
#: Why the store branch answers no deliveries: the launcher records and lists them.
NO_DELIVERIES = "deliveries are not read without the launcher"
#: Why the store branch answers no schedule: the launcher derives it.
NO_DATES = "dates are not read without the launcher"


def _scalar(text: str) -> Any:  # noqa: ANN401, PLR0911 - a YAML-subset scalar is any of str, int, bool, None
    text = text.strip()
    if text in {"", "null", "~"}:
        return None
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":  # noqa: PLR2004
        return text[1:-1]
    if text in {"true", "false"}:
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text.startswith("{") and text.endswith("}"):
        pairs = (part.split(":", 1) for part in text[1:-1].split(",") if ":" in part)
        return {k.strip(): _scalar(v) for k, v in pairs}
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(p) for p in text[1:-1].split(",") if p.strip()]
    return text


def _age(created: object) -> int | None:
    """Return the days since the day ``created``, or ``None`` when it is not a date."""
    found = day(str(created or ""))
    return max((datetime.now(UTC).date() - date.fromisoformat(found)).days, 0) if found else None


def parse_frontmatter(block: str) -> dict[str, Any]:
    """Parse the YAML subset the store writes: scalars, flow maps, simple lists, one-level blocks."""
    data: dict[str, Any] = {}
    key: str | None = None
    for raw in block.split("\n"):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] not in " \t":
            name, _, rest = raw.partition(":")
            key = name.strip()
            data[key] = _scalar(rest)
            continue
        if key is None:
            continue
        item = raw.strip()
        if item.startswith("- "):
            if not isinstance(data[key], list):
                data[key] = []
            data[key].append(_scalar(item[2:]))
        elif ":" in item:
            if not isinstance(data[key], dict):
                data[key] = {}
            sub, _, rest = item.partition(":")
            data[key][sub.strip()] = _scalar(rest)
    return data


def split_sections(body: str) -> dict[str, str]:
    """Map each `## Heading` of a spec body to its text."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in body.split("\n"):
        match = _HEADING.match(line)
        if match:
            current = sections.setdefault(match.group(1), [])
        elif current is not None:
            current.append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def _filled(text: str) -> bool:
    """Tell whether a section has text beyond HTML guidance comments."""
    return bool(_COMMENT.sub("", text).strip())


class GitStoreSource:
    """Reads `specs/<id>.md` and `specs/archive/<id>.md` from the store branch with plain git."""

    #: What a screen says beside team and owner: only the written ones are read.
    people_unread = "Team and owner are the ones written on each epic. One that the launcher derives is not read."

    def __init__(self, root: Path | str, *, branch: str = "quenching", timeout: float = 30.0) -> None:
        """Bind a repository root and the store branch to read."""
        self.root = str(root)
        self.branch = branch
        self.timeout = timeout

    # -- git plumbing -------------------------------------------------------------------

    def _git(self, *args: str) -> str:
        try:
            done = subprocess.run(  # noqa: S603
                ["git", "-C", self.root, *args],  # noqa: S607 - fixed git argv, no shell
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            msg = f"git exceeded {self.timeout}s"
            msg_0 = "work-timeout"
            raise WorkError(msg_0, msg) from exc
        except OSError as exc:
            msg_0 = "work-git-failed"
            raise WorkError(msg_0, str(exc)) from exc
        if done.returncode != 0:
            msg_0 = "work-store-unreadable"
            raise WorkError(msg_0, done.stderr.strip()[:200])
        return done.stdout

    def _ref(self) -> str:
        for candidate in (self.branch, f"origin/{self.branch}"):
            try:
                self._git("rev-parse", "--verify", "--quiet", candidate)
            except WorkError:
                continue
            return candidate
        msg = f"no store branch {self.branch!r}"
        msg_0 = "work-store-missing"
        raise WorkError(msg_0, msg)

    def _files(self) -> dict[str, str]:
        """Map spec id to its path on the store branch."""
        ref = self._ref()
        out: dict[str, str] = {}
        for folder in ("specs", "specs/archive"):
            listing = self._git("ls-tree", "--name-only", ref, f"{folder}/")  # empty for a folder that is not there
            for path in listing.split("\n"):
                match = re.fullmatch(rf"{re.escape(folder)}/(\d+)\.md", path.strip())
                if match:
                    out[match.group(1)] = path.strip()
        return out

    def _load(self, path: str) -> tuple[dict[str, Any], str]:
        text = self._git("cat-file", "blob", f"{self._ref()}:{path}")
        match = _FRONTMATTER.match(text.replace("\r\n", "\n"))
        if not match:
            return {}, text
        return parse_frontmatter(match.group(1)), match.group(2)

    # -- derivation ---------------------------------------------------------------------

    @staticmethod
    def _tasks(sections: dict[str, str]) -> tuple[Task, ...]:
        found = []
        for line in sections.get("Tasks", "").split("\n"):
            match = _CHECKBOX.match(line)
            if match:
                box = _BOX[match.group(1)]
                found.append(Task(checked=box == "done", text=match.group(2).strip(), blocked=box == "blocked"))
            elif found and (commit := _COMMIT.match(line)):
                found[-1] = replace(found[-1], commit=commit.group(1))
        return tuple(found)

    @staticmethod
    def _stage(front: dict[str, Any], sections: dict[str, str], tasks: tuple[Task, ...], *, archived: bool) -> str:
        if archived:
            return "archive"
        if any(t.blocked and not _MEMBER.match(t.text) for t in tasks):
            return "blocked"  # a member's box speaks of the member, not of the epic
        if front.get("approved"):
            return "built" if tasks and all(t.checked for t in tasks) else "approved"
        if all(_filled(sections.get(h, "")) for h in DEFINITION_SECTIONS):
            return "ready"
        if _filled(sections.get("Problem", "")) and len([h for h in sections if _filled(sections[h])]) <= 1:
            return "captured"
        return "designed"

    def _summary(self, spec_id: str, path: str) -> tuple[SpecSummary, dict[str, str], tuple[Task, ...], dict[str, Any]]:
        front, body = self._load(path)
        sections = split_sections(body)
        tasks = self._tasks(sections)
        records = tuple(f"spec:{k}" for k in ("approved", "branch", "pr", "outcome") if front.get(k))
        epic = front.get("epic")
        raw_priority = front.get("priority")
        level = raw_priority.get("level") if isinstance(raw_priority, dict) else None
        counted = counts_in(tasks)
        summary = SpecSummary(
            id=spec_id,
            title=str(front.get("title") or spec_id),
            phase="archive" if path.startswith("specs/archive/") else "plans",
            stage=self._stage(front, sections, tasks, archived=path.startswith("specs/archive/")),
            stage_derived=True,
            epic=None if epic is None else str(epic),
            is_epic="epic" in (front.get("workItemType"), front.get("level")) or bool(self._members(sections)),
            records=records,
            rank=level if isinstance(level, int) else None,
            complexity=complexity_of(front),
            assignee=first_person(front),
            tags=tags_of(front),
            owner=as_str(front.get("owner")),
            team=as_str(front.get("team")),
            target=as_str(front.get("target")),
            age_days=_age(front.get("date")),
            checked=counted["checked"],
            total=counted["total"],
            blocked=counted["blocked"],
        )
        return summary, sections, tasks, front

    @staticmethod
    def _members(sections: dict[str, str]) -> list[EpicMember]:
        members: list[EpicMember] = []
        group: int | None = None
        for line in sections.get("Tasks", "").split("\n"):
            heading = _GROUP.match(line)
            if heading:
                group = int(heading.group(1))
                continue
            box = _CHECKBOX.match(line)
            if not box:
                continue
            item = _MEMBER.match(box.group(2).strip())
            if not item:
                continue
            meta = item.group("meta")
            ref = _SPEC_REF.search(meta)
            after = _AFTER.search(meta)
            members.append(
                EpicMember(
                    label=item.group("label"),
                    title=item.group("title").strip(),
                    spec=ref.group(1) if ref else None,
                    group=group,
                    status=_BOX[box.group(1)],
                    after=tuple(a.strip() for a in after.group(1).split(",") if a.strip()) if after else (),
                )
            )
        return members

    # -- reads --------------------------------------------------------------------------

    def specs(self) -> list[SpecSummary]:
        """List every spec on the store branch; stages are derived best-effort."""
        files = self._files()
        return [self._summary(i, files[i])[0] for i in sorted(files, key=int)]

    def spec(self, spec_id: str) -> SpecDetail:
        """Read one spec; `ready` reflects the ten definition sections."""
        path = self._files().get(str(spec_id))
        if path is None:
            msg = f"no spec {spec_id}"
            msg_0 = "sp-not-found"
            raise WorkError(msg_0, msg)
        summary, sections, tasks, front = self._summary(str(spec_id), path)
        missing = tuple(h for h in DEFINITION_SECTIONS if not _filled(sections.get(h, "")))
        return SpecDetail(
            summary=summary,
            sections={h: "filled" if _filled(t) else "empty" for h, t in sections.items()},
            tasks=tasks,
            ready=not missing,
            missing=missing,
            approved=bool(front.get("approved")),
            bodies={h: _COMMENT.sub("", t).strip() for h, t in sections.items() if _filled(t)},
            record_values={k: v for k, v in front.items() if v not in (None, "", [], {}) and k not in _PLAIN_KEYS},
        )

    def epics(self) -> list[SpecSummary]:
        """List the specs that carry epic membership."""
        return [s for s in self.specs() if s.is_epic]

    def epic(self, spec_id: str) -> Epic:
        """Read an epic's members from its `## Tasks` items and `### N.` groups."""
        path = self._files().get(str(spec_id))
        if path is None:
            msg = f"no spec {spec_id}"
            msg_0 = "sp-not-found"
            raise WorkError(msg_0, msg)
        summary, sections, _tasks, _front = self._summary(str(spec_id), path)
        members = self._members(sections)
        if not members:
            msg = f"spec {spec_id} lists no members"
            msg_0 = "work-not-epic"
            raise WorkError(msg_0, msg)
        files = self._files()
        stages: dict[str, str | None] = {}
        of: dict[str, dict[str, Any]] = {}
        dropped: set[str] = set()
        for ref in {m.spec for m in members if m.spec and m.spec in files}:
            found, _sections, _tasks, front = self._summary(ref, files[ref])
            stages[ref] = found.stage
            open_ = found.phase != "archive"
            of[ref] = {"checked": found.checked, "total": found.total, "age_days": found.age_days if open_ else None}
            # The launcher's rule: delivered says `done`, or nothing beside a `merge` record.
            outcome = str(front.get("outcome") or "")
            if found.phase == "archive" and not (outcome == "done" or (not outcome and front.get("merge"))):
                dropped.add(ref)
        # A listed spec the store does not hold, or one given up, is not read from the composite's box.
        fixed = {m.label: "dropped" for m in members if m.spec in dropped}
        fixed |= {m.label: "missing" for m in members if m.spec and m.spec not in files}
        done = {
            m.label
            for m in members
            if m.label not in fixed and (m.status == "done" or (m.spec and stages.get(m.spec) == "archive"))
        }
        resolved = tuple(
            EpicMember(
                label=m.label,
                title=m.title,
                spec=m.spec,
                group=m.group,
                status=fixed.get(m.label)
                or ("done" if m.label in done else "blocked" if stages.get(m.spec or "") == "blocked" else m.status),
                after=m.after,
                waiting_on=tuple(a for a in m.after if a not in done),
                stage=stages.get(m.spec) if m.spec else None,
                **(of.get(m.spec or "") or {}),
            )
            for m in members
        )
        groups = tuple(
            sorted({f"{m.group}" for m in members if m.group is not None}, key=int),
        )
        return Epic(
            summary=summary,
            groups=groups,
            members=resolved,
            progress=Progress(
                done=len(done),
                total=len(resolved),
                blocked=sum(1 for m in resolved if m.status == "blocked"),
                ready=sum(
                    1
                    for m in resolved
                    if m.status not in ("done", "blocked", "dropped", "missing") and not m.waiting_on
                ),
            ),
        )

    def tasks_of(self, spec_ids: Sequence[str]) -> dict[str, Mapping[str, int] | None]:
        """Count the boxes of each spec the store holds."""
        files = self._files()
        return {i: counts_in(self._summary(i, files[i])[2]) if i in files else None for i in spec_ids}

    def schedule(self) -> Schedule:
        """Return no dates and say so: the launcher derives the schedule, and this source cannot."""
        return Schedule(unread=NO_DATES)

    def waiting(self) -> list[WaitingItem]:
        """List the specs ready and not approved, and those with a blocked task."""
        return waiting_in(self.specs())

    def activity(self) -> list[ActivityEvent]:
        """Read the store branch's commit log as events."""
        ref = self._ref()
        log = self._git("log", "-n", "50", "--format=%H%x09%cI%x09%s", ref, "--", "specs/")
        events = []
        for line in log.strip().split("\n"):
            parts = line.split("\t", 2)
            if len(parts) == 3:  # noqa: PLR2004
                spec = re.search(r"(\d+)", parts[2])
                events.append(
                    ActivityEvent(id=parts[0], at=parts[1], kind="commit", spec=spec.group(1) if spec else "")
                )
        return events

    def deliveries(self, since: str) -> Deliveries:  # noqa: ARG002 - the protocol's argument
        """Return none and say so: the store branch does not say which specs were closed as done, or when."""
        return Deliveries(unread=NO_DELIVERIES)

    # -- writes: always refused ---------------------------------------------------------

    @staticmethod
    def _refuse(*_args: object) -> NoReturn:
        msg = "the git-store fallback never writes; use the quenching launcher"
        msg_0 = "work-read-only"
        raise WorkError(msg_0, msg)

    def capture(self, title: str, problem: str) -> WriteResult:
        """Refuse: the fallback is read-only."""
        self._refuse(title, problem)

    def approve(self, spec_id: str) -> WriteResult:
        """Refuse: the fallback is read-only."""
        self._refuse(spec_id)

    def rank(self, spec_id: str, *, before: str | None = None, after: str | None = None) -> WriteResult:
        """Refuse: the fallback is read-only."""
        self._refuse(spec_id, before, after)

    def note(self, spec_id: str, text: str) -> WriteResult:
        """Refuse: the fallback is read-only."""
        self._refuse(spec_id, text)
