"""The consumption boundary: which scopes dashboards, Genie spaces and semantic models may read; stdlib only."""

from __future__ import annotations

from bricksmith.consumption.checks import (
    Consumer,
    Finding,
    Report,
    SqlFacts,
    Verdict,
    analyze_sql,
    check_consumer,
    check_readers,
    in_scope,
    run_check,
    semantic_consumers,
)
from bricksmith.consumption.config import (
    KINDS,
    ConsumptionConfig,
    KindConfig,
    SemanticModel,
    load_config,
    parse_config,
)

__all__ = [
    "KINDS",
    "Consumer",
    "ConsumptionConfig",
    "Finding",
    "KindConfig",
    "Report",
    "SemanticModel",
    "SqlFacts",
    "Verdict",
    "analyze_sql",
    "check_consumer",
    "check_readers",
    "in_scope",
    "load_config",
    "parse_config",
    "run_check",
    "semantic_consumers",
]
