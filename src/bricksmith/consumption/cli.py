"""The ``consumption`` command group: ``consumption check`` runs the boundary rules offline."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.consumption.checks import Consumer, run_check, semantic_consumers
from bricksmith.consumption.config import load_config
from bricksmith.dab.genie import load_specs
from bricksmith.dab.jobs import Findings
from bricksmith.dab.spec import load_settings
from bricksmith.dashboards.model import Dashboard
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.governance.config import load_config as load_governance

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable

    from bricksmith.consumption.config import ConsumptionConfig
    from bricksmith.dab.genie import GenieSpaceSpec


def _dashboards(root: Path, files: Iterable[str]) -> list[Consumer]:
    base = root.resolve()
    consumers: list[Consumer] = []
    for number, name in enumerate(files):
        path = (base / name).resolve()
        if not path.is_relative_to(base) or path.suffix != ".py" or not path.is_file():
            msg = f"[consumption] dashboards: {name!r} is not an existing .py file inside the project"
            raise ConfigError(msg)
        module_name = f"_bricksmith_consumption_{number}"
        module_spec = importlib.util.spec_from_file_location(module_name, path)
        if module_spec is None or module_spec.loader is None:
            msg = f"[consumption] dashboards: {name!r} cannot be imported"
            raise ConfigError(msg)
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_name] = module
        try:
            module_spec.loader.exec_module(module)
        except Exception as error:
            msg = f"[consumption] dashboards: importing {name!r} failed: {type(error).__name__}: {error}"
            raise ConfigError(msg) from error
        finally:
            sys.modules.pop(module_name, None)
        found = [(var, value) for var, value in vars(module).items() if isinstance(value, Dashboard)]
        if not found:
            msg = f"[consumption] dashboards: {name!r} defines no Dashboard"
            raise ConfigError(msg)
        consumers += [
            Consumer(id=f"{name}:{var}", kind="dashboard", queries=tuple((ds.name, ds.sql) for ds in value.datasets))
            for var, value in found
        ]
    return consumers


def _space(spec: GenieSpaceSpec) -> Consumer:
    tables = tuple(source.identifier for source in spec.sources if source.identifier)
    unverified = tuple(
        f"source task {source.task!r} has no table name offline" for source in spec.sources if not source.identifier
    )
    return Consumer(id=spec.key, kind="genie_space", tables=tables, unverified=unverified)


def _spaces(root: Path) -> list[Consumer]:
    findings = Findings()
    specs = load_specs(root, load_settings(root).genie_spaces, findings)
    if findings.items:
        msg = "; ".join(f"{item.subject}: {item.message}" for item in findings.items)
        raise ConfigError(msg)
    return [_space(spec) for spec in specs]


def _consumers(root: Path, config: ConsumptionConfig) -> list[Consumer]:
    return [*_dashboards(root, config.dashboards), *_spaces(root), *semantic_consumers(config)]


def _check(args: argparse.Namespace) -> int:
    root = Path(args.project)
    config = load_config(root)
    if config is None:
        msg = "bricksmith.toml declares no [consumption] table: nothing to check"
        raise ConfigError(msg)
    governance = load_governance(root / config.governance) if config.governance else None
    report = run_check(config, _consumers(root, config), governance)
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``consumption check``, which reads the project's declarations offline."""
    group = subparsers.add_parser("consumption", help="consumption boundary checks", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check", help="check what dashboards, Genie spaces and semantic models read", parents=[global_parent()]
    )
    check.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    check.set_defaults(handler=_check)
