"""Read access to Genie: the :class:`GenieApi` protocol and the Databricks SDK adapter built on first use.

The adapter always uses an explicit profile (never ``DEFAULT``) or, under a Databricks App, the caller's own token.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import ConfigError
from bricksmith.portal.genie.models import Conversation, Message, Space, pick

if TYPE_CHECKING:
    from bricksmith.portal.genie.models import Message as MessageT

DEFAULT_LIMIT = 25
MAX_LIMIT = 200


class GenieApi(Protocol):
    """What the panel reads of Genie."""

    def spaces(self) -> list[Space]:
        """List the workspace's spaces."""
        ...

    def conversations(self, space: str, limit: int) -> list[Conversation]:
        """List a space's recent conversations."""
        ...

    def messages(self, space: str, conversation: str) -> list[MessageT]:
        """List a conversation's messages, oldest first."""
        ...


class SdkGenie:
    """The Databricks SDK's Genie API behind :class:`GenieApi`."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Keep a ``WorkspaceClient`` (tests pass a fake)."""
        self.client = client

    @classmethod
    def connect(cls, profile: str | None, token: str | None = None, host: str | None = None) -> SdkGenie:
        """Build a ``WorkspaceClient`` from the explicit profile, or from ``host`` and the caller's ``token``."""
        if profile is None and token is None:
            msg = "Genie needs an explicit Databricks profile ([portal] profile) or the caller's token"
            raise ConfigError(msg)
        from bricksmith.clients import Clients, import_extra  # noqa: PLC0415 - heavy integration loaded where used
        from bricksmith.context import ExecutionContext  # noqa: PLC0415

        if profile is None:  # the caller's forwarded token is no context: the no-ambient-client allow-list names it
            return cls(import_extra("databricks.sdk", "portal").WorkspaceClient(host=host, token=token))
        return cls(Clients(ExecutionContext("portal", profile=profile)).workspace())

    def spaces(self) -> list[Space]:
        """List spaces, each completed with its description and sources when the listing omits them."""
        found: list[Space] = []
        listing = self.client.genie.list_spaces()
        for raw in pick(listing, "spaces", default=()) or ():
            space = Space.parse(raw)
            if not space.sources:
                with contextlib.suppress(Exception):  # a space whose detail cannot be read still lists
                    space = Space.parse(self.client.genie.get_space(space.id))
            found.append(space)
        return found

    def conversations(self, space: str, limit: int) -> list[Conversation]:
        """List the most recent conversations (the SDK returns them newest first)."""
        listing = self.client.genie.list_conversations(space_id=space, include_all=True)
        rows = pick(listing, "conversations", default=()) or ()
        return [Conversation.parse(r) for r in list(rows)[: max(1, min(limit, MAX_LIMIT))]]

    def messages(self, space: str, conversation: str) -> list[Message]:
        """List a conversation's messages."""
        listing = self.client.genie.list_conversation_messages(space_id=space, conversation_id=conversation)
        return [Message.parse(r) for r in pick(listing, "messages", default=()) or ()]
