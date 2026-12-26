"""Select the tasks, Genie spaces, dashboards, docs and tests a diff affects.

The changed paths of :func:`bricksmith.affected.changes.changed_paths` are classified one by one (see
:func:`select_affected`); a path no rule maps selects everything, so the selection errs towards running more. The
result is a heuristic for a fast local loop: the full suite stays the gate of record.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import tomllib
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

from bricksmith.affected.changes import DELETED, ChangeSet, changed_paths, project_files
from bricksmith.affected.fixtures import fixture_users, parse, plugin_names, read_host
from bricksmith.affected.imports import ImportGraph, build_import_graph, string_literals
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from bricksmith.description.model import ProjectDescription
    from bricksmith.graph.model import TaskGraph

PROJECT_FILE = "bricksmith.toml"
_CONFTEST = "conftest.py"
#: Files whose change reaches the whole project, whatever the configuration says.
ALWAYS_EVERYTHING = frozenset({PROJECT_FILE, "pyproject.toml", "uv.lock", "conftest.py"})
_KEYS = frozenset({"docs", "tests", "python_roots", "dashboards", "global", "ignore"})
_TERM = re.compile(r"\[.*\]$")
_MOUNT = re.compile(r"\bStaticFiles\(")  # a module that serves a directory of web assets


@dataclass(frozen=True)
class AffectedSettings:
    """Where docs, tests and Python modules live, which files declare dashboards, and the global and ignored globs."""

    docs: tuple[str, ...] = ("docs",)
    tests: tuple[str, ...] = ("tests",)
    python_roots: tuple[str, ...] = ("src", ".")
    dashboards: tuple[str, ...] = ()
    always: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()


def _strings(table: Mapping[str, Any], key: str) -> tuple[str, ...] | None:
    if key not in table:
        return None
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in cast("list[object]", value)):
        msg = f"{PROJECT_FILE}: affected.{key} must be a list of strings"
        raise ConfigError(msg)
    return tuple(cast("list[str]", value))


def load_affected_settings(root: Path | str = ".") -> AffectedSettings:
    """Read the optional ``[affected]`` table of ``bricksmith.toml`` under ``root``; absent keys keep the defaults."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return AffectedSettings()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    table = data.get("affected", {})
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [affected] must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(cast("dict[str, object]", table)) - _KEYS)
    if unknown:
        msg = f"{PROJECT_FILE}: unknown [affected] key(s): {', '.join(unknown)}"
        raise ConfigError(msg)
    found = {key: value for key in _KEYS if (value := _strings(cast("dict[str, Any]", table), key)) is not None}
    if "global" in found:
        found["always"] = found.pop("global")
    return replace(AffectedSettings(), **found)


def glob_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a path glob: ``**`` crosses directories, ``*`` and ``?`` stay inside one."""
    out: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out))


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(glob_pattern(pattern).fullmatch(path) for pattern in patterns)


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(root in {"", "."} or PurePosixPath(path).is_relative_to(root) for root in roots)


@dataclass(frozen=True)
class AffectedReport:
    """What a diff affects. ``everything`` is set, with ``reasons``, when some path made the selection give up."""

    base: str
    merge_base: str
    changed: tuple[str, ...] = ()
    outside: tuple[str, ...] = ()
    everything: bool = False
    reasons: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    genie_spaces: tuple[str, ...] = ()
    dashboards: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    test_roots: tuple[str, ...] = ()
    findings: tuple[str, ...] = field(default=())

    def to_dict(self) -> dict[str, object]:
        """Return the stable serializable form."""
        return {
            "base": self.base,
            "changed": list(self.changed),
            "dashboards": list(self.dashboards),
            "docs": list(self.docs),
            "everything": self.everything,
            "findings": list(self.findings),
            "genie_spaces": list(self.genie_spaces),
            "merge_base": self.merge_base,
            "outside": list(self.outside),
            "reasons": list(self.reasons),
            "tasks": list(self.tasks),
            "tests": list(self.tests),
        }

    def to_text(self) -> str:
        """Return a short human summary."""
        lines = [f"base {self.base} (merge base {self.merge_base[:7]}): {len(self.changed)} changed path(s)"]
        if self.everything:
            lines += [f"everything: {reason}" for reason in self.reasons]
        for label, items in (
            ("tasks", self.tasks),
            ("genie spaces", self.genie_spaces),
            ("dashboards", self.dashboards),
            ("docs", self.docs),
            ("tests", self.tests),
        ):
            lines.append(f"{label} ({len(items)}):")
            lines += [f"  {item}" for item in items]
        lines += [f"finding: {item}" for item in self.findings]
        return "\n".join(lines)


@dataclass(frozen=True)
class _TestFile:
    path: str
    text: str
    constants: frozenset[str]

    def names(self, path: str) -> bool:
        """Tell whether this test names ``path``: the path, its file name, or a leading path as a string constant."""
        if path in self.text:
            return True
        name = PurePosixPath(path).name
        if "." in name and name in self.text:
            return True
        parts = PurePosixPath(path).parts
        return any("/".join(parts[:count]) in self.constants for count in range(1, len(parts)))


def _read(root: Path, path: str) -> str:
    try:
        return (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _is_test(path: str, roots: Sequence[str]) -> bool:
    name = PurePosixPath(path).name
    return _under(path, roots) and name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _resources(text: str) -> tuple[str, ...]:
    """Return the ``resource`` globs of a Markdown file's front matter (a scalar, an inline or a block list)."""
    if not text.startswith("---\n"):
        return ()
    end = text.find("\n---", 4)
    lines = text[4:end].splitlines() if end > 0 else []
    found: list[str] = []
    for index, line in enumerate(lines):
        if not line.startswith("resource:"):
            continue
        value = line.removeprefix("resource:").strip()
        if value.startswith("["):
            found += [item.strip().strip("\"'") for item in value.strip("[]").split(",")]
        elif value:
            found.append(value.strip("\"'"))
        else:
            for item in lines[index + 1 :]:
                if not item.lstrip().startswith("- "):
                    break
                found.append(item.lstrip()[2:].strip().strip("\"'"))
    return tuple(item for item in found if item)


class _Selection:
    """The classification of the changed paths and everything derived from it."""

    def __init__(self, root: Path, changes: ChangeSet, files: Sequence[str], settings: AffectedSettings) -> None:
        self.root = root
        self.changes = changes
        self.settings = settings
        self.imports: ImportGraph = build_import_graph(root, files, settings.python_roots)
        self.test_files = [
            _TestFile(path, text, string_literals(text))
            for path in files
            if _is_test(path, settings.tests)
            for text in (_read(root, path),)
        ]
        self.doc_files = [path for path in files if path.endswith(".md") and _under(path, settings.docs)]
        self.reasons: list[str] = []
        self.modules: set[str] = set()
        self.readers: set[str] = set()  # modules that read a changed data file: its package, or who serves it
        self.docs: set[str] = set()
        self.tests: set[str] = set()
        self.findings: list[str] = []

    def _package(self, path: str) -> str | None:
        for parent in PurePosixPath(path).parents:
            init = (parent / "__init__.py").as_posix()
            if init in self.imports.paths and self.imports.names.get(init):
                return init
        return None

    def classify(self, path: str, status: str) -> None:  # noqa: C901, PLR0911 - one ordered rule list
        settings = self.settings
        if _matches(path, settings.ignore):
            return
        if PurePosixPath(path).name in ALWAYS_EVERYTHING or _matches(path, settings.always):
            self.reasons.append(f"{path}: changes the whole project")
            return
        if path.endswith(".py"):
            if status == DELETED and _is_test(path, settings.tests):
                return
            if status == DELETED:
                self.reasons.append(f"{path}: a deleted module may be imported anywhere")
                return
            if path in self.imports.paths:
                self.modules.add(path)
                return
        if _under(path, settings.docs):
            self.docs.add(path)
            self.tests |= {test.path for test in self.test_files if test.names(path)}
            return
        if _under(path, settings.tests):
            folder = PurePosixPath(path).parent
            self.tests |= {test.path for test in self.test_files if PurePosixPath(test.path).is_relative_to(folder)}
            return
        package = self._package(path)
        if package is not None:
            self._data_file(path, package)
            return
        named = {test.path for test in self.test_files if test.names(path)}
        if named:
            self.tests |= named
            return
        self.reasons.append(f"{path}: no rule maps this path")

    def _data_file(self, path: str, package: str) -> None:
        """Count a file that is not Python as a change of the modules that can read it, and of the tests naming it.

        A file under a ``static`` directory of a package is a web asset: the modules that mount static files serve it
        and the modules that hold its name read it, so the rest of the package (and everything that imports any module
        of it) is left out. Elsewhere, or when no module mounts static files, the package is what changed.
        """
        name = PurePosixPath(path).name
        asset = "static" in PurePosixPath(path).relative_to(PurePosixPath(package).parent).parts[:-1]
        self.tests |= {t.path for t in self.test_files if name in t.text or (asset and "static" in t.constants)}
        if asset:
            sources = {module: _read(self.root, module) for module in self.imports.paths if not self._test_side(module)}
            servers = {module for module, text in sources.items() if _MOUNT.search(text)}
            if servers:
                self.readers |= servers | {module for module, text in sources.items() if name in text}
                return
        self.readers.add(package)

    def run(self) -> frozenset[str]:
        for change in self.changes.changes:
            self.classify(change.path, change.status)
        affected = self.imports.importers(self.modules, named=self.readers, follow=self._test_side)
        for conftest in sorted(path for path in affected if PurePosixPath(path).name == _CONFTEST):
            if not self._reach(conftest, affected):
                break
        return affected

    def _test_side(self, path: str) -> bool:
        return PurePosixPath(path).name == _CONFTEST or _under(path, self.settings.tests)

    def _top(self, folder: PurePosixPath) -> bool:
        """Tell whether a conftest in ``folder`` covers a whole tests root: it is that root or one of its parents."""
        return any(PurePosixPath(root).is_relative_to(folder) for root in self.settings.tests)

    def _hosts(self, extra: Iterable[str]) -> dict[str, str]:
        """Return path -> text of every file that may declare fixtures: conftests, non-test files under tests roots."""
        paths = {
            path
            for path in self.imports.paths
            if PurePosixPath(path).name == _CONFTEST
            or (_under(path, self.settings.tests) and not _is_test(path, self.settings.tests))
        }
        return {path: _read(self.root, path) for path in sorted(paths | set(extra))}

    def _reach(self, conftest: str, affected: frozenset[str]) -> bool:
        """Select what a conftest the change reaches can affect; ``False`` once it gave up with a reason.

        A conftest reached through an ordinary import selects the tests under its own directory, unless it covers a
        whole tests root or defines a hook (some hooks are not scoped to a directory): then everything. Reached only
        through modules it names in ``pytest_plugins``, it selects the tests that use those modules' fixtures, plus the
        directory of an undecidable host (an autouse fixture, ...) that depends on one, when the conftest defines no
        hook, no conftest names a plugin outside the tests roots and each plugin is decidable (see
        :mod:`bricksmith.affected.fixtures`); otherwise, or when that directory covers a tests root, everything.
        """
        text = _read(self.root, conftest)
        names = plugin_names(parse(text))
        if names is None:
            self.reasons.append(f"{conftest} imports a changed module and its pytest_plugins cannot be read")
            return False
        plugins = {path for name in names for path in self.imports.modules.get(name, ())}
        through = self.imports.imports.get(conftest, frozenset()) & affected
        folder = PurePosixPath(conftest).parent
        if through - plugins or not through:
            if self._top(folder) or read_host(text).hooks:
                self.reasons.append(f"{conftest} imports a changed module")
                return False
            self.tests |= {test.path for test in self.test_files if PurePosixPath(test.path).is_relative_to(folder)}
        reached = sorted(through & plugins)
        return not reached or self._reach_plugins(conftest, text, reached)

    def _reach_plugins(self, conftest: str, text: str, reached: Sequence[str]) -> bool:
        """Select the users of the fixtures of the ``reached`` plugins of ``conftest``; ``False`` once it gave up."""
        why = "the conftest defines a pytest hook" if read_host(text).hooks else self._plugin_outside_tests()
        if why:
            self.reasons.append(f"{conftest} imports a changed module through pytest_plugins: {why}")
            return False
        fixtures: set[str] = set()
        for plugin in reached:
            host = read_host(_read(self.root, plugin))
            why = host.undecidable or ("it defines a pytest hook" if host.hooks else "")
            if why:
                self.reasons.append(f"{conftest} imports a changed module through plugin {plugin}: {why}")
                return False
            fixtures |= host.names
        if not fixtures:
            return True
        tests = {test.path: test.text for test in self.test_files}
        users = fixture_users(fixtures, self._hosts(reached), tests)
        top = sorted(path for path in users.folders if self._top(PurePosixPath(path)))
        if top:
            self.reasons.append(f"{conftest} imports a changed module: an undecidable fixture host in {top[0]} uses it")
            return False
        self.tests |= users.tests
        for path in users.folders:
            self.tests |= {test.path for test in self.test_files if PurePosixPath(test.path).is_relative_to(path)}
        return True

    def _plugin_outside_tests(self) -> str:
        """Return why a conftest's plugin is a fixture host the selection never reads (outside the tests roots)."""
        for conftest in sorted(path for path in self.imports.paths if PurePosixPath(path).name == _CONFTEST):
            names = plugin_names(parse(_read(self.root, conftest)))
            if names is None:
                return f"the pytest_plugins of {conftest} cannot be read"
            for name in names:
                outside = [path for path in self.imports.modules.get(name, ()) if not _under(path, self.settings.tests)]
                if outside:
                    return f"{conftest} names the plugin {outside[0]} outside the tests roots"
        return ""


def _downstream(graph: TaskGraph, seeds: set[str]) -> set[str]:
    consumers: dict[str, set[str]] = {}
    for edge in graph.edges:
        if edge.producer:
            consumers.setdefault(edge.producer, set()).add(edge.consumer)
    seen = set(seeds)
    queue = deque(seeds)
    while queue:
        for consumer in consumers.get(queue.popleft(), ()):
            if consumer not in seen:
                seen.add(consumer)
                queue.append(consumer)
    return seen


def _exec_file(root: Path, name: str, number: int) -> dict[str, object] | str:
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path.suffix != ".py" or not path.is_file():
        return "dashboard entries are existing .py files inside the project"
    module_name = f"_bricksmith_affected_{number}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        return "the file cannot be imported"
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - project code: any failure is a finding, never a crash
        return f"importing the file failed: {type(error).__name__}: {error}"
    finally:
        sys.modules.pop(module_name, None)
    return dict(vars(module))


def _dashboards(root: Path, files: Sequence[str], findings: list[str]) -> list[tuple[str, str, frozenset[str]]]:
    """Return ``(name, file, placeholders)`` for every module-level dashboard declared in ``files``."""
    from bricksmith.dashboards.model import Dashboard  # noqa: PLC0415 - only when dashboards are declared
    from bricksmith.dashboards.render import placeholders  # noqa: PLC0415

    found: list[tuple[str, str, frozenset[str]]] = []
    for number, name in enumerate(files):
        loaded = _exec_file(root, name, number)
        if isinstance(loaded, str):
            findings.append(f"{name}: {loaded}")
            continue
        for variable, value in sorted(loaded.items()):
            if isinstance(value, Dashboard):
                names = frozenset(item for dataset in value.datasets for item in placeholders(dataset.sql))
                found.append((f"{name}:{variable}", name, names))
    return found


def _genie(root: Path, findings: list[str]) -> list[tuple[str, str, frozenset[str]]]:
    """Return ``(key, file, sources)`` for every declared Genie space; sources are task ids and identifiers."""
    from bricksmith.dab.genie import load_specs  # noqa: PLC0415 - only when the selection runs
    from bricksmith.dab.jobs import Findings  # noqa: PLC0415
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415

    found: list[tuple[str, str, frozenset[str]]] = []
    for name in load_settings(root).genie_spaces:
        collected = Findings()
        specs = load_specs(root, [name], collected)
        findings += [f"{item.subject}: {item.message}" for item in collected.items]
        for spec in specs:
            sources = frozenset(item for source in spec.sources for item in (source.task, source.identifier) if item)
            found.append((spec.key, name, sources))
    return found


def spaces_reading(root: Path | str, tables: Iterable[str]) -> tuple[str, ...]:
    """Return the keys of the declared Genie spaces whose sources read one of ``tables``, to re-benchmark them.

    A source (a task id or a table identifier) matches a changed table by its full name or by its last part, so a
    physical name and its logical task id both reach the space; backticks are ignored. Offline: nothing is queried.
    """
    changed = {name.replace("`", "").strip().lower() for name in tables if name.strip()}
    names = changed | {name.rsplit(".", 1)[-1] for name in changed}
    chosen: set[str] = set()
    for key, _file, sources in _genie(Path(root).resolve(), []):
        for source in sources:
            text = source.replace("`", "").lower()
            if text in names or text.rsplit(".", 1)[-1] in names:
                chosen.add(key)
    return tuple(sorted(chosen))


def _named(text: str, terms: Iterable[str]) -> bool:
    return any(term in text for term in terms)


def select_from(
    root: Path | str,
    changes: ChangeSet,
    files: Sequence[str],
    settings: AffectedSettings,
    description: ProjectDescription | None = None,
) -> AffectedReport:
    """Map ``changes`` to what they affect in the project under ``root``, whose files are ``files``.

    A ``description`` replaces task discovery: the graph comes from it and no task module is imported.
    """
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - discovery only when the selection runs

    project = Path(root).resolve()
    selection = _Selection(project, changes, files, settings)
    affected = selection.run()
    everything = bool(selection.reasons)
    findings = selection.findings
    if description is None:
        graph = load_graph(project)
    else:
        from bricksmith.description.graph import graph_from_description  # noqa: PLC0415 - only for a description

        graph = graph_from_description(description)
        unplaced = sorted(task.id for task in description.tasks if task.path is None)
        if unplaced:
            findings.append(
                f"{len(unplaced)} described task(s) have no path, so no changed file selects them directly: "
                + ", ".join(unplaced)
            )
    spaces = _genie(project, findings)
    dashboards = _dashboards(project, settings.dashboards, findings)
    if everything:
        tasks = {node.id for node in graph.tasks}
    else:
        tasks = _downstream(graph, {node.id for node in graph.tasks if node.path in affected})
    outputs = {output for output in graph.outputs if set(output.producers) & tasks}
    logical = {output.name for output in outputs} | {output.name.rsplit(".", 1)[-1] for output in outputs}
    physical = {output.physical for output in outputs}
    terms = {_TERM.sub("", task) for task in tasks} | {output.name for output in outputs}
    changed = set(changes.paths)
    chosen_spaces = sorted(
        key for key, name, sources in spaces if everything or name in affected or sources & (tasks | physical)
    )
    chosen_dashboards = sorted(
        key for key, name, names in dashboards if everything or name in affected or names & logical
    )
    docs = set(selection.docs)
    for path in selection.doc_files:
        if path in docs or everything:
            docs.add(path)
            continue
        text = _read(project, path)
        if any(_matches(item, _resources(text)) for item in changed) or (terms and _named(text, terms)):
            docs.add(path)
    tests = set(selection.tests)
    for test in selection.test_files:
        if everything or test.path in affected or (terms and _named(test.text, terms)):
            tests.add(test.path)
    return AffectedReport(
        base=changes.base,
        merge_base=changes.merge_base,
        changed=changes.paths,
        outside=changes.outside,
        everything=everything,
        reasons=tuple(selection.reasons),
        tasks=tuple(sorted(tasks)),
        genie_spaces=tuple(chosen_spaces),
        dashboards=tuple(chosen_dashboards),
        docs=tuple(sorted(docs)),
        tests=tuple(sorted(tests)),
        test_roots=settings.tests,
        findings=tuple(findings),
    )


def select_affected(
    root: Path | str,
    base: str,
    settings: AffectedSettings | None = None,
    description: ProjectDescription | None = None,
) -> AffectedReport:
    """Select what the working tree under ``root`` affects against the merge base of ``base`` and ``HEAD``.

    Each changed path is classified in this order: an ``ignore`` glob selects nothing; ``bricksmith.toml``,
    ``pyproject.toml``, ``uv.lock``, a ``conftest.py`` or a ``global`` glob selects everything, as does a deleted
    module; a Python file selects the files that import it, transitively (a ``conftest.py`` it reaches selects the
    tests under the conftest's directory, or the users of the fixtures of the ``pytest_plugins`` module it reaches,
    and everything when the conftest covers a whole tests root, defines a hook or the plugin cannot be read
    statically); a file under a docs root selects that doc;
    a file under a tests root selects the tests of its folder; a file inside a Python package counts as a change of
    the package; a file a test names selects that test; anything else selects everything. With a ``description`` the
    tasks come from it instead of discovery.
    """
    project = Path(root).resolve()
    chosen = settings if settings is not None else load_affected_settings(project)
    return select_from(project, changed_paths(project, base), project_files(project), chosen, description)


__all__ = [
    "ALWAYS_EVERYTHING",
    "AffectedReport",
    "AffectedSettings",
    "glob_pattern",
    "load_affected_settings",
    "select_affected",
    "select_from",
    "spaces_reading",
]
