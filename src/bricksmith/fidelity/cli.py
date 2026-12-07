"""The ``fidelity`` command group: ``fidelity check`` compares a sheet with the dashboard built for it."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.dashboards.model import Dashboard
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.fidelity.checks import built_elements, check_sheet
from bricksmith.fidelity.sheet import load_sheet

if TYPE_CHECKING:
    import argparse


def _load_dashboards(root: Path, name: str) -> list[Dashboard]:
    base = root.resolve()
    path = (base / name).resolve()
    if not path.is_relative_to(base) or path.suffix != ".py" or not path.is_file():
        msg = f"[fidelity] dashboard: {name!r} is not an existing .py file inside the project"
        raise ConfigError(msg)
    module_name = "_bricksmith_fidelity_dashboard"
    module_spec = importlib.util.spec_from_file_location(module_name, path)
    if module_spec is None or module_spec.loader is None:
        msg = f"[fidelity] dashboard: {name!r} cannot be imported"
        raise ConfigError(msg)
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[module_name] = module
    try:
        module_spec.loader.exec_module(module)
    except Exception as error:
        msg = f"[fidelity] dashboard: importing {name!r} failed: {type(error).__name__}: {error}"
        raise ConfigError(msg) from error
    finally:
        sys.modules.pop(module_name, None)
    found = [value for value in vars(module).values() if isinstance(value, Dashboard)]
    if not found:
        msg = f"[fidelity] dashboard: {name!r} defines no Dashboard"
        raise ConfigError(msg)
    return found


def _check(args: argparse.Namespace) -> int:
    root = Path(args.project)
    sheet_path = Path(args.sheet)
    sheet = load_sheet(sheet_path if sheet_path.is_absolute() else root / sheet_path)
    report = check_sheet(sheet, built_elements(_load_dashboards(root, sheet.dashboard)))
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``fidelity check``, which reads the sheet and the dashboard file offline."""
    group = subparsers.add_parser("fidelity", help="fidelity sheet checks", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check", help="check that each requested panel element maps to a built one", parents=[global_parent()]
    )
    check.add_argument("--sheet", default="fidelity.toml", help="fidelity sheet (default: fidelity.toml)")
    check.add_argument("--project", default=".", help="project root the sheet's dashboard path is relative to")
    check.set_defaults(handler=_check)
