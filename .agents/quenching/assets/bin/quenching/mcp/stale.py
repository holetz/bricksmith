"""A server older than the code on disk answers each `tools/call` through the code on disk.

At start the server keeps a fingerprint of its sources and imports all of them, so nothing it
runs afterwards is read from a tree that changed. Once the disk differs, a call goes to a fresh
server (the same command line, the same protocol: `initialize`, one `tools/call`), and its answer
is returned with `serverStale`. When no such child can answer, a write is refused with
`mcp-server-stale` and a read is answered by the code in memory, both saying to reopen.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import signal
import subprocess
import sys
import threading

from quenching.common.deploy import DEPLOYING
from quenching.mcp import server

BIN = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHILD = "QUENCHING_MCP_CHILD"   # set on the child: it never starts another
REOPEN = ("this MCP server is older than the quenching code on disk; reopen the session to see "
          "new tools and arguments")


class Unavailable(Exception):
    """No child can answer; `sent` says the call had already reached one."""

    def __init__(self, reason: str, sent: bool = False):
        super().__init__(reason)
        self.sent = sent


def _stats(base: str) -> dict[str, tuple[int, int]]:
    """`{path: (mtime_ns, size)}` of the router and of every source of the package."""
    found, folders = {}, [os.path.join(base, "quenching")]
    paths = [os.path.join(base, "cq")]
    while folders:
        with contextlib.suppress(OSError), os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name != "__pycache__":
                        folders.append(entry.path)
                elif entry.name.endswith(".py"):
                    paths.append(entry.path)
    for path in paths:
        with contextlib.suppress(OSError):
            st = os.stat(path)
            found[path] = (st.st_mtime_ns, st.st_size)
    return found


def _digest(path: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).digest()
    except OSError:
        return b""


class Guard:
    def __init__(self, command: list[str], base: str = BIN):
        """`command` is the `cq` arguments that start this same server."""
        self.base, self.command = base, command
        self.stats = _stats(base)
        self.digests = {path: _digest(path) for path in self.stats}

    def preload(self) -> None:
        """Import every source of the fingerprint; a module that does not import is left to
        whoever asks for it (the specs probe names it)."""
        with contextlib.redirect_stdout(sys.stderr):   # stdout is the protocol's
            for path in self.stats:
                name = os.path.relpath(path, self.base)
                if name.endswith(".py") and not name.endswith("__main__.py"):
                    name = name[:-3].replace(os.sep, ".").removesuffix(".__init__")
                    with contextlib.suppress(Exception, SystemExit):
                        importlib.import_module(name)
            with contextlib.suppress(Exception):
                importlib.import_module("quenching.mcp.catalog").router()

    def stale(self) -> bool:
        """A `stat` per source; content is compared only where the `stat` differs, so a file
        rewritten with the same bytes (a branch switched back) does not count."""
        now = _stats(self.base)
        if now == self.stats:
            return False
        if now.keys() != self.digests.keys() or any(
                _digest(path) != self.digests[path]
                for path, stat in now.items() if stat != self.stats[path]):
            return True
        self.stats = now
        return False

    def answer(self, message: dict, root: str, session, surface) -> dict:
        """The response to a `tools/call` while stale."""
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        name, args = str(params.get("name")), params.get("arguments") or {}
        args = args if isinstance(args, dict) else {}
        try:
            reply = self._child(params, session)
        except Unavailable as exc:
            if name.endswith("_read") or args.get("verb") == "help":
                reply = server.handle(message, root, session, surface)
                return _noted(reply, f"{REOPEN}; this answer is the old code's ({exc})")
            done = ("the write may have happened: check it before repeating" if exc.sent
                    else "nothing was written")
            payload = {"ok": False, "code": "mcp-server-stale",
                       "message": f"{REOPEN}. The new code could not run ({exc}); {done}",
                       "cli": self._cli(name, args)}
            return server._result(message.get("id"), {
                "content": [{"type": "text", "text": server.dump(payload)}], "isError": True})
        reply["id"] = message.get("id")
        return _noted(reply, REOPEN)

    def _cli(self, name: str, args: dict) -> str:
        """The same verb through the CLI, which always runs the code on disk."""
        from quenching.mcp import catalog   # lazy: the catalog imports the server
        from quenching.specs import mcp as specs_mcp
        pillar = name.rpartition("_")[0]
        logical = f"{pillar}_{args.get('verb')}"
        row = catalog.CATALOG.get(logical)
        path = row.path if row else specs_mcp.COVERS.get(logical, ())
        return " ".join(["python3", os.path.join(self.base, "cq"), pillar, *path, "--help"])

    def _child(self, params: dict, session) -> dict:
        if os.environ.get(CHILD):
            raise Unavailable("the code changed again while the new server was starting")
        if os.path.exists(os.path.join(self.base, DEPLOYING)):
            raise Unavailable("a deploy is writing it, or stopped half way: rerun `cq deploy`")
        try:
            child = subprocess.Popen(
                [sys.executable, os.path.join(self.base, "cq"), *self.command],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
                errors="backslashreplace", env={**os.environ, CHILD: "1"})
        except OSError as exc:
            raise Unavailable(str(exc)) from exc
        sent = False

        def send(message: dict) -> None:
            child.stdin.write(server.dump(message) + "\n")
            child.stdin.flush()

        def receive(request_id: int) -> dict:
            while True:
                line = child.stdout.readline()
                if not line:
                    raise Unavailable(f"the new server ended with exit {child.wait()}", sent)
                reply = json.loads(line)
                if reply.get("method") == "elicitation/create":
                    send({"jsonrpc": "2.0", "id": reply.get("id"),
                          "result": session.ask(reply["params"]["message"])})
                elif reply.get("id") == request_id:
                    return reply

        try:
            with _terminable():
                capabilities = {"elicitation": {}} if session.elicitation and session.ask else {}
                send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"capabilities": capabilities}})
                if "result" not in receive(1):
                    raise Unavailable("the new server refused to start")
                sent = True
                send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params})
                reply = receive(2)
                child.stdin.close()
                child.wait()
                return reply
        except (OSError, ValueError, KeyError) as exc:
            raise Unavailable(f"{type(exc).__name__}: {exc}", sent) from exc
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            for pipe in (child.stdin, child.stdout):
                with contextlib.suppress(OSError):
                    pipe.close()


@contextlib.contextmanager
def _terminable():
    """A SIGTERM while the child runs unwinds, so the child is killed, not left behind."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    held = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, held)


def _noted(reply: dict, note: str) -> dict:
    """`reply` with `serverStale` in its payload, or in its error message."""
    if "error" in reply:
        reply["error"]["message"] += f" ({note})"
        return reply
    with contextlib.suppress(KeyError, IndexError, TypeError, ValueError):
        content = reply["result"]["content"][0]
        payload = json.loads(content["text"])
        if isinstance(payload, dict):
            content["text"] = server.dump({**payload, "serverStale": note})
    return reply
