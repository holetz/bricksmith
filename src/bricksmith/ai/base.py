"""The chat provider protocol: messages, usage, completions, stream events and typed errors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

from bricksmith.errors import EXIT_CONFIG, EXIT_RUN_FAILED, BricksmithError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

Role = Literal["system", "user", "assistant", "tool"]
ROLES: frozenset[str] = frozenset({"system", "user", "assistant", "tool"})


@dataclass(frozen=True)
class Message:
    """One chat message."""

    role: Role
    content: str

    def to_dict(self) -> dict[str, str]:
        """Return the OpenAI-compatible wire form."""
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class Usage:
    """What one call cost and which model answered it; always the last item of a stream."""

    input_tokens: int
    output_tokens: int
    model: str
    provider: str
    latency_ms: int

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "model": self.model,
            "provider": self.provider,
            "latency_ms": self.latency_ms,
        }


@dataclass(frozen=True)
class TextDelta:
    """A piece of streamed answer text."""

    text: str


@dataclass(frozen=True)
class Completion:
    """A whole answer: its text, usage and any raw tool calls the model asked for."""

    text: str
    usage: Usage
    tool_calls: tuple[Mapping[str, object], ...] = field(default=())

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"text": self.text, "usage": self.usage.to_dict(), "tool_calls": [dict(c) for c in self.tool_calls]}


StreamEvent = TextDelta | Usage


class ChatProvider(Protocol):
    """One LLM provider; ``model=None`` means the provider's configured default."""

    name: str

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Completion:
        """Return the whole answer."""
        ...

    def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Iterator[StreamEvent]:
        """Yield text deltas, then exactly one usage record."""
        ...


def collect(events: Iterator[StreamEvent]) -> Completion:
    """Join a stream into one completion."""
    parts: list[str] = []
    usage: Usage | None = None
    for event in events:
        if isinstance(event, TextDelta):
            parts.append(event.text)
        else:
            usage = event
    if usage is None:
        msg = "the provider stream ended without a usage record"
        raise AIProviderError(msg)
    return Completion(text="".join(parts), usage=usage)


class AIError(BricksmithError):
    """A call to an LLM provider failed; messages never carry a token or a key."""

    code = "ai_error"
    exit_code = EXIT_RUN_FAILED


class AIAuthError(AIError):
    """The provider rejected or lacks credentials."""

    code = "ai_auth"
    exit_code = EXIT_CONFIG


class AIRateLimitError(AIError):
    """The provider throttled the call."""

    code = "ai_rate_limit"


class AITimeoutError(AIError):
    """The provider did not answer in time."""

    code = "ai_timeout"


class AIRefusedError(AIError):
    """The provider refused the content."""

    code = "ai_refused"


class AIProviderError(AIError):
    """Any other provider failure."""

    code = "ai_provider"
