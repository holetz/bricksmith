"""LLM providers behind one ``ChatProvider`` protocol; standard library only, never imported by the root."""

from __future__ import annotations

from bricksmith.ai.base import (
    AIAuthError,
    AIError,
    AIProviderError,
    AIRateLimitError,
    AIRefusedError,
    AITimeoutError,
    ChatProvider,
    Completion,
    Message,
    StreamEvent,
    TextDelta,
    Usage,
    collect,
)
from bricksmith.ai.claude_cli import ClaudeSubscriptionProvider
from bricksmith.ai.databricks import DatabricksGatewayProvider
from bricksmith.ai.openai_compat import OpenAICompatibleProvider

__all__ = [
    "AIAuthError",
    "AIError",
    "AIProviderError",
    "AIRateLimitError",
    "AIRefusedError",
    "AITimeoutError",
    "ChatProvider",
    "ClaudeSubscriptionProvider",
    "Completion",
    "DatabricksGatewayProvider",
    "Message",
    "OpenAICompatibleProvider",
    "StreamEvent",
    "TextDelta",
    "Usage",
    "collect",
]
