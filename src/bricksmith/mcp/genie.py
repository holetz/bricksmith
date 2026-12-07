"""Genie tools of the MCP server: ask an agent, list agents, read the last benchmark run and summarize usage.

Every tool reads through the server's lazily built workspace client and sends the server's declared caller identity
(:class:`~bricksmith.genie.client.CallerIdentity`, kind ``agent_tool``). None changes an agent, a table or a grant;
``genie_ask`` adds a conversation to the caller's own history, so it is marked not idempotent.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from bricksmith.errors import ValidationError
from bricksmith.genie.client import GenieClient, SdkTransport, _segment
from bricksmith.mcp.tools import Tool

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from bricksmith.genie.client import CallerIdentity
    from bricksmith.mcp.tools import Arguments
    from bricksmith.mcp.workspace import Workspace

MODES: Final = ("chat", "agent")
ASK_TIMEOUT: Final = 600.0
MAX_DAYS: Final = 90
#: Listing pages read at most, so a huge history cannot hold a tool call open.
MAX_PAGES: Final = 50


def _get(item: object, name: str, default: Any = None) -> Any:  # noqa: ANN401 - SDK dataclasses, dicts and fakes alike
    value = item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)
    return default if value is None else value


def _text(value: object) -> str:
    return str(_get(value, "value", value) or "")


def _pages(fetch: Callable[[str | None], object], key: str) -> Iterator[object]:
    token: str | None = None
    for _ in range(MAX_PAGES):
        page = fetch(token)
        yield from _get(page, key, [])
        token = _get(page, "next_page_token")
        if not token:
            return


class GenieTools:
    """The Genie tool handlers over one workspace and one caller."""

    def __init__(
        self,
        workspace: Workspace,
        caller: CallerIdentity,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Keep the workspace (built on first use) and the caller every request is sent as."""
        self.workspace = workspace
        self.caller = caller
        self._clock = clock

    def client(self) -> GenieClient:
        """Return a Genie client over the workspace's authenticated API client."""
        return GenieClient(SdkTransport(self.workspace.client()), self.caller, timeout=ASK_TIMEOUT)

    def ask(self, arguments: Arguments) -> dict[str, Any]:
        """Ask one question in Chat or Agent mode; a follow-up names its ``conversation_id``."""
        mode = str(arguments.get("mode", "chat"))
        if mode not in MODES:
            msg = f"mode must be one of {', '.join(MODES)}, got {mode!r}"
            raise ValidationError(msg)
        question = str(arguments["question"]).strip()
        if not question:
            msg = "question must not be empty"
            raise ValidationError(msg)
        agent = _segment(str(arguments["agent_id"]), "agent_id")
        conversation = arguments.get("conversation_id")
        client = self.client()
        if mode == "agent":
            return client.agent(agent, question, conversation).to_dict()
        return client.chat(agent, question, conversation).to_dict()

    def agents(self, _: Arguments) -> dict[str, Any]:
        """List every agent the principal can see."""
        genie = self.workspace.client().genie
        found = [
            {"id": str(_get(s, "space_id", "")), "title": str(_get(s, "title", "")),
             "description": str(_get(s, "description", ""))}
            for s in _pages(lambda t: genie.list_spaces(page_token=t) if t else genie.list_spaces(), "spaces")
        ]  # fmt: skip
        return {"agents": found, "count": len(found)}

    def last_benchmark(self, arguments: Arguments) -> dict[str, Any]:
        """Return the newest benchmark evaluation run of an agent, or ``None`` when it has none."""
        agent = _segment(str(arguments["agent_id"]), "agent_id")
        genie = self.workspace.client().genie
        runs = list(_pages(lambda t: genie.genie_list_eval_runs(agent, page_token=t), "eval_runs"))
        if not runs:
            return {"agent_id": agent, "run": None}
        newest = max(runs, key=lambda r: int(_get(r, "created_timestamp", 0)))
        created = int(_get(newest, "created_timestamp", 0))
        return {
            "agent_id": agent,
            "run": {
                "id": str(_get(newest, "eval_run_id", "")),
                "status": _text(_get(newest, "eval_run_status", "")),
                "created": datetime.fromtimestamp(created / 1000, UTC).isoformat() if created else None,
                "run_by": str(_get(newest, "run_by_user", "")),
                "questions": int(_get(newest, "num_questions", 0)),
                "done": int(_get(newest, "num_done", 0)),
                "correct": int(_get(newest, "num_correct", 0)),
                "needs_review": int(_get(newest, "num_needs_review", 0)),
            },
        }

    def usage(self, arguments: Arguments) -> dict[str, Any]:
        """Count an agent's conversations of every user in the last ``days``, per day (needs CAN MANAGE)."""
        agent = _segment(str(arguments["agent_id"]), "agent_id")
        days = int(arguments.get("days", 7))
        if not 1 <= days <= MAX_DAYS:
            msg = f"days must be 1..{MAX_DAYS}, got {days}"
            raise ValidationError(msg)
        since = self._clock() - timedelta(days=days)
        genie = self.workspace.client().genie
        listing = _pages(
            lambda t: genie.list_conversations(agent, include_all=True, page_size=100, page_token=t), "conversations"
        )
        per_day: dict[str, int] = {}
        for conversation in listing:
            stamp = int(_get(conversation, "created_timestamp", 0))
            created = datetime.fromtimestamp(stamp / 1000, UTC)
            if stamp and created >= since:
                day = created.date().isoformat()
                per_day[day] = per_day.get(day, 0) + 1
        return {
            "agent_id": agent,
            "days": days,
            "since": since.isoformat(),
            "conversations": sum(per_day.values()),
            "per_day": [{"day": d, "conversations": n} for d, n in sorted(per_day.items())],
        }


def genie_tools(tools: GenieTools) -> tuple[Tool, ...]:
    """Return the Genie tools over ``tools``."""
    agent_id = {"type": "string", "description": "Genie agent (space) id, as in the agent's URL"}
    return (
        Tool(
            "genie_ask",
            "Ask a Genie agent one question in Chat mode (default: answer text, SQL and statement per query) or Agent "
            "mode (multi-step report with citations and the SQL it ran). Pass conversation_id to follow up. Changes no "
            "agent or data; the conversation joins the caller's history.",
            {
                "agent_id": agent_id,
                "question": {"type": "string", "description": "the natural-language question"},
                "mode": {"type": "string", "description": "chat (default) or agent"},
                "conversation_id": {"type": "string", "description": "conversation to continue; omit to start one"},
            },
            tools.ask,
            required=("agent_id", "question"),
            idempotent=False,
        ),
        Tool(
            "genie_agents",
            "List the Genie agents the server's principal can see: id, title and description. Read-only.",
            {},
            tools.agents,
        ),
        Tool(
            "genie_last_benchmark",
            "Read an agent's newest benchmark evaluation run: status, when, who ran it, and the counts of questions, "
            "done, correct and needing review; run null when it has none. Read-only.",
            {"agent_id": agent_id},
            tools.last_benchmark,
            required=("agent_id",),
        ),
        Tool(
            "genie_usage",
            f"Count an agent's conversations of every user in the last `days` (default 7, max {MAX_DAYS}), per day. "
            "Needs CAN MANAGE on the agent; a refusal is returned as the error. Read-only.",
            {"agent_id": agent_id, "days": {"type": "integer", "description": f"window in days, 1..{MAX_DAYS}"}},
            tools.usage,
            required=("agent_id",),
        ),
    )


__all__ = ["GenieTools", "genie_tools"]
