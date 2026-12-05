"""The ``ai`` command group: ``providers``, ``ask``, ``check``, ``proxy`` and ``configure opencode``.

Nothing is sent to a provider unless ``ask`` or ``check`` is invoked.
"""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, BricksmithError, UsageError

if TYPE_CHECKING:
    import argparse

    from bricksmith.ai.base import ChatProvider
    from bricksmith.ai.config import AIConfig, ProviderConfig

CHECK_PROMPT = "Reply with the single word: ok"
DEFAULT_PROXY_PORT = 8787


def _config(args: argparse.Namespace) -> AIConfig:
    from bricksmith.ai import config  # noqa: PLC0415 - keeps the parser light

    return config.load_ai_config(args.project)


def _provider(args: argparse.Namespace, chosen: ProviderConfig) -> ChatProvider:
    from bricksmith.ai import config  # noqa: PLC0415

    return config.make_provider(chosen, profile=getattr(args, "profile", None))


def _providers(args: argparse.Namespace) -> int:
    loaded = _config(args)
    rows = [{**p.to_dict(), "default": p.name == loaded.default} for p in loaded.providers.values()]
    lines = [f"{'*' if r['default'] else ' '} {r['name']}  ({r['kind']})" for r in rows] or [
        "no AI providers configured: add [ai.providers.<name>] to bricksmith.toml"
    ]
    emit(args, {"providers": rows, "default": loaded.default}, "\n".join(lines))
    return EXIT_OK


def _prompt(args: argparse.Namespace) -> str:
    text = sys.stdin.read() if args.prompt == "-" else args.prompt
    if not text.strip():
        msg = "the prompt is empty"
        raise UsageError(msg)
    return text


def _ask(args: argparse.Namespace) -> int:
    from bricksmith.ai.base import Message, TextDelta, Usage, collect  # noqa: PLC0415

    chosen = _config(args).select(args.provider)
    provider = _provider(args, chosen)
    messages = [Message("system", args.system)] if args.system else []
    messages.append(Message("user", _prompt(args)))
    options = {"model": args.model, "max_tokens": args.max_tokens}
    if args.json or args.no_stream:
        completion = (
            provider.complete(messages, **options) if args.no_stream else collect(provider.stream(messages, **options))
        )
        emit(args, {"provider": chosen.name, **completion.to_dict()}, completion.text)
        if not args.json:
            sys.stderr.write(_usage_line(completion.usage.to_dict()) + "\n")
        return EXIT_OK
    for event in provider.stream(messages, **options):
        if isinstance(event, TextDelta):
            sys.stdout.write(event.text)
            sys.stdout.flush()
        elif isinstance(event, Usage):
            sys.stdout.write("\n")
            sys.stderr.write(_usage_line(event.to_dict()) + "\n")
    return EXIT_OK


def _usage_line(usage: dict[str, object]) -> str:
    return (
        f"[{usage['provider']} · {usage['model']} · in {usage['input_tokens']} / out {usage['output_tokens']} tokens"
        f" · {usage['latency_ms']} ms]"
    )


def _check(args: argparse.Namespace) -> int:
    from bricksmith.ai.base import Message  # noqa: PLC0415

    loaded = _config(args)
    names = [args.provider] if args.provider else list(loaded.providers)
    if not names:
        msg = "no AI providers configured: add [ai.providers.<name>] to bricksmith.toml"
        raise UsageError(msg)
    results: list[dict[str, object]] = []
    for name in names:
        chosen = loaded.select(name)
        row: dict[str, object] = {"name": name, "kind": chosen.kind}
        try:
            completion = _provider(args, chosen).complete([Message("user", CHECK_PROMPT)], max_tokens=16)
        except BricksmithError as error:
            row.update({"ok": False, **error.to_dict()})
        else:
            row.update({"ok": True, "model": completion.usage.model, "latency_ms": completion.usage.latency_ms})
        results.append(row)
    lines = [
        f"{'ok  ' if r['ok'] else 'FAIL'} {r['name']}  "
        + (f"{r['model']} {r['latency_ms']} ms" if r["ok"] else f"[{r['code']}] {r['message']}")
        for r in results
    ]
    emit(args, {"ok": all(r["ok"] for r in results), "providers": results}, "\n".join(lines))
    return EXIT_OK if all(r["ok"] for r in results) else EXIT_RUN_FAILED


def _handshake(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
    sys.stdout.flush()


def _proxy(args: argparse.Namespace) -> int:
    from bricksmith.ai import databricks, proxy  # noqa: PLC0415

    try:
        auth = databricks.WorkspaceAuth(getattr(args, "profile", None) or "", config_factory=databricks.sdk_config)
        upstream = args.endpoint_base or f"{auth.host}/serving-endpoints"
        try:
            server = proxy.make_proxy(upstream, auth.headers, host=args.host, port=args.port)
        except OSError as error:
            msg = f"cannot bind {args.host}:{args.port}: {error.strerror or error}"
            raise UsageError(msg) from None
    except BricksmithError as error:
        _handshake({"ok": False, **error.to_dict()})
        return error.exit_code
    _handshake({"ok": True, "url": proxy.proxy_url(server), "port": server.server_address[1], "pid": os.getpid()})
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return EXIT_OK


def _configure_opencode(args: argparse.Namespace) -> int:
    from bricksmith.ai.opencode import PROVIDER_ID, merge_entry, opencode_entry  # noqa: PLC0415

    models = args.model or [
        str(p.settings["model"]) for p in _config(args).providers.values() if p.kind == "databricks"
    ]
    if not models:
        msg = "name at least one --model (no databricks provider in [ai] to take it from)"
        raise UsageError(msg)
    entry = opencode_entry(args.port, models)
    if not args.write:
        sys.stdout.write(json.dumps(entry, indent=2) + "\n")
        return EXIT_OK
    merge_entry(args.write, entry)
    emit(args, {"written": args.write, "entry": entry}, f"merged provider {PROVIDER_ID!r} into {args.write}")
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``ai providers|ask|check|proxy|configure opencode``."""
    parents = [global_parent()]
    group = subparsers.add_parser("ai", help="talk to an LLM provider", parents=parents)
    commands = group.add_subparsers(dest="command", required=True)

    providers = commands.add_parser("providers", help="list the configured providers", parents=parents)
    providers.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    providers.set_defaults(handler=_providers)

    ask = commands.add_parser("ask", help="send one prompt and stream the answer", parents=parents)
    ask.add_argument("prompt", help="the prompt; '-' reads it from stdin")
    ask.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    ask.add_argument("--provider", help="configured provider name (default: [ai] default)")
    ask.add_argument("--model", help="model or endpoint name (default: the provider's)")
    ask.add_argument("--system", help="system prompt")
    ask.add_argument("--max-tokens", type=int, default=1024, help="answer token limit (default: 1024)")
    ask.add_argument("--no-stream", action="store_true", help="wait for the whole answer")
    ask.set_defaults(handler=_ask)

    check = commands.add_parser("check", help="send a tiny prompt to each provider and report", parents=parents)
    check.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    check.add_argument("--provider", help="check only this provider")
    check.set_defaults(handler=_check)

    serve = commands.add_parser(
        "proxy", help="serve a loopback OpenAI-compatible proxy with fresh workspace tokens", parents=parents
    )
    serve.add_argument("--endpoint-base", help="upstream base URL (default: <workspace>/serving-endpoints)")
    serve.add_argument("--host", default="127.0.0.1", help="loopback address to bind (default: 127.0.0.1)")
    serve.add_argument(
        "--port", type=int, default=DEFAULT_PROXY_PORT, help=f"port; 0 picks a free one (default: {DEFAULT_PROXY_PORT})"
    )
    serve.set_defaults(handler=_proxy)

    configure = commands.add_parser("configure", help="configure a client to use the proxy", parents=parents)
    clients = configure.add_subparsers(dest="client", required=True)
    opencode = clients.add_parser("opencode", help="print or merge the OpenCode provider entry", parents=parents)
    opencode.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    opencode.add_argument("--port", type=int, default=DEFAULT_PROXY_PORT, help="the proxy's port")
    opencode.add_argument("--model", action="append", help="model or endpoint name; repeatable")
    opencode.add_argument("--write", help="merge into this opencode.json instead of printing")
    opencode.set_defaults(handler=_configure_opencode)
