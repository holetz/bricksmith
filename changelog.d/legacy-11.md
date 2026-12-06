`bricksmith.ai` (extra `ai`): one chat provider interface over the Databricks AI Gateway or a serving endpoint (token
from an explicit profile, refreshed per request), a Claude subscription through the logged-in Claude Code CLI run
headless with no API key, and any OpenAI-compatible endpoint; providers come from `[ai]` in `bricksmith.toml` and
`bricksmith ai providers|ask|check` stream answers with usage. `bricksmith ai proxy` serves a loopback-only
OpenAI-compatible endpoint that injects a fresh workspace token per request, and `bricksmith ai configure opencode`
points OpenCode at it. See [LLM providers](docs/how-to/ai.md) and decision 0030.
