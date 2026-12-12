"""Static discovery: read task classes and literal reads from source, never importing it."""

from __future__ import annotations

import ast
import fnmatch
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.tasks import cost_usage, genie_usage, models, monitors, tables, workflow
from bricksmith.tasks.base import BUILTIN_BASES, MIXINS, Task, declare
from bricksmith.tasks.declaration import DATA, EXTERNAL, READ_METHODS, TEMPORAL, TaskDeclaration, snake_case
from bricksmith.tasks.diagnostics import ERROR, INFO, WARNING, Diagnostic
from bricksmith.tasks.sqltext import DYNAMIC

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from bricksmith.tasks.project import Project

#: The modules whose classes register the built-in bases in ``BUILTIN_BASES`` when imported.
BUILTIN_MODULES = (cost_usage, genie_usage, models, monitors, tables, workflow)

DECLARED = "declared"
INFERRED = "inferred"
_BRICKSMITH = "bricksmith"
_DECLARATION_MODULE = "bricksmith.tasks"
_IDENTITY_FIELDS = frozenset({"name", "outputs", "variants"})
_ENTRY_METHODS = ("run", "build")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SCOPE_DEPTH = 3
_SQL_STRATEGIES = frozenset({"view", "materialized_view", "function"})
_TEXT_METHODS = frozenset({"strip", "lstrip", "rstrip", "format", "format_map", "lower", "upper", "replace"})
type _Function = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True, order=True)
class ReadSite:
    """One read of a task: what is referenced, how, and whether it was declared or inferred."""

    reference: str
    kind: str
    provenance: str
    path: str
    line: int


@dataclass(frozen=True, order=True)
class SqlSite:
    """The literal SQL text a SQL object's ``build`` returns, and where it is written."""

    text: str
    path: str
    line: int


@dataclass(frozen=True)
class TaskDefinition:
    """A discovered task: its declaration, logical scope, source location and every known read."""

    catalog: str
    schema: str
    declaration: TaskDeclaration
    cls: str
    path: str
    line: int
    reads: tuple[ReadSite, ...] = ()
    sql: tuple[SqlSite, ...] = ()

    @property
    def qualified_name(self) -> str:
        """Return ``catalog.schema.task``, the identity before parameter variants."""
        return f"{self.catalog}.{self.schema}.{self.declaration.name}"


@dataclass(frozen=True)
class Discovery:
    """Everything found in a project: task definitions, diagnostics and the files parsed."""

    definitions: tuple[TaskDefinition, ...]
    diagnostics: tuple[Diagnostic, ...]
    files: tuple[str, ...]


@dataclass
class _Module:
    path: Path
    relative: str
    tree: ast.Module
    functions: dict[str, _Function] = field(default_factory=dict)
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)
    builtins: dict[str, str] = field(default_factory=dict)
    bricksmith_modules: set[str] = field(default_factory=set)
    bricksmith_names: set[str] = field(default_factory=set)
    imported_names: dict[str, tuple[Path, str]] = field(default_factory=dict)
    imported_modules: dict[str, Path] = field(default_factory=dict)


@dataclass
class _Found:
    sites: set[ReadSite] = field(default_factory=set)
    dynamic: set[tuple[str, int]] = field(default_factory=set)
    unfollowed: set[tuple[str, int, str]] = field(default_factory=set)


@dataclass
class _Chain:
    """A class resolved along its bases: the nearest built-in base, its mixins and what the chain assigns."""

    base: type[Task] | None = None
    mixins: list[type[Task]] = field(default_factory=list)
    assigned: dict[str, tuple[_Module, ast.expr]] = field(default_factory=dict)
    methods: dict[str, tuple[_Module, _Function]] = field(default_factory=dict)
    lineage: dict[str, list[tuple[_Module, _Function]]] = field(default_factory=dict)
    unfollowed: list[tuple[_Module, ast.expr]] = field(default_factory=list)
    consistent: bool = True


type _Node = tuple[_Module, ast.ClassDef] | type[Task]


@dataclass(frozen=True)
class _Linear:
    """A class's linearization (itself first), the bases left out and whether C3 could order them."""

    order: tuple[_Node, ...]
    unfollowed: list[tuple[_Module, ast.expr]]
    consistent: bool = True


def _identity(node: _Node) -> object:
    return node if isinstance(node, type) else (node[0].path, node[1].name)


def _c3(sequences: list[list[_Node]]) -> list[_Node] | None:
    """Merge linearizations as Python's C3 does; ``None`` when no consistent order exists."""
    pending = [sequence for sequence in sequences if sequence]
    result: list[_Node] = []
    while pending:
        tails = {_identity(item) for sequence in pending for item in sequence[1:]}
        head = next((sequence[0] for sequence in pending if _identity(sequence[0]) not in tails), None)
        if head is None:
            return None
        result.append(head)
        pending = [s[1:] if _identity(s[0]) == _identity(head) else s for s in pending]
        pending = [sequence for sequence in pending if sequence]
    return result


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return None if base is None else f"{base}.{node.attr}"
    return None


def _assigned(node: ast.stmt) -> tuple[str, ast.expr] | None:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id, node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return node.target.id, node.value
    return None


def _builtin(name: str) -> type[Task] | None:
    return BUILTIN_BASES.get(name)


def _within(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def _positional(function: _Function) -> list[str]:
    return [arg.arg for arg in (*function.args.posonlyargs, *function.args.args)]


def _text(node: ast.expr, names: Mapping[str, str]) -> str | None:
    """Return the text ``node`` evaluates to when it is literal, with computed parts as ``DYNAMIC``.

    Handles string constants, f-strings, concatenation, ``%`` formatting, the common text methods
    (``strip``, ``format``, ...), ``textwrap.dedent`` and names bound to such text.
    """
    result: str | None = None
    if isinstance(node, ast.Constant):
        result = node.value if isinstance(node.value, str) else None
    elif isinstance(node, ast.Name):
        result = names.get(node.id)
    elif isinstance(node, ast.JoinedStr):
        parts = [_text(item, names) if isinstance(item, ast.Constant) else DYNAMIC for item in node.values]
        result = "".join(part or "" for part in parts)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        left = _text(node.left, names)
        right = _text(node.right, names) if isinstance(node.op, ast.Add) else ""
        result = None if left is None or right is None else left + right
    elif isinstance(node, ast.Call):
        result = _call_text(node, names)
    return result


def _call_text(node: ast.Call, names: Mapping[str, str]) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in _TEXT_METHODS:
        return _text(func.value, names)
    if _dotted(func) in {"dedent", "textwrap.dedent", "inspect.cleandoc"} and node.args:
        return _text(node.args[0], names)
    return None


def _bound_texts(body: list[ast.stmt], names: dict[str, str]) -> dict[str, str]:
    """Add the simple ``name = <literal text>`` bindings of ``body`` (one assignment per name) to ``names``."""
    result = dict(names)
    for statement in body:
        assigned = _assigned(statement)
        if assigned is not None:
            value = _text(assigned[1], result)
            if value is not None:
                result[assigned[0]] = value
    return result


class _Scanner:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.root = project.root.resolve()
        self.diagnostics: list[Diagnostic] = []
        self._modules: dict[Path, _Module | None] = {}
        self._chains: dict[tuple[Path, str], _Chain] = {}
        self._linear: dict[tuple[Path, str], _Linear] = {}

    def relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def report(self, code: str, severity: str, subject: str, message: str, where: tuple[str, int]) -> None:
        self.diagnostics.append(Diagnostic(code, severity, subject, message, *where))

    # -- modules and imports -------------------------------------------------------------------

    def load(self, path: Path) -> _Module | None:
        path = path.resolve()
        if path not in self._modules:
            self._modules[path] = self._parse(path)
        return self._modules[path]

    def _parse(self, path: Path) -> _Module | None:
        if not path.is_file() or not path.is_relative_to(self.root):
            return None
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError, OSError):
            return None
        module = _Module(path=path, relative=self.relative(path), tree=tree)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                module.functions[node.name] = node
            elif isinstance(node, ast.ClassDef):
                module.classes[node.name] = node
            elif isinstance(node, ast.Import):
                self._plain_import(module, node)
            elif isinstance(node, ast.ImportFrom):
                self._from_import(module, node)
        return module

    def _plain_import(self, module: _Module, node: ast.Import) -> None:
        for alias in node.names:
            if _within(alias.name, _BRICKSMITH):
                if _within(alias.name, _DECLARATION_MODULE):
                    module.bricksmith_modules.add(alias.asname or alias.name)
                module.bricksmith_names.add(alias.asname or alias.name.split(".", 1)[0])
                continue
            found = self._module_file(self.root.joinpath(*alias.name.split(".")))
            if found is not None:
                module.imported_modules[alias.asname or alias.name] = found

    def _from_import(self, module: _Module, node: ast.ImportFrom) -> None:
        name = node.module or ""
        if node.level == 0 and _within(name, _BRICKSMITH):
            for alias in node.names:
                local = alias.asname or alias.name
                if name == _BRICKSMITH and alias.name == "tasks":
                    module.bricksmith_modules.add(local)
                elif _within(name, _DECLARATION_MODULE) and _builtin(alias.name) is not None:
                    module.builtins[local] = alias.name
                else:
                    module.bricksmith_names.add(local)
            return
        base = self.root if node.level == 0 else module.path.parent
        for _ in range(node.level - 1):
            base = base.parent
        for part in name.split("."):
            base = base / part if part else base
        for alias in node.names:
            local = alias.asname or alias.name
            submodule = self._module_file(base / alias.name)
            owner = self._module_file(base)
            if submodule is not None:
                module.imported_modules[local] = submodule
            elif owner is not None:
                module.imported_names[local] = (owner, alias.name)

    @staticmethod
    def _module_file(base: Path) -> Path | None:
        for candidate in (base.with_name(base.name + ".py"), base / "__init__.py"):
            if candidate.is_file():
                return candidate
        return None

    def _lookup(self, module: _Module, func: ast.expr) -> tuple[_Module, str] | None:
        """Return the module defining the name ``func`` refers to, and the name there."""
        if isinstance(func, ast.Name):
            if func.id in module.functions or func.id in module.classes:
                return module, func.id
            if func.id in module.imported_names:
                path, name = module.imported_names[func.id]
                other = self.load(path)
                return (other, name) if other is not None else None
            return None
        dotted = _dotted(func)
        if dotted is None or "." not in dotted:
            return None
        owner, name = dotted.rsplit(".", 1)
        path = module.imported_modules.get(owner)
        other = self.load(path) if path is not None else None
        return (other, name) if other is not None else None

    def _callee(self, module: _Module, func: ast.expr) -> tuple[_Module, _Function] | None:
        found = self._lookup(module, func)
        if found is None or found[1] not in found[0].functions:
            return None
        return found[0], found[0].functions[found[1]]

    # -- class resolution ----------------------------------------------------------------------

    def _bricksmith_base(self, module: _Module, expression: ast.expr) -> type[Task] | None:
        dotted = _dotted(expression)
        if dotted is None:
            return None
        if dotted in module.builtins:
            return _builtin(module.builtins[dotted])
        owner, _, name = dotted.rpartition(".")
        return _builtin(name) if owner in module.bricksmith_modules else None

    def linearize(
        self, module: _Module, node: ast.ClassDef, resolving: frozenset[tuple[Path, str]] = frozenset()
    ) -> _Linear:
        """Return the C3 linearization of ``node`` over the parsed classes and the built-in bases.

        Bases that cannot be followed are left out and listed; built-in bases contribute their real MRO.
        """
        key = (module.path, node.name)
        if key in self._linear:
            return self._linear[key]
        unfollowed: list[tuple[_Module, ast.expr]] = []
        sequences: list[list[_Node]] = []
        direct: list[_Node] = []
        consistent = True
        for expression in node.bases:
            builtin = self._bricksmith_base(module, expression)
            if builtin is not None:
                sequences.append([item for item in builtin.__mro__ if item is not object])
                direct.append(builtin)
                continue
            found = self._lookup(module, expression)
            if found is None or found[1] not in found[0].classes or (found[0].path, found[1]) in resolving:
                unfollowed.append((module, expression))
                continue
            parent = self.linearize(found[0], found[0].classes[found[1]], resolving | {key})
            sequences.append(list(parent.order))
            direct.append(parent.order[0])
            unfollowed.extend(parent.unfollowed)
            consistent = consistent and parent.consistent
        merged = _c3([*sequences, direct])
        result = _Linear(((module, node), *(merged or ())), unfollowed, consistent=consistent and merged is not None)
        self._linear[key] = result
        return result

    def chain(self, module: _Module, node: ast.ClassDef) -> _Chain:
        """Resolve ``node`` along its C3 linearization: each class's own body, nearest class first."""
        key = (module.path, node.name)
        if key in self._chains:
            return self._chains[key]
        linear = self.linearize(module, node)
        builtins = [item for item in linear.order if isinstance(item, type)]
        result = _Chain(
            base=next((item for item in builtins if item not in MIXINS), None),
            mixins=[item for item in builtins if item in MIXINS],
            unfollowed=linear.unfollowed,
            consistent=linear.consistent,
        )
        for item in reversed(linear.order):
            if isinstance(item, type):
                for name in vars(item):
                    result.assigned.pop(name, None)
                    result.methods.pop(name, None)
                    result.lineage.pop(name, None)
                continue
            owner, cls = item
            for statement in cls.body:
                assigned = _assigned(statement)
                if assigned is not None:
                    result.assigned[assigned[0]] = (owner, assigned[1])
                    result.methods.pop(assigned[0], None)
                elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    result.methods[statement.name] = (owner, statement)
                    result.lineage.setdefault(statement.name, []).insert(0, (owner, statement))
                    result.assigned.pop(statement.name, None)
        self._chains[key] = result
        return result

    # -- read inference ------------------------------------------------------------------------

    def infer(  # noqa: PLR0913 - the function, what is bound in it and where findings go
        self,
        module: _Module,
        function: _Function,
        context: frozenset[str],
        found: _Found,
        seen: set[object],
        *,
        methods: Mapping[str, tuple[_Module, _Function]] | None = None,
        lineage: Mapping[str, list[tuple[_Module, _Function]]] | None = None,
    ) -> None:
        """Collect literal context reads in ``function`` and in resolvable helpers given the context.

        With ``methods``, ``function`` is a method: its first parameter is the instance and
        ``self.<method>(...)`` calls are followed into the class chain, and ``super().<method>(...)``
        calls into the next class that defines the method (``lineage`` lists each method's definitions,
        nearest class first).
        """
        key = (module.path, function.lineno, function.name, context)
        if key in seen or not context:
            return
        seen.add(key)
        positional = _positional(function)
        instance = positional[0] if methods is not None and positional else None
        names = set(context)
        for node in ast.walk(function):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in names:
                names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in names:
                self._read_call(module, node, func.attr, found)
                continue
            positions = [i for i, arg in enumerate(node.args) if isinstance(arg, ast.Name) and arg.id in names]
            keywords = [k.arg for k in node.keywords if k.arg and isinstance(k.value, ast.Name) and k.value.id in names]
            if not positions and not keywords:
                continue
            method = (
                methods.get(func.attr)
                if methods is not None
                and isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == instance
                else None
            )
            upper = self._super_callee(function, func, lineage) if methods is not None else None
            callee = method or upper or self._callee(module, func)
            if upper is not None:
                method = upper
            if callee is None:
                found.unfollowed.add((module.relative, node.lineno, _dotted(func) or "<expression>"))
                continue
            arguments = callee[1].args
            parameters = _positional(callee[1])[1 if method else 0 :]
            accepted = {*parameters, *(arg.arg for arg in arguments.kwonlyargs)}
            bound = {parameters[i] for i in positions if i < len(parameters)} | {k for k in keywords if k in accepted}
            self.infer(
                callee[0],
                callee[1],
                frozenset(bound),
                found,
                seen,
                methods=methods if method else None,
                lineage=lineage if method else None,
            )

    @staticmethod
    def _super_callee(
        function: _Function,
        func: ast.expr,
        lineage: Mapping[str, list[tuple[_Module, _Function]]] | None,
    ) -> tuple[_Module, _Function] | None:
        """Return the next definition of the method after ``function`` when ``func`` is ``super().<method>``."""
        if not (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Call)
            and isinstance(func.value.func, ast.Name)
            and func.value.func.id == "super"
            and not func.value.args
            and lineage is not None
        ):
            return None
        stack = lineage.get(func.attr, [])
        position = next((i for i, item in enumerate(stack) if item[1] is function), None)
        if position is None or position + 1 >= len(stack):
            return None
        return stack[position + 1]

    @staticmethod
    def _read_call(module: _Module, node: ast.Call, method: str, found: _Found) -> None:
        kind = READ_METHODS.get(method)
        if kind is None:
            return
        named = [keyword.value for keyword in node.keywords if keyword.arg == "name"]
        argument = node.args[0] if node.args else (named[0] if named else None)
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str) and argument.value:
            found.sites.add(ReadSite(argument.value, kind, INFERRED, module.relative, node.lineno))
        else:
            found.dynamic.add((module.relative, node.lineno))

    # -- declarations --------------------------------------------------------------------------

    def _declaration(
        self, module: _Module, node: ast.ClassDef, chain: _Chain, base: type[Task]
    ) -> TaskDeclaration | None:
        subject = f"{module.relative}:{node.name}"
        fields = (*base.declaration_fields, *(item for mixin in chain.mixins for item in mixin.mixin_fields))
        values: dict[str, object] = {item: getattr(base, item, None) for item in fields}
        usable = True
        for item in fields:
            if item not in chain.assigned:
                continue
            owner, expression = chain.assigned[item]
            try:
                values[item] = ast.literal_eval(expression)
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                usable = usable and item not in _IDENTITY_FIELDS
                message = f"{item} is not a literal, so it cannot be read without running the module"
                self.report("non_literal_declaration", ERROR, subject, message, (owner.relative, expression.lineno))
        if not usable:
            return None
        try:
            return base.expand(declare(base, chain.mixins, snake_case(node.name), values), self.root)
        except ValidationError as error:
            self.report("invalid_declaration", ERROR, subject, error.message, (module.relative, node.lineno))
            return None

    def _scope(self, module: _Module) -> tuple[str, str] | None:
        parts = module.path.relative_to(self.project.catalogs_path.resolve()).parts
        if len(parts) < _SCOPE_DEPTH or not all(_IDENTIFIER.fullmatch(part) for part in parts[:2]):
            return None
        return parts[0], parts[1]

    @staticmethod
    def _task_like(node: ast.ClassDef) -> bool:
        fields = {*Task.declaration_fields, "abstract"}
        for statement in node.body:
            assigned = _assigned(statement)
            if (assigned is not None and assigned[0] in fields) or (
                isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name in _ENTRY_METHODS
            ):
                return True
        return False

    def _needs_bases(self, module: _Module, node: ast.ClassDef, chain: _Chain) -> bool:
        """Whether an unfollowed base hides part of a task, not a plain helper over a third-party class.

        That is when the chain reaches a bricksmith base (directly or through a name imported from
        bricksmith), or when the class looks like a task and so does a project base it follows.
        """
        if chain.base is not None or any(
            (_dotted(expression) or "").split(".", 1)[0] in owner.bricksmith_names
            for owner, expression in chain.unfollowed
        ):
            return True
        parents = [item[1] for item in self.linearize(module, node).order[1:] if not isinstance(item, type)]
        return self._task_like(node) and any(self._task_like(parent) for parent in parents)

    def definitions(self, module: _Module) -> Iterator[TaskDefinition]:
        for node in module.classes.values():
            subject = f"{module.relative}:{node.name}"
            chain = self.chain(module, node)
            if not chain.consistent:
                message = "the bases have no consistent method resolution order, so Python cannot create the class"
                self.report("invalid_declaration", ERROR, subject, message, (module.relative, node.lineno))
                continue
            if chain.unfollowed and self._needs_bases(module, node, chain):
                for owner, expression in chain.unfollowed:
                    base = _dotted(expression) or ast.unparse(expression)
                    message = (
                        f"the base {base} cannot be followed without importing it; derive from a bricksmith base "
                        "or a class defined in the project (same module, relative or project import)"
                    )
                    self.report("unfollowed_base", ERROR, subject, message, (owner.relative, expression.lineno))
                continue
            if chain.base is None or self._abstract(module, node, subject):
                continue
            declaration = self._declaration(module, node, chain, chain.base)
            scope = self._scope(module)
            if scope is None:
                message = "a task file must live under <catalog>/<schema>/ with identifier folder names"
                self.report("invalid_scope", ERROR, subject, message, (module.relative, 0))
            if declaration is None or scope is None:
                continue
            yield self._definition(module, node, chain, declaration, scope)

    def _abstract(self, module: _Module, node: ast.ClassDef, subject: str) -> bool:
        for statement in node.body:
            assigned = _assigned(statement)
            if assigned is None or assigned[0] != "abstract":
                continue
            try:
                value = ast.literal_eval(assigned[1])
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                value = None
            if not isinstance(value, bool):
                message = "abstract must be the literal True or False"
                self.report("invalid_declaration", ERROR, subject, message, (module.relative, statement.lineno))
                return True
            return value
        return False

    def _definition(
        self,
        module: _Module,
        node: ast.ClassDef,
        chain: _Chain,
        declaration: TaskDeclaration,
        scope: tuple[str, str],
    ) -> TaskDefinition:
        where = (module.relative, node.lineno)
        sites = {ReadSite(name, DATA, DECLARED, *where) for name in declaration.reads}
        sites |= {ReadSite(name, EXTERNAL, DECLARED, *where) for name in declaration.external}
        sites |= {ReadSite(name, TEMPORAL, DECLARED, *where) for name in declaration.state}
        covered = bool(sites)
        found = _Found()
        seen: set[object] = set()
        for entry in _ENTRY_METHODS:
            if entry in chain.methods:
                owner, method = chain.methods[entry]
                self.infer(
                    owner,
                    method,
                    frozenset(_positional(method)[1:2]),
                    found,
                    seen,
                    methods=chain.methods,
                    lineage=chain.lineage,
                )
        subject = f"{scope[0]}.{scope[1]}.{declaration.name}"
        for path, line in sorted(found.dynamic):
            message = (
                "a read name is computed at run time; it is assumed to be covered by the declared reads"
                if covered
                else "a read name is computed at run time and the task declares no reads; "
                "declare it with reads, external or state"
            )
            self.report("dynamic_read", INFO if covered else ERROR, subject, message, (path, line))
        for path, line, name in sorted(found.unfollowed):
            message = f"the context is passed to {name}, which discovery cannot follow; declare the reads it performs"
            self.report("unfollowed_helper", INFO if covered else WARNING, subject, message, (path, line))
        return TaskDefinition(
            catalog=scope[0],
            schema=scope[1],
            declaration=declaration,
            cls=node.name,
            path=module.relative,
            line=node.lineno,
            reads=tuple(sorted(sites | found.sites)),
            sql=self._sql(chain),
        )

    @staticmethod
    def _sql(chain: _Chain) -> tuple[SqlSite, ...]:
        """Collect the literal SQL of a SQL object: what ``build`` returns, or a metric view's literal sources."""
        strategy = getattr(chain.base, "write_strategy", "") if chain.base is not None else ""
        if strategy == "metric_view":
            return _metric_sql(chain)
        if strategy not in _SQL_STRATEGIES or "build" not in chain.methods:
            return ()
        owner, method = chain.methods["build"]
        constants = _bound_texts(
            [item for item in owner.tree.body if isinstance(item, (ast.Assign, ast.AnnAssign))], {}
        )
        names = _bound_texts([item for item in ast.walk(method) if isinstance(item, ast.stmt)], constants)
        sites = {
            SqlSite(text, owner.relative, node.lineno)
            for node in ast.walk(method)
            if isinstance(node, ast.Return) and node.value is not None
            for text in [_text(node.value, names)]
            if text
        }
        return tuple(sorted(sites))


def _as_query(source: str) -> str:
    """Return ``source`` as a query: a bare table name becomes ``SELECT * FROM <name>``."""
    words = source.split(None, 1)
    return (
        source
        if not words or words[0].lower().lstrip("(") in {"select", "with", "from", ""}
        else f"SELECT * FROM {source.strip()}"  # noqa: S608 - analysed, never executed
    )


def _metric_sql(chain: _Chain) -> tuple[SqlSite, ...]:
    """Return the literal ``source`` and join ``source`` text of a metric view.

    ``source_output`` and join ``output`` are task outputs the run resolves, so they are not SQL text.
    """
    sites: list[SqlSite] = []

    def literal(name: str) -> tuple[_Module, ast.expr, object] | None:
        if name not in chain.assigned:
            return None
        owner, expression = chain.assigned[name]
        try:
            return owner, expression, ast.literal_eval(expression)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return None

    found = literal("source")
    if found is not None and isinstance(found[2], str) and not literal("source_output"):
        sites.append(SqlSite(_as_query(found[2]), found[0].relative, found[1].lineno))
    found = literal("joins")
    if found is not None and isinstance(found[2], (list, tuple)):
        sites.extend(
            SqlSite(_as_query(join["source"]), found[0].relative, found[1].lineno)
            for join in found[2]
            if isinstance(join, dict) and isinstance(join.get("source"), str) and "output" not in join
        )
    return tuple(sorted(sites))


def _candidates(project: Project) -> Iterator[Path]:
    base = project.catalogs_path
    for path in sorted(base.rglob("*.py")):
        parts = path.relative_to(base).parts
        relative = path.relative_to(project.root).as_posix()
        hidden = any(part.startswith(".") or part == "__pycache__" for part in parts)
        if not hidden and not any(fnmatch.fnmatchcase(relative, pattern) for pattern in project.exclude):
            yield path


def discover(project: Project) -> Discovery:
    """Find every task class under the project's catalogs root by parsing source files.

    Only files defining a class are parsed. Exclusions are glob patterns matched against
    the path relative to the project root (``*`` also crosses ``/``).
    """
    scanner = _Scanner(project)
    definitions: list[TaskDefinition] = []
    files: list[str] = []
    if not project.catalogs_path.is_dir():
        return Discovery((), (), ())
    for path in _candidates(project):
        relative = path.relative_to(project.root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            text = "class"
        if "class" not in text:
            continue
        files.append(relative)
        module = scanner.load(path)
        if module is None:
            scanner.report(
                "unreadable_module", ERROR, relative, "the file could not be parsed as Python", (relative, 0)
            )
            continue
        definitions.extend(scanner.definitions(module))
    definitions.sort(key=lambda item: (item.qualified_name, item.path, item.line))
    return Discovery(tuple(definitions), tuple(sorted(set(scanner.diagnostics))), tuple(files))
