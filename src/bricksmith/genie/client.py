"""Genie Chat and Agent mode client: ask an agent, follow up, stream the steps and read the report with its citations.

:class:`GenieClient` speaks to the public Genie REST paths through a :class:`GenieTransport`. Chat mode starts or
continues a conversation and polls its message until a terminal status; Agent mode posts a question to
``/api/2.0/genie/agents/{id}/responses`` and parses the Server-Sent Events into :class:`AgentEvent` values, which
:func:`assemble` turns into one :class:`AgentReport`. Every request carries the declared :class:`CallerIdentity` as a
User-Agent extra, so audit logs can attribute each call to its caller type and label.

Nothing here imports the Databricks SDK at module load: :func:`connect` builds the SDK transport, and tests pass fakes.
"""

from __future__ import annotations

import codecs
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol
from urllib.parse import parse_qs, urlsplit

from bricksmith.errors import ConfigError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

#: Who calls Genie: an end user's forwarded token, an app or job service principal, or an agent harness.
KINDS: Final = ("user", "service_principal", "agent_tool")
CHAT_TERMINAL: Final = frozenset({"COMPLETED", "FAILED", "CANCELLED", "QUERY_RESULT_EXPIRED"})
AGENT_TERMINAL: Final = {"response.completed": "completed", "response.incomplete": "incomplete",
                         "response.failed": "failed"}  # fmt: skip
TIMEOUT: Final = "TIMEOUT"
DEFAULT_TIMEOUT: Final = 600.0
DEFAULT_POLL: Final = 2.0
_LABEL = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CITATION = re.compile(r"\[(\d+)\]\((https?://[^)\s]+)\)")
#: Bytes read from the SDK's streaming response at a time.
STREAM_CHUNK: Final = 1024


def _get(item: object, name: str, default: Any = None) -> Any:  # noqa: ANN401 - JSON values of any shape
    value = item.get(name, default) if isinstance(item, dict) else default
    return default if value is None else value


def _segment(value: str, what: str) -> str:
    """Return ``value`` when it is safe as one URL path segment, else raise."""
    if not _ID.match(value):
        msg = f"{what} must be letters, digits, '-' or '_' (at most 64), got {value!r}"
        raise ValidationError(msg)
    return value


@dataclass(frozen=True)
class CallerIdentity:
    """The declared caller of every request: its kind and a short label (never an e-mail or free text)."""

    kind: str
    label: str

    def __post_init__(self) -> None:
        """Refuse an unknown kind or a label that is not a plain name."""
        if self.kind not in KINDS:
            msg = f"caller kind must be one of {', '.join(KINDS)}, got {self.kind!r}"
            raise ValidationError(msg)
        if not _LABEL.match(self.label):
            msg = f"caller label must be letters, digits, '.', '-' or '_' (at most 64), got {self.label!r}"
            raise ValidationError(msg)

    def user_agent(self) -> str:
        """Return the User-Agent extra every request carries."""
        return f"bricksmith-genie caller/{self.kind} label/{self.label}"

    def to_dict(self) -> dict[str, str]:
        """Return the JSON shape."""
        return {"kind": self.kind, "label": self.label}


class GenieTransport(Protocol):
    """The authenticated HTTP calls the client makes; paths start with ``/api/``."""

    def request(
        self, method: str, path: str, *, headers: Mapping[str, str], query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:  # fmt: skip
        """Send one JSON request and return the decoded JSON body."""
        ...

    def stream(self, method: str, path: str, *, headers: Mapping[str, str], body: Mapping[str, Any]) -> Iterable[bytes]:
        """Send one request and yield the response body in chunks, as they arrive."""
        ...


# -- chat mode -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class QueryAttachment:
    """A query Genie wrote for a chat answer: its attachment id, SQL, description and executed statement."""

    attachment_id: str
    sql: str
    description: str = ""
    statement_id: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the JSON shape."""
        return {"attachment_id": self.attachment_id, "description": self.description, "sql": self.sql,
                "statement_id": self.statement_id}  # fmt: skip


@dataclass(frozen=True)
class ChatStep:
    """One status a chat message passed through while Genie worked on it."""

    conversation_id: str
    message_id: str
    status: str


@dataclass(frozen=True)
class ChatAnswer:
    """The final state of a chat message: status, text, queries and error; pass ``conversation_id`` to follow up."""

    conversation_id: str
    message_id: str
    status: str
    text: str = ""
    queries: tuple[QueryAttachment, ...] = ()
    error: str = ""
    caller: CallerIdentity | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "mode": "chat",
            "caller": None if self.caller is None else self.caller.to_dict(),
            "conversation_id": self.conversation_id,
            "error": self.error,
            "message_id": self.message_id,
            "queries": [q.to_dict() for q in self.queries],
            "status": self.status,
            "text": self.text,
        }


def _chat_answer(message: Mapping[str, Any], caller: CallerIdentity) -> ChatAnswer:
    texts: list[str] = []
    queries: list[QueryAttachment] = []
    for attachment in _get(message, "attachments", []):
        text = _get(_get(attachment, "text", {}), "content", "")
        if text:
            texts.append(str(text))
        query = _get(attachment, "query")
        if isinstance(query, dict):
            queries.append(
                QueryAttachment(
                    attachment_id=str(_get(attachment, "attachment_id", "")),
                    sql=str(_get(query, "query", "")),
                    description=str(_get(query, "description", "")),
                    statement_id=str(_get(query, "statement_id", "")),
                )
            )
    error = _get(message, "error", {})
    return ChatAnswer(
        conversation_id=str(_get(message, "conversation_id", "")),
        message_id=str(_get(message, "message_id", "") or _get(message, "id", "")),
        status=str(_get(message, "status", "")),
        text="\n\n".join(texts),
        queries=tuple(queries),
        error=str(_get(error, "error", "")) if isinstance(error, dict) else str(error),
        caller=caller,
    )


# -- agent mode ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentEvent:
    """One Server-Sent Event of an Agent mode response: its type, sequence number and decoded data."""

    type: str
    sequence: int | None
    data: Mapping[str, Any]


@dataclass(frozen=True)
class Citation:
    """An inline ``[N](url)`` citation of the report; ``attachment_id`` is the cited query (``gra_focus``)."""

    number: int
    url: str
    attachment_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {"attachment_id": self.attachment_id, "number": self.number, "url": self.url}


@dataclass(frozen=True)
class AgentStep:
    """One step of the agent's work: ``reasoning`` text, an ``sql`` statement it ran or an ``sql_result``."""

    kind: str
    text: str = ""
    sql: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the JSON shape."""
        return {"kind": self.kind, "sql": self.sql, "text": self.text}


@dataclass(frozen=True)
class AgentReport:
    """The assembled Agent mode answer: status, report text, citations, steps and error."""

    conversation_id: str
    status: str
    text: str = ""
    citations: tuple[Citation, ...] = ()
    steps: tuple[AgentStep, ...] = ()
    error: str = ""
    caller: CallerIdentity | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "mode": "agent",
            "caller": None if self.caller is None else self.caller.to_dict(),
            "citations": [c.to_dict() for c in self.citations],
            "conversation_id": self.conversation_id,
            "error": self.error,
            "status": self.status,
            "steps": [s.to_dict() for s in self.steps],
            "text": self.text,
        }


def _lines(chunks: Iterable[bytes | str]) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    pending = ""
    for chunk in chunks:
        pending += decoder.decode(chunk) if isinstance(chunk, bytes) else chunk
        # A trailing CR may be the first half of a CRLF split across chunks: hold it until the next chunk.
        held = "\r" if pending.endswith("\r") else ""
        *complete, pending = re.split(r"\r\n|\r|\n", pending[: len(pending) - len(held)])
        pending += held
        yield from complete
    pending += decoder.decode(b"", final=True)
    *complete, pending = re.split(r"\r\n|\r|\n", pending)
    yield from complete
    if pending:
        yield pending


def _event(name: str, data: list[str]) -> AgentEvent | None:
    if not data:
        return None
    try:
        decoded = json.loads("\n".join(data))
    except json.JSONDecodeError:
        decoded = {"raw": "\n".join(data)}
    if not isinstance(decoded, dict):
        decoded = {"raw": decoded}
    sequence = decoded.get("sequence_number")
    return AgentEvent(name or str(decoded.get("type", "")), sequence if isinstance(sequence, int) else None, decoded)


def parse_sse(chunks: Iterable[bytes | str]) -> Iterator[AgentEvent]:
    """Yield the events of a Server-Sent Events body; chunks may split lines anywhere."""
    name = ""
    data: list[str] = []
    for line in _lines(chunks):
        if not line:
            event = _event(name, data)
            if event is not None:
                yield event
            name, data = "", []
            continue
        if line.startswith(":"):
            continue
        key, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if key == "event":
            name = value
        elif key == "data":
            data.append(value)
    event = _event(name, data)
    if event is not None:
        yield event


def citations(text: str) -> tuple[Citation, ...]:
    """Return the report's inline citations in order, one per footnote number."""
    found: dict[int, Citation] = {}
    for match in _CITATION.finditer(text):
        number, url = int(match.group(1)), match.group(2)
        if number not in found:
            focus = parse_qs(urlsplit(url).query).get("gra_focus", [""])[0]
            found[number] = Citation(number, url, focus)
    return tuple(found.values())


def _texts(item: Mapping[str, Any], *kinds: str) -> str:
    return "".join(str(_get(c, "text", "")) for c in _get(item, "content", []) if _get(c, "type", "") in kinds)


def _step(item: Mapping[str, Any]) -> AgentStep | None:
    kind = _get(item, "type", "")
    if kind == "reasoning":
        return AgentStep("reasoning", text=_texts(item, "reasoning_text"))
    if kind == "function_call":
        try:
            arguments = json.loads(str(_get(item, "arguments", "{}")))
        except json.JSONDecodeError:
            arguments = {}
        sql = _get(arguments, "query", "") or _get(arguments, "sql", "")
        return AgentStep("sql", text=str(_get(item, "name", "")), sql=str(sql))
    if kind == "function_call_output":
        return AgentStep("sql_result", text=str(_get(item, "output", "")))
    return None


def _error_text(error: object) -> str:
    if isinstance(error, dict):
        return str(_get(error, "message", "") or _get(error, "code", ""))
    return str(error or "")


def assemble(events: Iterable[AgentEvent], caller: CallerIdentity | None = None) -> AgentReport:
    """Assemble streamed events into one report; the terminal event's response wins over the incremental items.

    A stream that ends without ``response.completed``, ``response.incomplete`` or ``response.failed`` is a ``failed``
    report with that reason, never a silent partial.
    """
    items: dict[str, Mapping[str, Any]] = {}
    conversation = ""
    status = ""
    error = ""
    for event in events:
        response = _get(event.data, "response", {})
        conversation = str(_get(response, "conversation_id", "") or _get(event.data, "conversation_id", "")) or (
            conversation
        )
        item = _get(event.data, "item")
        if isinstance(item, dict):
            items[str(_get(item, "id", len(items)))] = item
        if event.type in AGENT_TERMINAL:
            status = AGENT_TERMINAL[event.type]
            output = _get(response, "output", [])
            if output:
                items = {str(_get(i, "id", n)): i for n, i in enumerate(output) if isinstance(i, dict)}
            error = _error_text(_get(response, "error", ""))
    if not status:
        status, error = "failed", error or "the stream ended before a terminal event"
    report = "\n\n".join(
        text
        for item in items.values()
        if _get(item, "type", "") == "message" and _get(item, "role", "assistant") == "assistant"
        for text in [_texts(item, "output_text", "text")]
        if text
    )
    steps = tuple(step for item in items.values() if (step := _step(item)) is not None)
    return AgentReport(conversation, status, report, citations(report), steps, error, caller)


# -- the SDK transport ---------------------------------------------------------------------------------------------


class SdkTransport:
    """The Databricks SDK's authenticated ``api_client`` behind :class:`GenieTransport`.

    The caller's User-Agent extra is appended to the SDK's own User-Agent, so the platform still sees the SDK.
    """

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Keep a ``WorkspaceClient`` (tests pass a fake)."""
        self.client = client

    def _headers(self, headers: Mapping[str, str]) -> dict[str, str]:
        merged = dict(headers)
        base = str(getattr(getattr(self.client, "config", None), "user_agent", "") or "")
        if base and "User-Agent" in merged:
            merged["User-Agent"] = f"{base} {merged['User-Agent']}"
        return merged

    def request(
        self, method: str, path: str, *, headers: Mapping[str, str], query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:  # fmt: skip
        """Send one JSON request through ``api_client.do``."""
        answer = self.client.api_client.do(
            method, path, query=None if query is None else dict(query), body=None if body is None else dict(body),
            headers=self._headers(headers),
        )  # fmt: skip
        return answer if isinstance(answer, dict) else {}

    def stream(self, method: str, path: str, *, headers: Mapping[str, str], body: Mapping[str, Any]) -> Iterator[bytes]:
        """Send one request with ``raw=True`` and yield its body in chunks; the response is closed at the end."""
        merged = {**self._headers(headers), "Accept": "text/event-stream"}
        answer = self.client.api_client.do(method, path, body=dict(body), headers=merged, raw=True)
        contents = answer["contents"]
        try:
            while chunk := contents.read(STREAM_CHUNK):
                yield chunk
        finally:
            contents.close()


def connect(  # noqa: PLR0913 - the profile or the forwarded token, plus the client's own limits
    caller: CallerIdentity,
    *,
    profile: str | None = None,
    host: str | None = None,
    token: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    poll: float = DEFAULT_POLL,
) -> GenieClient:
    """Build a client from an explicit profile, or from ``host`` and the caller's forwarded ``token``.

    Never falls back to a ``DEFAULT`` profile. A ``user`` caller should pass the end user's forwarded token, so the
    Genie Monitor tab and the audit log show that user.
    """
    if profile is None and token is None:
        msg = "Genie needs an explicit Databricks profile or the caller's forwarded token"
        raise ConfigError(msg)
    if token is not None and not host:
        msg = "a forwarded token needs the workspace host"
        raise ConfigError(msg)
    from bricksmith.clients import Clients, import_extra  # noqa: PLC0415 - heavy integration loaded where used
    from bricksmith.context import ExecutionContext  # noqa: PLC0415

    if token is None:
        client = Clients(ExecutionContext("genie", profile=profile)).workspace()
    else:  # the caller's forwarded token is no context: the allow-list of the no-ambient-client test names this branch
        client = import_extra("databricks.sdk", "genie").WorkspaceClient(host=host, token=token)
    return GenieClient(SdkTransport(client), caller, timeout=timeout, poll=poll)


# -- the client ----------------------------------------------------------------------------------------------------


class GenieClient:
    """Asks Genie agents in Chat or Agent mode as one declared caller."""

    def __init__(  # noqa: PLR0913 - the clock, sleep and limits are injected for tests
        self,
        transport: GenieTransport,
        caller: CallerIdentity,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        poll: float = DEFAULT_POLL,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the transport and the caller every request is sent as."""
        self.transport = transport
        self.caller = caller
        self.timeout = timeout
        self.poll = poll
        self._sleep = sleep
        self._clock = clock

    @property
    def headers(self) -> dict[str, str]:
        """Return the headers every request carries."""
        return {"User-Agent": self.caller.user_agent()}

    def chat(
        self, agent_id: str, question: str, conversation_id: str | None = None,
        on_step: Callable[[ChatStep], None] | None = None,
    ) -> ChatAnswer:  # fmt: skip
        """Ask ``question`` in Chat mode (a follow-up with ``conversation_id``) and wait for the answer.

        ``on_step`` receives every status change; a message still running at the timeout answers ``TIMEOUT``.
        """
        space = f"/api/2.0/genie/spaces/{_segment(agent_id, 'agent_id')}"
        if conversation_id is None:
            started = self.transport.request("POST", f"{space}/start-conversation", headers=self.headers,
                                             body={"content": question})  # fmt: skip
            message = _get(started, "message", {})
            conversation = str(_get(started, "conversation_id", "") or _get(message, "conversation_id", ""))
            message_id = str(_get(started, "message_id", "") or _get(message, "message_id", ""))
        else:
            conversation = _segment(conversation_id, "conversation_id")
            message = self.transport.request("POST", f"{space}/conversations/{conversation}/messages",
                                             headers=self.headers, body={"content": question})  # fmt: skip
            message_id = str(_get(message, "message_id", "") or _get(message, "id", ""))
        path = f"{space}/conversations/{_segment(conversation, 'conversation_id')}/messages/"
        path += _segment(message_id, "message_id")
        deadline = self._clock() + self.timeout
        seen = ""
        while True:
            message = self.transport.request("GET", path, headers=self.headers)
            status = str(_get(message, "status", ""))
            if status != seen and on_step is not None:
                on_step(ChatStep(conversation, message_id, status))
            seen = status
            if status in CHAT_TERMINAL:
                return _chat_answer({"conversation_id": conversation, "message_id": message_id, **message}, self.caller)
            if self._clock() >= deadline:
                error = f"no terminal status after {self.timeout:g}s (last {status or 'unknown'})"
                return ChatAnswer(conversation, message_id, TIMEOUT, error=error, caller=self.caller)
            self._sleep(self.poll)

    def agent_events(self, agent_id: str, question: str, conversation_id: str | None = None) -> Iterator[AgentEvent]:
        """Ask ``question`` in Agent mode and yield the streamed events as they arrive."""
        body: dict[str, Any] = {
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": question}]}]
        }
        if conversation_id is not None:
            body["conversation_id"] = _segment(conversation_id, "conversation_id")
        path = f"/api/2.0/genie/agents/{_segment(agent_id, 'agent_id')}/responses"
        yield from parse_sse(self.transport.stream("POST", path, headers=self.headers, body=body))

    def agent(
        self, agent_id: str, question: str, conversation_id: str | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
    ) -> AgentReport:  # fmt: skip
        """Ask ``question`` in Agent mode and return the assembled report.

        ``on_event`` receives every event as it arrives. Past the timeout the stream is left and the report built so
        far is returned as ``failed`` with the reason.
        """
        deadline = self._clock() + self.timeout
        seen: list[AgentEvent] = []
        timed_out = False
        for event in self.agent_events(agent_id, question, conversation_id):
            seen.append(event)
            if on_event is not None:
                on_event(event)
            if event.type in AGENT_TERMINAL:
                break
            if self._clock() >= deadline:
                timed_out = True
                break
        report = assemble(seen, self.caller)
        if timed_out:
            reason = f"no terminal event after {self.timeout:g}s"
            return AgentReport(report.conversation_id, "failed", report.text, report.citations, report.steps,
                               reason, self.caller)  # fmt: skip
        return report


__all__ = [
    "KINDS",
    "AgentEvent",
    "AgentReport",
    "AgentStep",
    "CallerIdentity",
    "ChatAnswer",
    "ChatStep",
    "Citation",
    "GenieClient",
    "GenieTransport",
    "QueryAttachment",
    "SdkTransport",
    "assemble",
    "citations",
    "connect",
    "parse_sse",
]
