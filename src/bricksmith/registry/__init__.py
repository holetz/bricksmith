"""Column registry, naming checks and semantic metadata; stdlib only, no Spark."""

from __future__ import annotations

from bricksmith.registry.checks import CheckReport, Finding, load_baseline, run_check, write_baseline
from bricksmith.registry.debt import DebtEntry, RuleDebt, collect_debt, per_rule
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
from bricksmith.registry.provenance import Coverage, EntryProvenance, coverage, parse_location
from bricksmith.registry.references import reference_of, resolve_schema
from bricksmith.registry.suggest import Candidate, Suggestion, suggest

__all__ = [
    "Candidate",
    "CheckReport",
    "ColumnSpec",
    "Coverage",
    "DebtEntry",
    "EntryProvenance",
    "Exemption",
    "Finding",
    "OverrideSpec",
    "Preset",
    "Registry",
    "RegistryFormatError",
    "RuleDebt",
    "ScopeRule",
    "SensitivityCoverage",
    "Suggestion",
    "TableMetadata",
    "TableSpec",
    "collect_debt",
    "coverage",
    "default_preset",
    "load_baseline",
    "load_preset",
    "load_registry",
    "merge_comments",
    "merge_properties",
    "parse_location",
    "parse_preset",
    "parse_registry",
    "per_rule",
    "reference_of",
    "resolve_schema",
    "run_check",
    "sensitivity_coverage",
    "suggest",
    "table_metadata",
    "write_baseline",
]
