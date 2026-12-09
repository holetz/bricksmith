"""Isolated experiments: revisions as configuration, frozen inputs, isolation, evidence, promotion, retirement."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.experiments.errors import (
        EvidenceError,
        EvidenceExistsError,
        ExperimentError,
        IsolationError,
        StaleEvidenceError,
    )
    from bricksmith.experiments.evidence import Evidence
    from bricksmith.experiments.isolation import InputRecord, IsolationPlan, plan_isolation
    from bricksmith.experiments.promotion import (
        Change,
        PromotionPlan,
        PromotionStep,
        RetirementPlan,
        apply_promotion,
        apply_retirement,
        plan_promotion,
        plan_retirement,
    )
    from bricksmith.experiments.revision import Backfill, CompareSpec, Pin, Revision, Seed, load_revision
    from bricksmith.experiments.run import ExperimentRun, compare_revision, isolated_context, report_name, run_revision
    from bricksmith.experiments.store import ExperimentIO, ExperimentStore, InMemoryStore

__all__ = [
    "Backfill",
    "Change",
    "CompareSpec",
    "Evidence",
    "EvidenceError",
    "EvidenceExistsError",
    "ExperimentError",
    "ExperimentIO",
    "ExperimentRun",
    "ExperimentStore",
    "InMemoryStore",
    "InputRecord",
    "IsolationError",
    "IsolationPlan",
    "Pin",
    "PromotionPlan",
    "PromotionStep",
    "RetirementPlan",
    "Revision",
    "Seed",
    "StaleEvidenceError",
    "apply_promotion",
    "apply_retirement",
    "compare_revision",
    "isolated_context",
    "load_revision",
    "plan_isolation",
    "plan_promotion",
    "plan_retirement",
    "report_name",
    "run_revision",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Backfill": ".revision",
        "Change": ".promotion",
        "CompareSpec": ".revision",
        "Evidence": ".evidence",
        "EvidenceError": ".errors",
        "EvidenceExistsError": ".errors",
        "ExperimentError": ".errors",
        "ExperimentIO": ".store",
        "ExperimentRun": ".run",
        "ExperimentStore": ".store",
        "InMemoryStore": ".store",
        "InputRecord": ".isolation",
        "IsolationError": ".errors",
        "IsolationPlan": ".isolation",
        "Pin": ".revision",
        "PromotionPlan": ".promotion",
        "PromotionStep": ".promotion",
        "RetirementPlan": ".promotion",
        "Revision": ".revision",
        "Seed": ".revision",
        "StaleEvidenceError": ".errors",
        "apply_promotion": ".promotion",
        "apply_retirement": ".promotion",
        "compare_revision": ".run",
        "isolated_context": ".run",
        "load_revision": ".revision",
        "plan_isolation": ".isolation",
        "plan_promotion": ".promotion",
        "plan_retirement": ".promotion",
        "report_name": ".run",
        "run_revision": ".run",
    },
)
