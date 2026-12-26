"""A Claude subscription through the locally logged-in Claude Code CLI, run headless with no API key."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
from typing import TYPE_CHECKING

from bricksmith.ai.base import (
    AIAuthError,
    AIError,
    AIProviderError,
    AISettingError,
    AITimeoutError,
    Completion,
    Message,
    StreamEvent,
    TextDelta,
    Usage,
    collect,
)
from bricksmith.errors import UsageError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

# Variables that would make the CLI bill an API account instead of the logged-in subscription.
API_KEY_VARIABLES: tuple[str, ...] = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_LOGIN_HINTS = ("login", "log in", "logged in", "authenticat", "/login", "invalid api key", "oauth")
_LOGIN_ADVICE = "run `claude` once and log in with your subscription"


def _looks_like_login(text: str) -> bool:
    lowered = text.lower()
    return any(hint in lowered for hint in _LOGIN_HINTS)


def flatten(messages: Sequence[Message]) -> tuple[str | None, str]:
    """Split the system prompt from the conversation and render the rest as one prompt."""
    system = "\n\n".join(m.content for m in messages if m.role == "system") or None
    turns = [m for m in messages if m.role != "system"]
    if len(turns) == 1 and turns[0].role == "user":
        return system, turns[0].content
    labels = {"user": "User", "assistant": "Assistant", "tool": "Tool result"}
    return system, "\n\n".join(f"{labels[m.role]}: {m.content}" for m in turns)


class ClaudeSubscriptionProvider:
    """Run ``claude -p --output-format stream-json`` with bounded model, budget and time, and no tools by default."""

    def __init__(  # noqa: PLR0913 - one keyword per documented setting
        self,
        *,
        model: str = "sonnet",
        executable: str = "claude",
        timeout: float = 300.0,
        max_budget_usd: float | None = None,
        allowed_tools: Sequence[str] = (),
        name: str = "claude",
    ) -> None:
        """Configure the run; nothing is started until a call."""
        self.model = model
        self.executable = executable
        self.timeout = timeout
        self.max_budget_usd = max_budget_usd
        self.allowed_tools = tuple(allowed_tools)
        self.name = name

    def resolve_executable(self) -> str:
        """Return the CLI path or explain that Claude Code is not installed."""
        found = shutil.which(self.executable)
        if found is None:
            msg = f"Claude Code CLI not found ({self.executable!r} is not on PATH); install it and {_LOGIN_ADVICE}"
            raise AISettingError(msg, setting=f"[ai.providers.{self.name}] executable")
        return found

    def argv(self, executable: str, model: str, system: str | None) -> list[str]:
        """Return the headless command line; the one place the CLI flags live."""
        args = [
            executable,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--no-session-persistence",
            "--strict-mcp-config",
            f"--model={model}",
            "--tools",
            ",".join(self.allowed_tools),
        ]
        if self.max_budget_usd is not None:
            args += ["--max-budget-usd", f"{self.max_budget_usd:g}"]
        if system:
            args += ["--system-prompt", system]
        return args

    @staticmethod
    def child_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return the environment without API keys, so the subscription pays."""
        source = os.environ if environ is None else environ
        return {k: v for k, v in source.items() if k not in API_KEY_VARIABLES}

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Completion:
        """Return the whole answer."""
        return collect(self.stream(messages, model=model, max_tokens=max_tokens, tools=tools))

    def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,  # noqa: ARG002 - the CLI has no output limit flag; the budget bounds the call
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Iterator[StreamEvent]:
        """Yield text deltas as the CLI streams them, then one usage record."""
        if tools:
            msg = f"{self.name}: function tools are not supported by the Claude subscription provider"
            raise UsageError(msg)
        chosen = model or self.model
        system, prompt = flatten(messages)
        argv = self.argv(self.resolve_executable(), chosen, system)
        started = time.monotonic()
        run = _Run(argv, self.child_env(), prompt, self.timeout)
        yield from _parse(run, self.name, chosen, started)


class _Run:
    """One CLI process: stdin written, stderr drained, killed with its group on timeout."""

    def __init__(self, argv: list[str], env: dict[str, str], prompt: str, timeout: float) -> None:
        posix = os.name == "posix"
        try:
            self.process = subprocess.Popen(  # noqa: S603 - argv is built from configuration, never a shell string
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=posix,
            )
        except OSError as error:
            cause = error.strerror or type(error).__name__
            msg = f"cannot start the Claude Code CLI: {cause} (an oversized system prompt overflows the argument list)"
            raise AIProviderError(msg) from error
        self.timed_out = False
        self.stderr = b""
        self._timer = threading.Timer(timeout, self._expire)
        self._timer.daemon = True
        self._timer.start()
        self._drain = threading.Thread(target=self._read_stderr, daemon=True)
        self._drain.start()
        assert self.process.stdin is not None  # noqa: S101 - PIPE was requested
        try:
            self.process.stdin.write(prompt.encode("utf-8"))
            self.process.stdin.close()
        except BrokenPipeError:
            pass

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None  # noqa: S101 - PIPE was requested
        self.stderr = self.process.stderr.read()

    def _expire(self) -> None:
        self.timed_out = True
        self._kill()

    def _kill(self) -> None:
        try:
            if os.name == "posix":
                os.killpg(self.process.pid, signal.SIGKILL)
            else:
                self.process.kill()
        except (ProcessLookupError, PermissionError):
            pass

    def lines(self) -> Iterator[bytes]:
        assert self.process.stdout is not None  # noqa: S101 - PIPE was requested
        yield from self.process.stdout

    def finish(self) -> int:
        code = self.process.wait()
        self._timer.cancel()
        self._drain.join(timeout=5)
        return code

    def abort(self) -> None:
        if self.process.poll() is None:
            self._kill()
        self.finish()


def _text_of(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    return "".join(
        str(block.get("text", ""))
        for block in message.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _usage(result: Mapping[str, object], provider: str, model: str, started: float) -> Usage:
    usage = result.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    model_usage = result.get("modelUsage")
    if isinstance(model_usage, dict) and model_usage:
        model = str(next(iter(model_usage)))
    prompt_tokens = sum(
        int(usage.get(key) or 0) for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    return Usage(
        input_tokens=prompt_tokens,
        output_tokens=int(usage.get("output_tokens") or 0),
        model=model,
        provider=provider,
        latency_ms=int((time.monotonic() - started) * 1000),
    )


def _result_error(result: Mapping[str, object], provider: str) -> AIProviderError | AIAuthError:
    detail = str(result.get("result") or result.get("errors") or result.get("subtype") or "error")[:300]
    if _looks_like_login(detail):
        return AIAuthError(f"{provider}: the Claude Code CLI is not logged in; {_LOGIN_ADVICE}")
    return AIProviderError(f"{provider}: {detail}")


def _delta(event: Mapping[str, object]) -> str:
    inner = event.get("event")
    delta = inner.get("delta") if isinstance(inner, dict) else None
    if isinstance(delta, dict) and delta.get("type") == "text_delta":
        return str(delta.get("text") or "")
    return ""


def _events(run: _Run) -> Iterator[dict[str, object]]:
    for raw in run.lines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _failure(run: _Run, code: int, provider: str) -> AIError:
    stderr = run.stderr.decode("utf-8", "replace").strip()
    if _looks_like_login(stderr):
        return AIAuthError(f"{provider}: the Claude Code CLI is not logged in; {_LOGIN_ADVICE}")
    last = stderr.splitlines()[-1][:300] if stderr else "no output"
    return AIProviderError(f"{provider}: the Claude Code CLI exited with code {code}: {last}")


def _parse(run: _Run, provider: str, model: str, started: float) -> Iterator[StreamEvent]:
    partial = False
    answered_model = model
    result: dict[str, object] | None = None
    try:
        for event in _events(run):
            kind = event.get("type")
            if kind == "stream_event" and (text := _delta(event)):
                partial = True
                yield TextDelta(text)
            elif kind == "assistant":
                message = event.get("message")
                if isinstance(message, dict) and message.get("model"):
                    answered_model = str(message["model"])
                text = _text_of(message)
                if text and not partial:
                    yield TextDelta(text)
            elif kind == "result":
                result = event
    except GeneratorExit:  # the caller stopped reading: end the CLI instead of leaving it running
        run.abort()
        raise
    yield _close(run, result, provider, answered_model, started)


def _close(run: _Run, result: dict[str, object] | None, provider: str, model: str, started: float) -> Usage:
    code = run.finish()
    if run.timed_out:
        msg = f"{provider}: the Claude Code CLI did not finish in time"
        raise AITimeoutError(msg)
    if result is None:
        raise _failure(run, code, provider)
    if result.get("is_error"):
        raise _result_error(result, provider)
    return _usage(result, provider, model, started)
