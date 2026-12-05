"""The assistant's HTTP routes: providers, the SSE chat, the conversations and clear, over the portal's guards.

Kept apart from :mod:`bricksmith.portal.assistant` because FastAPI reads the handlers' annotations at runtime, so the
web framework is imported here, inside :func:`mount`, and the core module imports without the ``portal`` extra.
"""

from typing import TYPE_CHECKING, Any

from bricksmith.app.access import audit
from bricksmith.app.guards import Refused
from bricksmith.portal.assistant import Assistant

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI

    from bricksmith.portal.server import Portal


def _history(app: "FastAPI", portal: "Portal", chat: Assistant) -> None:
    """Register the providers, the conversations and the clear routes."""
    from fastapi import Request  # noqa: PLC0415 - the portal extra; the routes' annotation, read by FastAPI
    from fastapi.responses import Response  # noqa: PLC0415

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


def mount(app: "FastAPI", portal: "Portal", assistant: "Callable[[Portal], Assistant] | None" = None) -> Assistant:
    """Register the assistant routes on ``app`` and return the assistant."""
    from fastapi import Request  # noqa: PLC0415 - the portal extra; the routes' annotation, read by FastAPI
    from fastapi.responses import Response, StreamingResponse  # noqa: PLC0415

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


__all__ = ["mount"]
