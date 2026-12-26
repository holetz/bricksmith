"""The ``genie`` panel (ai): Genie spaces, their conversations and a triage of wrong or unanswered messages.

The screen lists the spaces and, for one space, the messages of its conversations (with the user's feedback and any
failure). A person triages a message into one class of a closed set with a decision: ``fix`` captures a spec through
the work source, ``backlog`` keeps it waiting, ``discard`` closes it. A triage may carry the corrected SQL and one
proposed instruction line, which ``bundle genie-propose`` turns into proposed changes to the agent declaration. Every
triage is appended to a local JSON Lines file in the user's state directory (never rewritten, never in the repository).
In a Databricks App each caller reads Genie with their own token, and a row's texts show only to who recorded it.
The optional ``suggest`` write asks a ``bricksmith.ai`` provider to propose a class; nothing is sent to a provider until
a person asks, and the person still confirms.

Optional ``[portal.genie]``: ``triage_path`` (the log file), ``provider`` (an ``[ai]`` provider name) and ``limit``
(conversations listed per space).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.app.guards import Refused
from bricksmith.errors import BricksmithError, ConfigError
from bricksmith.portal.config import wrong_profile
from bricksmith.portal.genie.api import DEFAULT_LIMIT, MAX_LIMIT, GenieApi, SdkGenie
from bricksmith.portal.genie.triage import (
    CLASSES,
    DECISIONS,
    FILE_NAME,
    TriageStore,
    latest_rows,
    make_row,
    parse_class,
    without_text,
)
from bricksmith.portal.panel import NOT_READ, Action, InboxItem, Link, Panel, Partial, Summary, WrongSetting
from bricksmith.portal.reasons import provider_reason
from bricksmith.portal.work.forms import Forms
from bricksmith.portal.work.source import WorkRefusedError, WorkUnknownError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read
    from bricksmith.portal.work.models import WriteResult

TABLE = "genie"
_KEYS = ("triage_path", "provider", "limit")
MAX_TEXT = 8000
SUGGEST_SYSTEM = (
    "You triage a wrong or unanswered answer of a Databricks Genie space. Reply with exactly one of these class "
    "words and nothing else: " + ", ".join(CLASSES) + "."
)


class Capture(Protocol):
    """The one write of a work source the panel uses."""

    def capture(self, title: str, problem: str) -> WriteResult:
        """Create a spec holding only a problem."""
        ...


type Suggest = Callable[[PortalContext, str], str]


def settings(ctx: PortalContext) -> dict[str, Any]:
    """Return ``[portal.genie]`` validated; refuse an unknown key or a bad value."""
    table = dict(ctx.config.tables.get(TABLE, {}))
    unknown = sorted(set(table) - set(_KEYS))
    if unknown:
        msg = f"[portal.genie] has unknown keys: {', '.join(unknown)} (known: {', '.join(_KEYS)})"
        raise ConfigError(msg)
    limit = table.get("limit", DEFAULT_LIMIT)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        msg = f"[portal.genie] limit must be an integer from 1 to {MAX_LIMIT}"
        raise ConfigError(msg)
    for key in ("triage_path", "provider"):
        if key in table and not (isinstance(table[key], str) and table[key].strip()):
            msg = f"[portal.genie] {key} must be a non-empty string"
            raise ConfigError(msg)
    if "triage_path" in table and Path(table["triage_path"]).expanduser().is_dir():
        msg = "[portal.genie] triage_path must be a file, and it names a folder"
        raise ConfigError(msg)
    if "provider" in table:
        from bricksmith.ai.config import load_ai_config  # noqa: PLC0415 - kept off the root import

        known = load_ai_config(ctx.project).providers
        if table["provider"] not in known:
            names = ", ".join(sorted(known)) or "none configured"
            msg = f"[portal.genie] provider must name a configured AI provider (configured: {names})"
            raise ConfigError(msg)
    return {**table, "limit": limit}


def triage_store(ctx: PortalContext) -> TriageStore:
    """Return the project's triage log: ``[portal.genie] triage_path``, else the user's state directory."""
    path = settings(ctx).get("triage_path")
    if path:
        return TriageStore(Path(str(path)).expanduser())
    from bricksmith.portal.assistant import state_dir  # noqa: PLC0415 - loaded where used

    return TriageStore(state_dir(ctx.project, "") / FILE_NAME)


def _log_name(ctx: PortalContext) -> str:
    """Say which file the triage log is, by its setting or its file name: a configured path is not repeated."""
    if settings(ctx).get("triage_path"):
        return "the file that [portal.genie] triage_path names"
    return f"{FILE_NAME} in this project's state folder"


def _lines(ctx: PortalContext, unread: int) -> str:
    """Say how many lines of the triage log could not be read."""
    return f"{unread} line{'' if unread == 1 else 's'} of the triage log ({_log_name(ctx)}) could not be read"


def _backlog(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the rows whose latest triage is ``backlog``, oldest first."""
    found = latest_rows(rows).values()
    return sorted((r for r in found if r["decision"] == "backlog"), key=lambda r: str(r.get("at")))


def _shown(ctx: PortalContext, row: dict[str, Any]) -> dict[str, Any]:
    """Return ``row`` as the caller may see it: in a Databricks App the texts are only for who recorded them.

    Everyone in the App reads one log, and a text may quote a space that the caller cannot open. Only an App request has
    a token. A row with no author, or one this code cannot match, is another person's.
    """
    if ctx.token is None or (ctx.identity and row.get("by") == ctx.identity):
        return row
    return without_text(row)


def _title(row: Mapping[str, Any]) -> str:
    """Return the inbox title of a row as :func:`_shown` gives it."""
    if row.get("hidden"):
        return f"Genie {row.get('class')}: message {row['message']} (text hidden: another person recorded it)"
    return f"Genie {row.get('class')}: {row.get('question') or row['message']}"


def _text(body: Mapping[str, Any], name: str, *, required: bool = True, limit: int = MAX_TEXT) -> str:
    value = body.get(name)
    text = value.strip() if isinstance(value, str) else ""
    if required and not text:
        raise Refused(422, f"{name} is required")
    if len(text) > limit:
        raise Refused(422, f"{name} is longer than {limit} characters")
    return text


def _query(query: Mapping[str, str], name: str) -> str:
    value = query.get(name, "").strip()
    if not value:
        raise Refused(422, f"{name} is required")
    return value


def _more(found: object) -> bool:
    """Whether the source holds rows a listing does not (a plain list is whole)."""
    return bool(getattr(found, "more", False))


class _UnloggedError(WorkUnknownError):
    """A ``fix`` whose spec was captured and whose triage row was not: kept, so the same form captures nothing more."""

    def __init__(self, spec: str) -> None:
        """Say what was written and what was not; the log's path is not repeated."""
        text = (
            f"Spec #{spec} was captured, but the triage log could not be written, so this triage is not recorded. "
            "Sending this form again writes nothing; a changed one with the decision fix captures another spec."
        )
        WorkRefusedError.__init__(self, "work-triage-unlogged", text, 500)


class Genie(Panel):
    """Genie spaces of the workspace with message triage."""

    id = "genie"
    title = "Genie"
    section = "ai"
    order = 10
    icon = "sparkles"
    links = (Link("", "Genie spaces", "sparkles"), Link("conversations", "Conversations", "chat"))
    screen = Path(__file__).parent.parent / "static" / "screens" / "genie.js"
    source = "Databricks Genie API (spaces, conversations) and a local triage log"
    cli = "databricks genie list-spaces --profile <profile>"

    def __init__(
        self,
        api: GenieApi | None = None,
        work: Capture | None = None,
        suggest: Suggest | None = None,
    ) -> None:
        """Use the given seams (tests); each default is built on first use."""
        self._api, self._work, self._suggest = api, work, suggest
        #: The profile's client alone: one built from a caller's token is never kept.
        self._of_profile: GenieApi | None = None
        self._lock = threading.Lock()
        self._forms = Forms()

    # -- plumbing -----------------------------------------------------------------------

    def available(self, ctx: PortalContext) -> str | None:
        """Return why Genie cannot be read: a wrong setting, else no explicit profile and no caller token.

        The summary reads the local log alone, so a wrong profile is said here.
        """
        try:
            settings(ctx)
        except ConfigError as error:
            return WrongSetting(error)
        if self._api is not None or ctx.token:
            return None
        if ctx.config.profile:
            return wrong_profile(ctx.config)
        return "Genie needs an explicit Databricks profile: set [portal] profile or pass --profile"

    def api(self, ctx: PortalContext) -> GenieApi:
        """Return the Genie API: over the caller's own token for this request alone, else the profile's, built once."""
        if self._api is not None:
            return self._api
        if ctx.token:  # kept, it would answer the next person with this one's access
            return SdkGenie.connect(None, ctx.token)
        with self._lock:
            if self._of_profile is None:
                self._of_profile = SdkGenie.connect(ctx.config.profile)
            return self._of_profile

    def work(self, ctx: PortalContext) -> Capture:
        """Return the work source of the project (opened once)."""
        if self._work is None:
            from bricksmith.portal.work.factory import open_work_source  # noqa: PLC0415 - loaded where used

            self._work = open_work_source(ctx.project)
        return self._work

    # -- summary and inbox --------------------------------------------------------------

    def summary(self, ctx: PortalContext) -> Summary:
        """Read the local log only: attention while triaged messages wait in the backlog.

        With a line that could not be read the counts are floors, a floor of none is left out and nothing is ``ok``.
        """
        rows, unread = triage_store(ctx).read()
        triaged, backlog = len(latest_rows(rows)), len(_backlog(rows))
        if not unread:
            text = f"{triaged} triaged · {backlog} in the backlog"
            return Summary("attention" if backlog else "ok", backlog, text, self.source)
        counts = [f"at least {n} {word}" for n, word in ((triaged, "triaged"), (backlog, "in the backlog")) if n]
        text = " · ".join([*counts, _lines(ctx, unread)])
        return Summary("attention" if backlog else "unknown", backlog, text, self.source, partial=True)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """List the backlog, each opening the Genie screen; lines that could not be read are one notice."""
        rows, unread = triage_store(ctx).read()
        items = [
            InboxItem(
                self.id,
                f"{r['space']}-{r['message']}",
                _title(_shown(ctx, r)),
                href="#/genie/conversations",
                since=str(r.get("at", "")),
                kind="backlog",
            )
            for r in _backlog(rows)
        ]
        if unread:
            title = f"Genie: {unread} triage log line{'' if unread == 1 else 's'} not read"
            items.append(InboxItem(self.id, "unread:triage", title, "unknown", "#/genie", kind=NOT_READ))
        return items

    # -- reads --------------------------------------------------------------------------

    def reads(self) -> Mapping[str, Read]:
        """Return the spaces, conversations, messages, the triage log and the closed sets."""
        return {
            "spaces": self.spaces,
            "conversations": self.conversations,
            "messages": self.messages,
            "triage": self.triage,
            "classes": self.classes,
        }

    def classes(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:  # noqa: ARG002
        """Return the classes with their meaning, and the decisions; in a Databricks App ``fix`` is not one."""
        from bricksmith.portal.work.refusals import writes_off  # noqa: PLC0415 - loaded where used

        if off := writes_off(ctx):  # "fix" captures a spec; the other decisions only write the triage log
            return {"classes": CLASSES, "decisions": [d for d in DECISIONS if d != "fix"], "writes_off": off}
        return {"classes": CLASSES, "decisions": list(DECISIONS)}

    def spaces(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:  # noqa: ARG002
        """Return the workspace's spaces; ``more`` when the listing holds others."""
        found = self.api(ctx).spaces()
        return {"spaces": [s.payload() for s in found], "more": _more(found)}

    def conversations(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return a space's recent conversations (``space``)."""
        found = self.api(ctx).conversations(_query(query, "space"), settings(ctx)["limit"])
        return {"conversations": [c.payload() for c in found], "more": _more(found)}

    def messages(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return a conversation's messages (``space``, ``conversation``), each with its latest triage."""
        space, conversation = _query(query, "space"), _query(query, "conversation")
        latest = triage_store(ctx).latest()
        rows = []
        found = self.api(ctx).messages(space, conversation)
        for message in found:
            triage = latest.get((space, message.id))
            needs = (message.failed or message.rating == "negative") and triage is None
            shown = None if triage is None else _shown(ctx, triage)
            rows.append({**message.payload(), "triage": shown, "needs_triage": needs})
        return {"messages": rows, "more": _more(found)}

    def triage(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:  # noqa: ARG002
        """Return every triage row, newest first, each as the caller may see it (:func:`_shown`).

        With lines that could not be read the answer also says how many (``unread``) and which file (``log``).
        """
        rows, unread = triage_store(ctx).read()
        shown = [_shown(ctx, row) for row in reversed(rows)]
        return Partial(rows=shown, unread=unread, log=_log_name(ctx)) if unread else {"rows": shown}

    # -- writes -------------------------------------------------------------------------

    def writes(self) -> Mapping[str, Action]:
        """Triage and suggest need an operator; a triage sent twice is written once."""
        return {"triage": Action(self._forms.keyed("triage", self.record)), "suggest": Action(self.propose)}

    def record(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Append one triage row; ``fix`` first captures a spec and stores its id in the row."""
        fields = {
            "space": _text(body, "space", limit=200),
            "conversation": _text(body, "conversation", limit=200),
            "message": _text(body, "message", limit=200),
            "note": _text(body, "note", required=False, limit=2000),
            "question": _text(body, "question", required=False, limit=2000),
            "sql": _text(body, "sql", required=False, limit=2000),
            "instruction": _text(body, "instruction", required=False, limit=2000),
        }
        cls, decision = _text(body, "class", limit=80), _text(body, "decision", limit=20)
        try:
            make_row(**fields, cls=cls, decision=decision, spec="", by=ctx.identity or "local")
        except ValueError as error:
            raise Refused(422, str(error)) from None
        spec = self._capture(ctx, fields, cls) if decision == "fix" else ""
        row = make_row(**fields, cls=cls, decision=decision, spec=spec, by=ctx.identity or "local")
        try:
            triage_store(ctx).append(row)
        except (OSError, ValueError):
            if not spec:
                raise
            from bricksmith.portal.work.refusals import refuse_write  # noqa: PLC0415 - loaded where used

            refuse_write(_UnloggedError(spec))
        return {"ok": True, "row": row}

    def _capture(self, ctx: PortalContext, fields: Mapping[str, str], cls: str) -> str:
        """Capture the spec a ``fix`` asks for through the work source; a refusal stops the triage."""
        from bricksmith.portal.work.refusals import refuse_in_app, refuse_write  # noqa: PLC0415 - loaded where used

        refuse_in_app(ctx)
        if ctx.extras.get("read_only") or ctx.role == "viewer":
            raise Refused(403, "writes are unavailable here")
        question = " ".join((fields["question"] or fields["message"]).split())
        title = f"Genie fix: {question[:120]}"
        problem = (
            f"A Genie answer in space {fields['space']} (message {fields['message']}) needs a fix.\n\n"
            f"Class: {cls} — {CLASSES[cls]}.\n\nQuestion: {question}\n\n{fields['note']}".strip()
        )
        if fields["sql"]:
            problem += f"\n\nCorrected SQL:\n{fields['sql']}"
        try:
            done = self.work(ctx).capture(title, problem)
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return str(done.spec_id or "")

    def propose(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Ask the configured provider for a class; the answer is a proposal, never saved.

        A provider that failed or cannot start is told in fixed words. The other errors name the key of a wrong
        setting or the package that is missing.
        """
        from bricksmith.ai.base import AIError, AISettingError  # noqa: PLC0415 - kept off the root import

        parts = {name: _text(body, name, required=name == "question", limit=MAX_TEXT)
                 for name in ("question", "answer", "sql", "error")}  # fmt: skip
        text = "\n\n".join(f"{name.capitalize()}:\n{value}" for name, value in parts.items() if value)
        try:
            answer = (self._suggest or self._default_suggest)(ctx, text)
        except (AIError, AISettingError) as error:
            raise Refused(503, provider_reason(error)) from None
        except BricksmithError as error:
            raise Refused(503, error.message) from None
        return {"class": parse_class(answer), "raw": answer[:300]}

    def _default_suggest(self, ctx: PortalContext, text: str) -> str:
        from bricksmith.ai.base import Message  # noqa: PLC0415 - kept off the root import
        from bricksmith.ai.config import load_ai_config, make_provider  # noqa: PLC0415

        config = load_ai_config(ctx.project).select(settings(ctx).get("provider"))
        provider = make_provider(config, profile=None if "profile" in config.settings else ctx.config.profile)
        messages = [Message("system", SUGGEST_SYSTEM), Message("user", text)]
        return provider.complete(messages, max_tokens=32).text


PANEL = Genie()
