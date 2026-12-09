Package `__init__.py` files in `bricksmith` now import their submodules lazily (PEP 562), with every public name
unchanged, so importing one module no longer loads its siblings. `bricksmith tasks affected` reads lazy re-exports
declared under `if TYPE_CHECKING:` as re-exports rather than imports: a one-module change in `runner/` or `tasks/`
now selects about 40% of the test files instead of all of them.
