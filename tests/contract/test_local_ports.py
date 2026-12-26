"""A test chooses a local port in one place, ``tests/fixtures/local_server.py``, which keeps it.

The old steps (bind port 0, read the number, close the socket, let the server bind the number later) leave a moment in
which another process of the parallel suite takes the port. 28 files chose a port by themselves, 26 of them that way.
So a test file may not choose a port, read a chosen one or start uvicorn by itself, in any form :func:`choices` lists.

:data:`EXCEPTIONS` names the few functions that may, each with its reason. No other file imports one of them.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
HELPER = "fixtures/local_server.py"

KEEPS = "a fake HTTP server on the standard library: it listens on the socket it bound, with no moment between"
PRODUCT = "the port of the product's own proxy, read while that proxy listens on it"
OWN_PROCESS = "a server that is a process of its own cannot take the socket: it starts again when its port was in use"
#: Where a port is chosen or read outside the helper: the function (or class, or ``<module>``) of each file, and why.
EXCEPTIONS = {
    "unit/ai/test_openai_compat.py": {
        "_serve": KEEPS,
        "test_urllib_transport_never_follows_a_redirect_with_the_token": KEEPS,
        "test_urllib_transport_timeout_maps_to_ai_timeout": "a socket that listens and never answers, kept open",
    },
    "unit/ai/test_proxy.py": {
        "upstream": KEEPS,
        "test_upstream_redirects_are_relayed_never_followed": KEEPS,
        "proxy": PRODUCT,
        "test_the_reproduction_never_reaches_the_upstream": PRODUCT,
        "test_credential_failure_is_a_gateway_error": PRODUCT,
    },
    "unit/ops/test_webhook_redirect.py": {
        "_serve": KEEPS,
        "test_a_redirect_is_an_error_and_the_foreign_host_receives_nothing": KEEPS,
    },
    "unit/portal/bi/test_powerbi_redirect.py": {
        "_serve": KEEPS,
        "test_a_redirect_is_an_error_and_the_foreign_host_receives_nothing": KEEPS,
    },
    "unit/portal/test_portal_cli.py": {
        "test_a_taken_port_is_reported_on_the_handshake_line": "the taken port is the subject; the socket stays open",
    },
    "unit/app/browser/live.py": {
        "<module>": OWN_PROCESS,
        "LiveHarness": OWN_PROCESS,
    },
    "unit/app/browser/test_live_port.py": {
        "test_a_taken_port_leads_to_a_new_one": "the second try of that process, on a port taken for the test",
    },
    "unit/test_local_server.py": {
        "<module>": "the tests of the helper itself",
        "can_bind": "the thief of those tests: it tries to take a port that is held",
        "test_listens_names_the_process_that_holds_the_port": "a port nobody listens on",
    },
    "unit/app/browser/test_port_held.py": {
        "test_the_app_answers_although_another_socket_wants_its_port": "the thief: it wants the port of a harness",
    },
}

#: What an excepted file offers to the others: a whole server, never a port or a way to choose one.
SHARED = frozenset({"LiveHarness"})

#: Attributes that bind a socket or tell the port the system chose.
SOCKET_NAMES = frozenset({"bind", "bind_socket", "getsockname", "server_address", "server_port", "server_bind"})
#: Calls that bind the address they receive: ``ThreadingHTTPServer``, ``TCPServer``, ``create_server`` and the like.
SERVER_CALL = re.compile(r"([Ss]erver|_socket)$")
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::", "::1"})  # noqa: S104 - texts to look for
#: Fixtures of pytest plugins that return a port nobody holds.
PLUGIN_FIXTURES = frozenset(
    f"{state}_{kind}_port{end}" for state in ("unused", "free") for kind in ("tcp", "udp") for end in ("", "_factory")
)
#: The helper's own function that gives a port without keeping it.
LOOSE = "free_port"
#: The old steps in the code of a child process, which a test holds as text.
IN_TEXT = re.compile(r"\.bind\(\(.*?,\s*0\s*\)|\.getsockname\(")


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _zero(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value == 0


def _local_address(node: ast.AST) -> bool:
    """Whether ``node`` is a local host with port 0, such as ``("127.0.0.1", 0)`` or ``(HOST, 0)``."""
    if not isinstance(node, ast.Tuple) or len(node.elts) < 2 or not _zero(node.elts[1]):
        return False
    host = node.elts[0]
    return "host" in _name(host).lower() or (isinstance(host, ast.Constant) and host.value in LOCAL_HOSTS)


def _asks_any_port(call: ast.Call) -> bool:
    """Whether ``call`` starts a server on port 0, given as an address, a second argument or ``port=0``."""
    if not SERVER_CALL.search(_name(call.func)):
        return False
    if any(_zero(second) for second in call.args[1:2]):
        return True
    named = {keyword.arg: keyword.value for keyword in call.keywords}
    if "port" in named and _zero(named["port"]):
        return True
    return any(isinstance(v, ast.Tuple) and any(map(_zero, v.elts[1:2])) for v in [*call.args, *named.values()])


def _modules(node: ast.AST) -> set[str]:
    """The modules ``node`` imports by name."""
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    if isinstance(node, ast.ImportFrom):
        return {node.module or ""}
    if isinstance(node, ast.Call) and _name(node.func) in {"importorskip", "import_module", "__import__"}:
        return {str(a.value) for a in node.args[:1] if isinstance(a, ast.Constant)}
    return set()


def _choice(node: ast.AST) -> str:  # noqa: PLR0911 - one line per form
    """Say how ``node`` chooses a port, reads a chosen one or starts uvicorn; empty when it does none of them."""
    if isinstance(node, ast.Attribute) and node.attr in SOCKET_NAMES:
        return f".{node.attr}"
    if _local_address(node) or (isinstance(node, ast.Call) and _asks_any_port(node)):
        return "a server on port 0"
    if any(module.split(".")[0] == "uvicorn" for module in _modules(node)):
        return "uvicorn"
    if isinstance(node, ast.ImportFrom) and any(alias.name == LOOSE for alias in node.names):
        return LOOSE
    if _name(node) == LOOSE:
        return LOOSE
    if isinstance(node, ast.arg) and node.arg in PLUGIN_FIXTURES:
        return node.arg
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if node.value in PLUGIN_FIXTURES:
            return node.value
        return "the code of a child process" if IN_TEXT.search(node.value) else ""
    return ""


def _sides(node: ast.Compare) -> list[ast.expr]:
    """The address tuples ``node`` compares: ``== ("127.0.0.1", 0)`` checks a setting and binds nothing."""
    return [side for side in (node.left, *node.comparators) if isinstance(side, ast.Tuple)]


def choices(source: str) -> dict[str, set[str]]:
    """Return each top-level function or class of ``source`` that chooses a port by itself, and how it does it.

    The forms: a bound socket and the reads of its address, a server class or call given port 0, uvicorn, the port
    fixtures of pytest plugins, the helper's ``free_port`` and the old steps in the text of a child process.
    """
    found: dict[str, set[str]] = {}
    tree = ast.parse(source)
    compared = {id(side) for node in ast.walk(tree) if isinstance(node, ast.Compare) for side in _sides(node)}
    for top in tree.body:
        owner = top.name if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else "<module>"
        for node in ast.walk(top):
            if id(node) not in compared and (said := _choice(node)):
                found.setdefault(owner, set()).add(said)
    return found


def _package(path: str) -> list[str]:
    return ["tests", *Path(path).parent.parts]


def borrowed(source: str, path: str, excepted: dict[str, frozenset[str]]) -> set[str]:
    """Return what ``source``, at ``path``, takes from the ``excepted`` modules (module to its excepted names).

    A name of such a module, the module itself and its name in a text (``pytest_plugins``) all count.
    """
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            package = _package(path)
            base = package[: len(package) + 1 - node.level] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            offered = excepted.get(module, frozenset())
            for name in (alias.name for alias in node.names):
                if name in offered or (offered and name == "*") or f"{module}.{name}" in excepted:
                    found.add(f"{module}.{name}")
        elif isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names if alias.name in excepted}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in excepted:
            found.add(node.value)
    return found


@pytest.fixture(scope="module")
def port_sources() -> dict[str, str]:
    """The text of every Python file under ``tests/`` but this one, by its path there."""
    own = Path(__file__).resolve()
    return {
        path.relative_to(TESTS).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(TESTS.rglob("*.py"))
        if path != own
    }


def test_only_the_helper_and_the_named_exceptions_choose_a_port(port_sources: dict[str, str]) -> None:
    copies = {
        f"{path}::{owner}": sorted(how)
        for path, source in port_sources.items()
        if path != HELPER
        for owner, how in choices(source).items()
        if owner not in EXCEPTIONS.get(path, {})
    }
    assert copies == {}, "serve the app with tests/fixtures/local_server.py (Served or LocalServer)"


def test_every_exception_is_still_used_and_has_a_reason(port_sources: dict[str, str]) -> None:
    for path, owners in EXCEPTIONS.items():
        assert path in port_sources
        assert set(owners) == set(choices(port_sources[path])), path
        assert all(reason.strip() for reason in owners.values()), path


def test_no_file_borrows_an_excepted_helper(port_sources: dict[str, str]) -> None:
    excepted = {
        ".".join(["tests", *Path(path).with_suffix("").parts]): names
        for path, owners in EXCEPTIONS.items()
        if (names := frozenset(owners) - {"<module>"}) - SHARED
    }
    taken = {
        path: sorted(found) for path, source in port_sources.items() if (found := borrowed(source, path, excepted))
    }
    assert taken == {}


@pytest.mark.parametrize(
    "code",
    [
        "with socket.socket() as probe:\n    probe.bind(('127.0.0.1', 0))",
        "sock.bind((HOST, 0))",
        "sock.bind(ADDRESS)",
        "take = sock.bind",
        "ANY = ('127.0.0.1', 0)",
        "port = sock.getsockname()[1]",
        "port = server.server_address[1]",
        "port = server.server_port",
        "ThreadingHTTPServer(('127.0.0.1', 0), Handler)",
        "http.server.HTTPServer(('', 0), Handler)",
        "socketserver.TCPServer(server_address=('', 0), RequestHandlerClass=Handler)",
        "socket.create_server(('', 0))",
        "make_server('127.0.0.1', 0, app)",
        "asyncio.start_server(answer, host='127.0.0.1', port=0)",
        "import uvicorn",
        "from uvicorn import Config, Server",
        "from uvicorn.config import Config",
        "uvicorn = pytest.importorskip('uvicorn')",
        "from tests.fixtures.local_server import free_port",
        "port = local_server.free_port()",
        "def test_x(unused_tcp_port): ...",
        "def test_x(request): request.getfixturevalue('free_tcp_port_factory')",
        "CHILD = 'import socket; s = socket.socket(); s.bind((\"127.0.0.1\", 0))'",
    ],
)
def test_every_form_of_the_copy_is_found(code: str) -> None:
    assert choices(code)


@pytest.mark.parametrize(
    "code",
    [
        "local = LocalServer()\nlocal.start(app)",
        "assert found == ('ok', 0)",
        "assert (host, port) == ('127.0.0.1', 0)",
        "HTTPServer(('127.0.0.1', 8000), Handler)",
        "Server(tools, retries=0)",
        "main(['portal', 'serve', '--port', '0'])",
        "import uvicorn_worker",
    ],
)
def test_what_is_not_a_choice_is_left_alone(code: str) -> None:
    assert choices(code) == {}


def test_a_choice_inside_a_class_or_a_function_is_told_by_its_owner() -> None:
    code = "import socket\nclass Harness:\n    def __init__(self):\n        self.port = self.sock.getsockname()[1]"
    assert choices(code) == {"Harness": {".getsockname"}}


@pytest.mark.parametrize(
    "code",
    [
        "from tests.unit.ai.test_proxy import upstream",
        "from tests.unit.ai.test_proxy import upstream as served",
        "from tests.unit.ai.test_proxy import *",
        "from tests.unit.ai import test_proxy",
        "from .test_proxy import upstream",
        "from . import test_proxy",
        "from ..ai.test_proxy import upstream",
        "import tests.unit.ai.test_proxy",
        "pytest_plugins = ['tests.unit.ai.test_proxy']",
    ],
)
def test_a_helper_borrowed_from_another_test_is_found(code: str) -> None:
    assert borrowed(code, "unit/ai/test_new.py", {"tests.unit.ai.test_proxy": frozenset({"upstream"})})


def test_other_names_of_an_excepted_file_may_be_borrowed() -> None:
    code = "from tests.unit.ai.test_proxy import FakeConfig\nfrom .test_other import upstream"
    assert borrowed(code, "unit/ai/test_new.py", {"tests.unit.ai.test_proxy": frozenset({"upstream"})}) == set()
