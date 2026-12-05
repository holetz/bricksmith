"""The portal's assistant: a streamed chat over ``bricksmith.ai`` with the screen's context and read-only tools.

Nothing reaches a provider until a person sends a message: :meth:`Assistant.providers` only reads the ``[ai]`` table,
and a provider is built inside :meth:`Assistant.prepare`. The browser composes the context (panel, view, summary and
visible text) at send time and the server caps it. The model may ask for the portal's own reads with one
``<tool>{"panel": ..., "read": ..., "query": {...}}</tool>`` line (provider-agnostic: the Claude subscription provider
has no function tools); the server runs the read with the caller's context and feeds the truncated result back, at most
:attr:`Limits.tool_rounds` times. There is no write tool. Conversations are JSON files in the user's state directory,
never in the repository, and a per-conversation token budget, a per-answer ``max_tokens`` and a wall-clock timeout stop
a runaway turn.

Routes (mounted by :func:`mount`): ``GET /api/assistant``, ``POST /api/assistant/chat`` (Server-Sent Events),
``GET /api/assistant/conversations[/<id>]`` and ``POST /api/assistant/clear``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starlette.requests import Request  # noqa: TC002 - the routes' annotation, read by FastAPI at runtime
from starlette.responses import Response, StreamingResponse

from bricksmith.app.access import audit
from bricksmith.app.guards import Refused
from bricksmith.errors import BricksmithError, ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from fastapi import FastAPI

    from bricksmith.ai.base import ChatProvider, Message
    from bricksmith.portal.panel import PortalContext
    from bricksmith.portal.server import Portal

STATE_ENV = "BRICKSMITH_STATE_DIR"
TOOL_OPEN, TOOL_CLOSE = "<tool>", "</tool>"
NO_PROVIDER = "Add a provider under [ai.providers.<name>] in bricksmith.toml (see the AI how-to)."
MAX_MESSAGE = 8000
MAX_CONVERSATIONS = 50
TOOL_RESULT_CHARS = 6000
_ID = re.compile(r"^[0-9a-f]{16}$")
_NAME = re.compile(r"^[\w.\- ]{1,80}$")
_MODEL = re.compile(r"^[\w.:/\-@ ]{1,120}$")
SYSTEM = (
    "You are the assistant inside the project portal of {project}. Answer questions about what the portal shows: "
    "job failures, alerts, specs, data and models. You cannot change anything; you can only read.\n"
    "To read portal data, reply with exactly one line and nothing else: "
    '<tool>{{"panel": "<panel id>", "read": "<read name>", "query": {{}}}}</tool> '
    'and wait for the result. To list what can be read, reply <tool>{{"list": true}}</tool>.\n'
    "Available reads:\n{reads}\n"
    "Be concise. Say so when the data you were given does not answer the question."
)


@dataclass(frozen=True)
class Limits:
    """The caps of one answer and one conversation."""

    max_tokens: int = 1024
    budget_tokens: int = 60000
    timeout_seconds: float = 120.0
    tool_rounds: int = 3
    context_chars: int = 8000
    history: int = 20

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> Limits:
        """Return the defaults with the ``[portal.assistant]`` values applied; refuse an unknown key or a bad value."""
        unknown = sorted(set(settings) - {"max_tokens", "budget_tokens", "timeout_seconds"})
        if unknown:
            msg = f"bricksmith.toml: [portal.assistant] has unknown keys: {', '.join(unknown)}"
            raise ConfigError(msg)
        for key, value in settings.items():
            if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
                msg = f"bricksmith.toml: [portal.assistant] {key} must be a positive number"
                raise ConfigError(msg)
        return cls(
            max_tokens=int(settings.get("max_tokens", cls.max_tokens)),
            budget_tokens=int(settings.get("budget_tokens", cls.budget_tokens)),
            timeout_seconds=float(settings.get("timeout_seconds", cls.timeout_seconds)),
        )


def state_dir(project: Path, identity: str, env: Mapping[str, str] | None = None) -> Path:
    """Return where this caller's conversations of this project live: the user's state directory, never the repo."""
    env = os.environ if env is None else env
    base = env.get(STATE_ENV) or env.get("XDG_STATE_HOME") or env.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "state"
    key = hashlib.sha256(str(project).encode()).hexdigest()[:12]
    who = hashlib.sha256((identity or "local").encode()).hexdigest()[:12]
    return root / "bricksmith" / "portal" / f"{project.name}-{key}" / who


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class ConversationStore:
    """Conversations as one JSON file each; ids are random hex, so a request can never name another path."""

    def __init__(self, directory: Path) -> None:
        """Keep the directory (created on first write)."""
        self.directory = directory

    def _path(self, conversation_id: str) -> Path:
        if not _ID.match(conversation_id):
            raise Refused(404, "not found")
        return self.directory / f"{conversation_id}.json"

    def new(self, provider: str, model: str) -> dict[str, Any]:
        """Return an empty conversation (not saved until it has a message)."""
        return {
            "id": secrets.token_hex(8), "title": "", "provider": provider, "model": model, "created": _now(),
            "updated": _now(), "input_tokens": 0, "output_tokens": 0, "messages": [],
        }  # fmt: skip

    def load(self, conversation_id: str) -> dict[str, Any] | None:
        """Return the conversation, or ``None`` when it does not exist or is unreadable."""
        path = self._path(conversation_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and isinstance(data.get("messages"), list) else None

    def save(self, conversation: dict[str, Any]) -> None:
        """Write the conversation atomically and prune the oldest past :data:`MAX_CONVERSATIONS`."""
        self.directory.mkdir(parents=True, exist_ok=True)
        conversation["updated"] = _now()
        path = self._path(conversation["id"])
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(conversation, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        for old in self.list()[MAX_CONVERSATIONS:]:
            self.clear(old["id"])

    def list(self) -> list[dict[str, Any]]:
        """Return the conversations' headers, the most recently updated first."""
        rows = []
        for file in self.directory.glob("*.json") if self.directory.is_dir() else ():
            found = self.load(file.stem) if _ID.match(file.stem) else None
            if found:
                tokens = int(found.get("input_tokens", 0)) + int(found.get("output_tokens", 0))
                head = {k: found.get(k) for k in ("id", "title", "provider", "model", "updated")}
                rows.append({**head, "messages": len(found["messages"]), "tokens": tokens})
        return sorted(rows, key=lambda r: (r["updated"] or "", r["id"]), reverse=True)

    def clear(self, conversation_id: str | None = None) -> int:
        """Delete one conversation, or all when ``conversation_id`` is ``None``; return how many were removed."""
        ids = [conversation_id] if conversation_id else [r["id"] for r in self.list()]
        removed = 0
        for one in ids:
            path = self._path(one)
            if path.is_file():
                path.unlink()
                removed += 1
        return removed


def sse(event: str, data: object) -> str:
    """Return one Server-Sent Event."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n… [{len(text) - limit} more characters not shown]"


def parse_tool(text: str) -> dict[str, Any] | None:
    """Return the tool request a round consists of, or ``None`` when the text is not one (or not valid)."""
    stripped = text.strip()
    if not (stripped.startswith(TOOL_OPEN) and TOOL_CLOSE in stripped):
        return None
    body = stripped[len(TOOL_OPEN) : stripped.index(TOOL_CLOSE)]
    try:
        call = json.loads(body)
    except ValueError:
        return {"error": "the tool request is not valid JSON"}
    return call if isinstance(call, dict) else {"error": "the tool request must be a JSON object"}


def _choice(known: Mapping[str, Mapping[str, Any]], name: object, model: object) -> tuple[str, str | None]:
    """Return the provider and model a request chose, defaulting to the configured default."""
    if not known:
        raise Refused(409, NO_PROVIDER)
    if name is None:
        name = next((n for n, p in known.items() if p["default"]), next(iter(known)))
    if not isinstance(name, str) or name not in known:
        raise Refused(400, f"unknown provider {name!r} (configured: {', '.join(known)})")
    if model is not None and (not isinstance(model, str) or not _MODEL.match(model)):
        raise Refused(400, "the model name is not valid")
    return name, model


class Assistant:
    """The chat of one portal: providers from ``[ai]``, the local store and the read-only tools."""

    def __init__(  # noqa: PLR0913 - one keyword per seam a test replaces
        self,
        portal: Portal,
        *,
        limits: Limits | None = None,
        store_for: Callable[[str], ConversationStore] | None = None,
        make: Callable[[str], ChatProvider] | None = None,
        providers: Callable[[], list[dict[str, Any]]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the portal; ``make`` and ``providers`` stand for the ``[ai]`` table in tests."""
        self.portal = portal
        self.limits = limits or Limits.from_settings(portal.config.tables.get("assistant", {}))
        self.store_for = store_for or (lambda who: ConversationStore(state_dir(portal.project, who)))
        self._make, self._providers, self.clock = make, providers, clock

    # -- providers -------------------------------------------------------------------------------------------

    def _config(self) -> Any:  # noqa: ANN401 - the AIConfig
        from bricksmith.ai.config import load_ai_config  # noqa: PLC0415 - kept off the root import

        return load_ai_config(self.portal.project)

    def providers(self) -> list[dict[str, Any]]:
        """Return the configured providers without building or contacting any."""
        if self._providers:
            return self._providers()
        try:
            config = self._config()
        except BricksmithError as error:
            raise Refused(503, error.message) from None
        return [
            {
                "name": p.name,
                "kind": p.kind,
                "model": p.settings.get("model") or "",
                "default": p.name == config.default,
            }
            for p in config.providers.values()
        ]

    def provider(self, name: str) -> ChatProvider:
        """Build the provider ``name`` (the only place a provider is built)."""
        if self._make:
            return self._make(name)
        from bricksmith.ai.config import make_provider  # noqa: PLC0415

        try:
            config = self._config().select(name)
            own = "profile" in config.settings
            return make_provider(config, profile=None if own else self.portal.config.profile)
        except BricksmithError as error:
            raise Refused(400, error.message) from None

    def info(self) -> dict[str, Any]:
        """Return what the drawer needs before any message: providers, limits and how to configure."""
        found = self.providers()
        return {
            "providers": found,
            "limits": {
                "max_tokens": self.limits.max_tokens,
                "budget_tokens": self.limits.budget_tokens,
                "timeout_seconds": self.limits.timeout_seconds,
            },
            "configured": bool(found),
            "hint": "" if found else NO_PROVIDER,
        }

    # -- tools -----------------------------------------------------------------------------------------------

    def _reads(self, ctx: PortalContext) -> str:
        lines = []
        for panel in self.portal.registry.panels:
            try:
                if panel.available(ctx):
                    continue
            except Exception:  # noqa: BLE001, S112 - a broken panel offers nothing
                continue
            if panel.reads():
                lines.append(f"- {panel.id} ({panel.title}): {', '.join(sorted(panel.reads()))}")
        return "\n".join(lines) or "- none"

    def run_tool(self, call: Mapping[str, Any], ctx: PortalContext) -> str:
        """Run one tool request (a read) and return its text; every failure is text the model can read."""
        if "error" in call:
            return str(call["error"])
        if call.get("list"):
            return self._reads(ctx)
        panel_id, name, query = call.get("panel"), call.get("read"), call.get("query") or {}
        panel = self.portal.registry.get(panel_id) if isinstance(panel_id, str) else None
        if panel is None or not isinstance(name, str) or name not in panel.reads() or not isinstance(query, dict):
            return f"no such read: {panel_id}/{name}. Available:\n{self._reads(ctx)}"
        from bricksmith.portal.registry import Unavailable  # noqa: PLC0415

        try:
            value = self.portal.registry.read(panel, name, ctx, {str(k): str(v) for k, v in query.items()})
        except Unavailable as error:
            return f"{panel_id} is unavailable: {error}"
        except Exception as error:  # noqa: BLE001 - one read's failure is text, never the chat's
            return f"the read failed: {type(error).__name__}"
        return _clip(json.dumps(value, ensure_ascii=False, default=str), TOOL_RESULT_CHARS)

    # -- the turn --------------------------------------------------------------------------------------------

    def prepare(self, ctx: PortalContext, body: Mapping[str, Any]) -> Turn:
        """Validate a chat request and return its turn; refuse before any provider is built."""
        text = body.get("message")
        if not isinstance(text, str) or not text.strip():
            raise Refused(400, "write a message first")
        if len(text) > MAX_MESSAGE:
            raise Refused(413, f"the message is longer than {MAX_MESSAGE} characters")
        known = {p["name"]: p for p in self.providers()}
        name, model = _choice(known, body.get("provider"), body.get("model") or None)
        store = self.store_for(ctx.identity)
        conversation_id = body.get("conversation")
        if conversation_id:
            found = store.load(str(conversation_id))
            if found is None:
                raise Refused(404, "conversation not found")
            conversation = found
        else:
            conversation = store.new(name, model or str(known[name]["model"]))
        used = int(conversation.get("input_tokens", 0)) + int(conversation.get("output_tokens", 0))
        if used >= self.limits.budget_tokens:
            msg = f"this conversation used its {self.limits.budget_tokens} token budget: start a new one"
            raise Refused(429, msg)
        context = body.get("context")
        shown = ""
        if context:
            shown = _clip(json.dumps(context, ensure_ascii=False, default=str), self.limits.context_chars)
        return Turn(self, ctx, store, conversation, name, model, text.strip(), shown)


class Turn:
    """One user message and the streamed answer to it."""

    def __init__(  # noqa: PLR0913, PLR0917 - the pieces of one turn
        self, assistant: Assistant, ctx: PortalContext, store: ConversationStore, conversation: dict[str, Any],
        provider: str, model: str | None, text: str, context: str,
    ) -> None:  # fmt: skip
        """Keep the turn's parts."""
        self.a, self.ctx, self.store, self.conversation = assistant, ctx, store, conversation
        self.provider_name, self.model, self.text, self.context = provider, model, text, context

    def _messages(self, extra: list[Message]) -> list[Message]:
        from bricksmith.ai.base import Message  # noqa: PLC0415

        system = SYSTEM.format(project=self.a.portal.project.name, reads=self.a._reads(self.ctx))  # noqa: SLF001
        earlier = self.conversation["messages"][:-1]  # the current message is appended before the stream starts
        past = [Message(m["role"], m["content"]) for m in earlier[-self.a.limits.history :]]
        asked = self.text
        if self.context:
            asked = f"Screen context the user chose to attach:\n{self.context}\n\nQuestion: {self.text}"
        return [Message("system", system), *past, Message("user", asked), *extra]

    def _total(self) -> int:
        return int(self.conversation["input_tokens"]) + int(self.conversation["output_tokens"])

    def events(self) -> Iterator[str]:  # noqa: C901, PLR0912, PLR0915 - one loop: rounds, tool lines, caps, persistence
        """Yield the SSE events of the turn and keep the conversation."""
        from bricksmith.ai.base import AIError, AITimeoutError, Message, TextDelta, Usage  # noqa: PLC0415

        limits, conv = self.a.limits, self.conversation
        deadline = self.a.clock() + limits.timeout_seconds
        answer, extra, failed = "", [], None
        conv["messages"].append({"role": "user", "content": self.text, "at": _now()})
        conv["title"] = conv["title"] or self.text[:60]
        yield sse("start", {"conversation": conv["id"], "provider": self.provider_name,
                            "model": self.model or conv["model"]})  # fmt: skip
        try:
            provider = self.a.provider(self.provider_name)
            for round_number in range(limits.tool_rounds + 1):
                text, tool, hold, decided = "", None, "", None
                for event in provider.stream(self._messages(extra), model=self.model, max_tokens=limits.max_tokens):
                    if self.a.clock() > deadline:
                        msg = f"the answer took longer than {limits.timeout_seconds:g} s"
                        raise AITimeoutError(msg)  # noqa: TRY301 - one handler turns every failure into an event
                    if isinstance(event, Usage):
                        conv["input_tokens"] += event.input_tokens
                        conv["output_tokens"] += event.output_tokens
                        yield sse("usage", {**event.to_dict(), "conversation": {
                            "input_tokens": conv["input_tokens"], "output_tokens": conv["output_tokens"],
                            "budget": limits.budget_tokens}})  # fmt: skip
                        continue
                    if not isinstance(event, TextDelta):
                        continue
                    text += event.text
                    if decided is None:
                        hold += event.text
                        lead = hold.lstrip()
                        if len(lead) >= len(TOOL_OPEN) or not TOOL_OPEN.startswith(lead):
                            decided = lead.startswith(TOOL_OPEN)
                            if not decided:
                                answer += hold
                                yield sse("delta", {"text": hold})
                    elif not decided:
                        answer += event.text
                        yield sse("delta", {"text": event.text})
                if decided is None and hold:  # a short answer that never settled the question
                    answer += hold
                    yield sse("delta", {"text": hold})
                tool = parse_tool(text) if decided else None
                if tool is None:
                    if decided:  # an unterminated tool line is plain text after all
                        answer += text
                        yield sse("delta", {"text": text})
                    break
                if round_number >= limits.tool_rounds or self._total() >= limits.budget_tokens:
                    note = "(the assistant asked for more reads than one answer may use)"
                    answer += note
                    yield sse("delta", {"text": note})
                    break
                label = "list" if tool.get("list") else f"{tool.get('panel')}/{tool.get('read')}"
                yield sse("tool", {"read": label})
                result = self.a.run_tool(tool, self.ctx)
                extra += [Message("assistant", text.strip()), Message("user", f"Tool result for {label}:\n{result}")]
        except AIError as error:
            failed = {"code": error.code, "message": error.message}
        except Refused as refused:
            failed = {"code": "refused", "message": refused.message}
        except Exception as error:  # noqa: BLE001 - the stream ends with an error event, never a broken connection
            failed = {"code": "error", "message": f"the assistant failed: {type(error).__name__}"}
        if answer:
            conv["messages"].append({"role": "assistant", "content": answer, "at": _now()})
        try:
            self.store.save(conv)
        except OSError:
            failed = failed or {"code": "storage", "message": "the conversation could not be saved"}
        if failed:
            yield sse("error", failed)
        yield sse("done", {"conversation": conv["id"], "tokens": self._total(), "budget": limits.budget_tokens})


def _history(app: FastAPI, portal: Portal, chat: Assistant) -> None:
    """Register the providers, the conversations and the clear routes."""
    from bricksmith.portal.server import _answer  # noqa: PLC0415 - the server's own reply helper

    @app.get("/api/assistant")
    def info(request: Request) -> Response:
        return _answer(request, lambda: (portal.caller(request), chat.info())[1])

    @app.get("/api/assistant/conversations")
    def conversations(request: Request) -> Response:
        return _answer(request, lambda: {"conversations": chat.store_for(portal.caller(request).identity).list()})

    @app.get("/api/assistant/conversations/{conversation_id}")
    def conversation(request: Request, conversation_id: str) -> Response:
        def load() -> dict[str, Any]:
            found = chat.store_for(portal.caller(request).identity).load(conversation_id)
            if found is None:
                raise Refused(404, "not found")
            return found

        return _answer(request, load)

    @app.post("/api/assistant/clear")
    async def clear(request: Request) -> Response:
        def run(body: Any) -> dict[str, int]:  # noqa: ANN401 - the JSON body
            ctx = portal.caller(request)
            target = body.get("conversation") if isinstance(body, dict) else None
            return {"cleared": chat.store_for(ctx.identity).clear(str(target) if target else None)}

        try:
            body = await request.json()
        except ValueError:
            body = {}
        return _answer(request, lambda: run(body))


def mount(app: FastAPI, portal: Portal, assistant: Callable[[Portal], Assistant] | None = None) -> Assistant:
    """Register the assistant routes on ``app`` and return the assistant."""
    from bricksmith.portal.server import _json  # noqa: PLC0415 - the server's own reply helper

    chat = assistant(portal) if assistant else Assistant(portal)
    app.state.assistant = chat
    _history(app, portal, chat)

    @app.post("/api/assistant/chat")
    async def send(request: Request) -> Response:
        try:
            body = await request.json()
            turn = chat.prepare(portal.caller(request), body if isinstance(body, dict) else {})
        except ValueError:
            return _json({"error": "the request is not valid JSON"}, 400)
        except Refused as refused:
            audit(getattr(request.state, "identity", None), "POST /api/assistant/chat", str(refused.status))
            return _json({"error": refused.message}, refused.status)
        audit(getattr(request.state, "identity", None), "POST /api/assistant/chat", "200")
        return StreamingResponse(
            turn.events(),
            media_type="text/event-stream",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    return chat


__all__ = ["Assistant", "ConversationStore", "Limits", "Turn", "mount", "parse_tool", "sse", "state_dir"]
