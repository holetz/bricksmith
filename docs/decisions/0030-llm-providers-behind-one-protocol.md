---
type: decision
title: "0030. LLM providers sit behind one protocol, use only the standard library and never hold a secret"
description: "Why bricksmith.ai offers one chat provider protocol over the Databricks AI Gateway, a Claude subscription through the headless Claude Code CLI and any OpenAI-compatible endpoint, with no new mandatory dependency, explicit profiles and a loopback-only token proxy."
resource: "src/bricksmith/ai/, tests/unit/ai/"
timestamp: "2026-12-05T12:00:00-03:00"
audience: both
authority: current
---

# 0030. LLM providers sit behind one protocol, use only the standard library and never hold a secret

- Status: accepted
- Date: 2026-12-05

## Context

A project portal assistant, Genie triage and agents all need to talk to a language model. Organizations reach models
through the Databricks AI Gateway (governed serving endpoints of their workspace); individual developers often hold a
Claude subscription instead of an API key; local and third-party endpoints speak the OpenAI chat completions shape. The
library had no LLM client, and every caller writing its own would multiply token handling, error mapping and streaming.

## Decision

- **One protocol.** `bricksmith.ai.ChatProvider` has `complete(messages, *, model, max_tokens, tools)` and `stream(...)`,
  which yields text deltas and then exactly one usage record (input and output tokens, model, provider, latency).
  Failures are typed: `ai_auth` (exit 3), `ai_rate_limit`, `ai_timeout`, `ai_refused` and `ai_provider` (exit 5). Error
  messages are built from statuses and codes and never carry a token or a key.
- **Three providers.** `DatabricksGatewayProvider` posts OpenAI-compatible chat completions to
  `<workspace>/serving-endpoints` (or a given gateway base) with headers the Databricks SDK resolves per request from one
  explicit profile — never `DEFAULT`, never a stored token. `ClaudeSubscriptionProvider` runs the locally logged-in
  Claude Code CLI headless (`claude -p --output-format stream-json`), with model, budget and time bounded, no tools and
  no MCP servers by default, and with the API-key variables removed from its environment so the subscription is what
  pays. `OpenAICompatibleProvider` takes a base URL and the *name* of the environment variable holding its key.
- **Standard library only.** HTTP goes through `urllib`, the proxy through `http.server`, the CLI through `subprocess`;
  the `ai` extra adds only `databricks-sdk`, imported when the gateway provider first needs credentials. The root
  import never loads `bricksmith.ai`.
- **Configuration as data.** `[ai]` in `bricksmith.toml` names providers by kind with a default; command-line flags
  override. Nothing is sent to a provider unless a user runs `ask` or `check` (or a later caller acts on a user action).
- **A loopback proxy for other clients.** `bricksmith ai proxy` serves an OpenAI-compatible endpoint on loopback only,
  drops whatever key the client sends, injects fresh workspace headers on every request and relays streams chunk by
  chunk; `bricksmith ai configure opencode` points OpenCode at it. It refuses any non-loopback bind.

## Alternatives considered

- **httpx or the `openai` package.** A new mandatory dependency for one POST and a line parser; rejected.
- **The Anthropic API with a key for the Claude path.** The requirement is a personal subscription without an API key;
  rejected.
- **The SDK's `serving_endpoints.query`.** Streams differently from the OpenAI route and would split the parser in two;
  rejected.

## Consequences

- Later portal and agent work calls `bricksmith.ai` instead of opening its own clients, and tests fake the transport or
  the CLI executable rather than the network.
- The Claude path depends on the Claude Code CLI's headless flags; they live in one function, so a drift is one edit.
- The proxy is a convenience for local tools only; it is never deployed and never binds beyond loopback.
