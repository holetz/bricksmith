"""LLM providers behind one ``ChatProvider`` protocol; standard library only, never imported by the root."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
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

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "AIAuthError": ".base",
        "AIError": ".base",
        "AIProviderError": ".base",
        "AIRateLimitError": ".base",
        "AIRefusedError": ".base",
        "AITimeoutError": ".base",
        "ChatProvider": ".base",
        "ClaudeSubscriptionProvider": ".claude_cli",
        "Completion": ".base",
        "DatabricksGatewayProvider": ".databricks",
        "Message": ".base",
        "OpenAICompatibleProvider": ".openai_compat",
        "StreamEvent": ".base",
        "TextDelta": ".base",
        "Usage": ".base",
        "collect": ".base",
    },
)
