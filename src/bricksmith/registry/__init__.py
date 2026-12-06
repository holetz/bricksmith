"""Column registry, naming checks and semantic metadata; stdlib only, no Spark."""

from __future__ import annotations

from bricksmith.registry.checks import CheckReport, Finding, load_baseline, run_check, write_baseline
from bricksmith.registry.errors import RegistryFormatError
from bricksmith.registry.metadata import (
    SensitivityCoverage,
    TableMetadata,
    merge_comments,
    merge_properties,
    sensitivity_coverage,
    table_metadata,
)
from bricksmith.registry.model import ColumnSpec, OverrideSpec, Registry, TableSpec, load_registry, parse_registry
from bricksmith.registry.preset import Exemption, Preset, ScopeRule, default_preset, load_preset, parse_preset
from bricksmith.registry.references import reference_of, resolve_schema
from bricksmith.registry.suggest import Candidate, Suggestion, suggest

__all__ = [
    "Candidate",
    "CheckReport",
    "ColumnSpec",
    "Exemption",
    "Finding",
    "OverrideSpec",
    "Preset",
    "Registry",
    "RegistryFormatError",
    "ScopeRule",
    "SensitivityCoverage",
    "Suggestion",
    "TableMetadata",
    "TableSpec",
    "default_preset",
    "load_baseline",
    "load_preset",
    "load_registry",
    "merge_comments",
    "merge_properties",
    "parse_preset",
    "parse_registry",
    "reference_of",
    "resolve_schema",
    "run_check",
    "sensitivity_coverage",
    "suggest",
    "table_metadata",
    "write_baseline",
]
