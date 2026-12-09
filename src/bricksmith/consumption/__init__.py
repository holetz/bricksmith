"""The consumption boundary: which scopes dashboards, Genie spaces and semantic models may read; stdlib only."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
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

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Consumer": ".checks",
        "ConsumptionConfig": ".config",
        "Finding": ".checks",
        "KINDS": ".config",
        "KindConfig": ".config",
        "Report": ".checks",
        "SemanticModel": ".config",
        "SqlFacts": ".checks",
        "Verdict": ".checks",
        "analyze_sql": ".checks",
        "check_consumer": ".checks",
        "check_readers": ".checks",
        "in_scope": ".checks",
        "load_config": ".config",
        "parse_config": ".config",
        "run_check": ".checks",
        "semantic_consumers": ".checks",
    },
)
