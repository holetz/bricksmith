---
type: how-to
title: "LLM providers"
description: "How to talk to a language model through the Databricks AI Gateway, a Claude subscription or an OpenAI-compatible endpoint with bricksmith ai, and how to point OpenCode at the workspace through the local proxy."
resource: "src/bricksmith/ai/**"
timestamp: "2026-12-05T12:00:00-03:00"
audience: both
authority: current
---

# LLM providers

`bricksmith.ai` gives one `ChatProvider` interface over three kinds of provider. It uses only the standard library;
install the `ai` extra (`pip install 'bricksmith[ai]'`, which adds the Databricks SDK) for the Databricks provider and
the proxy. Nothing is sent to a model until you run `ask` or `check`. The why is in
[decision 0030](../decisions/0030-llm-providers-behind-one-protocol.md).

## Configure providers

Declare providers in `bricksmith.toml`; `default` is used when `--provider` is not given (a single provider is the
default on its own):

```toml
[ai]
default = "gateway"

[ai.providers.gateway]            # Databricks AI Gateway / serving endpoint
kind = "databricks"
profile = "my-workspace"          # an explicit profile from ~/.databrickscfg; DEFAULT is refused
model = "my-chat-endpoint"        # the serving endpoint or gateway route name
# endpoint_base = "https://<workspace>/serving-endpoints"   # optional override

[ai.providers.claude]             # a Claude subscription through the Claude Code CLI
kind = "claude-cli"
model = "sonnet"
max_budget_usd = 0.50             # optional; bounds one call
timeout = 300                     # seconds
# allowed_tools = []              # none by default

[ai.providers.local]              # any OpenAI-compatible endpoint
kind = "openai"
base_url = "http://127.0.0.1:11434/v1"
api_key_env = "LOCAL_LLM_KEY"     # the variable's name; the key itself never goes in the file
model = "my-model"
```

- **Databricks**: the SDK resolves the token from the profile on every request and refreshes it; no token is stored.
  `--profile` on the command line overrides the configured one.
- **Claude subscription**: install Claude Code and run `claude` once to log in. bricksmith runs it headless
  (`claude -p --output-format stream-json`) with no tools and no MCP servers, and removes `ANTHROPIC_API_KEY` and
  `ANTHROPIC_AUTH_TOKEN` from its environment so the subscription is used, not an API account. A missing CLI or a
  logged-out CLI is reported with what to do.
- **OpenAI-compatible**: the key is read from the named variable when a call is made.

## Use the command line

```bash
bricksmith ai providers --json                  # what is configured; no call is made
bricksmith ai ask "Summarize this run log" --provider claude
echo "Explain the failure" | bricksmith ai ask - --system "Be brief" --json
bricksmith ai check --json                      # one tiny prompt per provider; exit 5 if any fails
```

`ask` streams the answer to stdout and prints the usage (model, tokens, latency) to stderr; `--json` prints one object
with `text`, `usage` and `tool_calls`. Errors carry a stable code: `ai_auth` (exit 3), `ai_rate_limit`, `ai_timeout`,
`ai_refused` and `ai_provider` (exit 5).

## Use the library

```python
from bricksmith.ai import Message
from bricksmith.ai.config import load_ai_config, make_provider

provider = make_provider(load_ai_config().select("gateway"))
for event in provider.stream([Message("user", "Hello")], max_tokens=200):
    print(event)  # TextDelta(...) pieces, then one Usage(...)
```

`complete(...)` returns a `Completion` with `text`, `usage` and the raw `tool_calls` an OpenAI-compatible endpoint
returned for `tools=[...]`; the Claude subscription provider does not take function tools.

## Point OpenCode at the workspace

Run the local proxy; it binds to loopback only, discards whatever key the client sends and injects a fresh workspace
token on every request. It also refuses, before any credential is used, a `Host` that is not a loopback name with the proxy
port, an `Origin` that is not loopback, a POST that is not `application/json` and any path with dot segments, backslashes or
encoded separators, so a web page in your browser cannot spend the workspace token:

```bash
bricksmith ai proxy --profile my-workspace --port 8787
# {"ok": true, "pid": 12345, "port": 8787, "url": "http://127.0.0.1:8787/v1"}
```

Then print or merge the OpenCode provider entry (models come from `--model` or from the Databricks providers in
`[ai]`):

```bash
bricksmith ai configure opencode --port 8787 --model my-chat-endpoint
bricksmith ai configure opencode --port 8787 --write ~/.config/opencode/opencode.json
```

`--write` keeps every other key of the file; a file with comments is refused and the printed entry can be added by
hand.
