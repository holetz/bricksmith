---
type: how-to
title: "Select what a diff affects"
description: "How to map the files a branch changed to the deployment units it reaches and to the tasks downstream of them, the Genie spaces, dashboards and docs that read those tasks, and the test files that cover them, and what makes the selection fall back to everything."
resource: "src/bricksmith/affected/**"
timestamp: "2026-12-07T00:30:00-03:00"
audience: both
authority: current
---

# Select what a diff affects

`bricksmith tasks affected --base REF` reads the working tree against the merge base of `REF` and `HEAD` (staged,
unstaged and untracked files count) and prints what that diff reaches: the tasks whose code changed and every task
downstream of them, the Genie spaces and dashboards that read an affected table, the docs that name one, and the test
files that import or name the changed code. It is offline and static: git, the Python syntax tree and the task graph;
nothing is imported from the project except the Genie space and dashboard declaration files, as `bundle validate`
already does.

```bash
bricksmith tasks affected --base origin/main            # a readable report
bricksmith tasks affected --base origin/main --json     # the full payload
bricksmith tasks affected --base origin/main --only tests   # one test file per line
bricksmith tasks list --affected --base origin/main     # the task list, filtered
```

A ref that does not resolve exits 4. The selection errs towards running more: a path no rule maps selects
everything, and the full suite stays the gate of record.

## How a changed path is classified

Each changed path, in this order:

1. an `ignore` glob selects nothing;
2. `bricksmith.toml`, `pyproject.toml`, `uv.lock`, any `conftest.py` or a `global` glob selects everything;
3. a deleted Python module selects everything (a deleted test file selects nothing);
4. a Python file selects itself and every file that imports it, transitively;
5. a file under a docs root selects that doc and the tests that name it;
6. a file under a tests root selects the tests of its folder and below;
7. a file inside a Python package counts as a change of that package's `__init__.py`, except a web asset (below);
8. a file a test names (its path, its file name, or a string equal to one of its leading folders) selects that test;
9. anything else selects everything, and the report says which path did it.

A web asset is a file that is not Python under a `static` directory of a package, in a project where some module
calls `StaticFiles(`. It counts as a change of the modules that mount static files and of the modules that hold its
file name, not of the whole package, and it selects the tests that hold its file name or the string `static`. A file
name built at run time is not seen. With no `StaticFiles(` anywhere, rule 7 applies.

A changed module that a `conftest.py` imports, directly or not, selects what that conftest's fixtures can reach:

- a conftest below a tests root selects the tests under its own directory, since its fixtures are visible only there;
- a conftest at a tests root or above it (the root `tests/conftest.py`) selects everything;
- a conftest reached only through a module it names in `pytest_plugins` selects the tests that use that module's
  fixtures: the test files whose text holds a fixture name, also through a fixture of another conftest or fixture file
  that depends on one, and any file that asks `request.getfixturevalue` for a computed name;
- a fixture host (a conftest or a non-test file under a tests root) that depends on such a fixture and cannot be read
  statically, for example through an `autouse` fixture that runs without being named, selects every test of its own
  directory, and everything when that directory is a tests root, even when it only overrides a fixture it already
  mentions; a host unreadable only because it names `pytest_plugins` (not also `import *` or an autouse fixture) and
  declares no fixture adds nothing, since its plugins are hosts of their own;
- a conftest or plugin that defines a `pytest_*` hook (some hooks are not scoped to a directory; on the plugin path
  this includes the conftest that names the plugin), a plugin with an `autouse` fixture, a computed fixture name, an
  `import *` or its own `pytest_plugins`, a `pytest_plugins` that is not a literal list of names, and a
  `pytest_plugins` entry that resolves outside the tests roots (a fixture host the selection never reads) all select
  everything.

The fixtures are read with `ast`, never imported; every doubt selects more tests, never fewer.

Importing `a.b.c` also imports the `__init__.py` of `a` and `a.b`. A package that re-exports its submodules lazily
(a module `__getattr__`, PEP 562) declares those re-exports under `if TYPE_CHECKING:` in its `__init__.py`; the
selector reads them as re-exports, not imports. Importing a submodule then does not reach its siblings, importing a
re-exported name (`from a.b import name`) reaches the module that defines it, and binding the package itself
(`import a.b`, `from a import b`, `from a.b import *`) reaches every module it re-exports.

Two things a change does not travel through:

- **A second list of names.** A module reached only by its quoted name (a registry, a list of command groups) is
  loaded on demand. A change follows one such name; after that it follows imports, not another quoted name. So a
  change to a panel a registry names selects what imports the registry and the command line built on it, and stops at
  the list that names every command line. A change to the command line itself still reaches that list. A web asset
  has used its one step already. Quoted names in tests and `conftest.py` files are always followed. A test that runs
  such a command only through the list, without importing or naming its module, is not selected.
- **A type-only import.** The body of `if TYPE_CHECKING:` never runs, so it is not an edge (its `else` is, and the
  lazy re-exports above are read from it).

## What a selection reaches

- **Tasks.** A task whose file is among the affected modules, then every consumer downstream of it over every edge
  kind. Nothing upstream is selected.
- **Genie spaces.** The spaces declared in the files of `[bundle] genie_spaces` that name an affected task as a
  source, or a literal identifier equal to the physical name of an affected output, or whose file is affected.
- **Dashboards.** Every module-level `Dashboard` in the files of `[affected] dashboards`, named `<file>:<variable>`,
  whose dataset SQL holds a `{{placeholder}}` equal to the qualified or short logical name of an affected output, or
  whose file is affected.
- **Docs.** Markdown under the docs roots that changed, whose front matter `resource` glob matches a changed path, or
  whose text names an affected task id or qualified output name.
- **Tests.** Files named `test_*.py` or `*_test.py` under the tests roots that changed, are among the affected
  modules, or name an affected task id or qualified output name.

Python module names come from the `python_roots` (by default `src` and the project root), so `src/pkg/mod.py` is
`pkg.mod`. Import statements anywhere in a file count, relative ones and those inside functions included, and so does
a quoted string equal to a module name (the form `importlib.import_module("pkg.mod")` and plugin lists take). An
import built from a computed name is invisible; the fallback and the full suite cover it.

## Select from a project description

A project built on another task engine has no bricksmith task classes to discover. Pass its
[project description](project-description.md) and the tasks come from it instead:

```bash
bricksmith tasks affected --base origin/main --description project.json
bricksmith tasks list --affected --base origin/main --description project.json
```

A changed file selects the tasks whose `path` it is (or that import it), and everything downstream of them. A described
task with no `path` is never selected by a file; it is reported as a finding. Nothing is imported from the project's
task modules, and the result matches discovery on the same project.

## Name the deployment units a diff reaches

In a project with [deployment units](bundles-and-jobs.md#deployment-units), `--units` names the units the diff
reaches, so only those redeploy:

```bash
bricksmith tasks affected --base origin/main --units          # each unit and why
bricksmith tasks affected --base origin/main --units --json   # {"units": [{"name", "reasons"}], "everything", ...}
```

A unit is reached by:

- **task code** — a task it owns whose module changed or imports a changed module, directly or not. There is no
  downstream closure: a unit downstream reads tables, not code;
- **unit root** — a changed file under the unit's `root`;
- **Genie space** — a changed space file holding a space the unit owns;
- **version pin** — `bricksmith.toml` changed only in `units.<name>.version` values (compared with the merge base's
  file) reaches exactly those units.

Any other change to `bricksmith.toml`, and every path that makes the task selection fall back to everything, reaches
every unit with the reason. A changed task no single unit selects is reported as a finding. A project without units is
refused (exit 4): it is one bundle.

## Configure it

Everything is optional; the defaults are shown.

```toml
[affected]
docs = ["docs"]               # Markdown roots
tests = ["tests"]             # test roots
python_roots = ["src", "."]   # where module names start
dashboards = []               # Python files declaring module-level Dashboard values
global = []                   # globs whose change selects everything
ignore = []                   # globs whose change selects nothing
```

`--python-root`, `--docs` and `--tests` (each repeatable) override the table for one run, for a repository with no
`bricksmith.toml`.
