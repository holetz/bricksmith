"""Data quality: comparison planning and execution, checks, regression reports and gates."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.quality.checks import (
        FAILED,
        PASSED,
        UNAVAILABLE,
        Check,
        CheckResult,
        condition_sql,
        evaluate_checks,
        load_checks,
        require_check,
        run_check,
    )
    from bricksmith.quality.compare import compare, plan_for_frames
    from bricksmith.quality.errors import CheckFailedError, QualityError
    from bricksmith.quality.numbers import (
        Measure,
        NumbersContract,
        NumbersEvidence,
        evaluate_contract,
        load_numbers_contract,
        store_evidence,
    )
    from bricksmith.quality.plan import ColumnPlan, ComparisonPlan, Diagnostic, Tolerance, plan_comparison, schema_of
    from bricksmith.quality.publication_gate import GateDeclaration, GateReport, evaluate_gate, load_gate_declaration
    from bricksmith.quality.regression import GatePolicy, RegressionReport, build_regression_report
    from bricksmith.quality.report import BreakdownRow, ColumnResult, ComparisonReport, SideStats
    from bricksmith.quality.rows import compare_rows, values_equal

__all__ = [
    "FAILED",
    "PASSED",
    "UNAVAILABLE",
    "BreakdownRow",
    "Check",
    "CheckFailedError",
    "CheckResult",
    "ColumnPlan",
    "ColumnResult",
    "ComparisonPlan",
    "ComparisonReport",
    "Diagnostic",
    "GateDeclaration",
    "GatePolicy",
    "GateReport",
    "Measure",
    "NumbersContract",
    "NumbersEvidence",
    "QualityError",
    "RegressionReport",
    "SideStats",
    "Tolerance",
    "build_regression_report",
    "compare",
    "compare_rows",
    "condition_sql",
    "evaluate_checks",
    "evaluate_contract",
    "evaluate_gate",
    "load_checks",
    "load_gate_declaration",
    "load_numbers_contract",
    "plan_comparison",
    "plan_for_frames",
    "require_check",
    "run_check",
    "schema_of",
    "store_evidence",
    "values_equal",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "BreakdownRow": ".report",
        "Check": ".checks",
        "CheckFailedError": ".errors",
        "CheckResult": ".checks",
        "ColumnPlan": ".plan",
        "ColumnResult": ".report",
        "ComparisonPlan": ".plan",
        "ComparisonReport": ".report",
        "Diagnostic": ".plan",
        "FAILED": ".checks",
        "GateDeclaration": ".publication_gate",
        "GatePolicy": ".regression",
        "GateReport": ".publication_gate",
        "Measure": ".numbers",
        "NumbersContract": ".numbers",
        "NumbersEvidence": ".numbers",
        "PASSED": ".checks",
        "QualityError": ".errors",
        "RegressionReport": ".regression",
        "SideStats": ".report",
        "Tolerance": ".plan",
        "UNAVAILABLE": ".checks",
        "build_regression_report": ".regression",
        "compare": ".compare",
        "compare_rows": ".rows",
        "condition_sql": ".checks",
        "evaluate_checks": ".checks",
        "evaluate_contract": ".numbers",
        "evaluate_gate": ".publication_gate",
        "load_checks": ".checks",
        "load_gate_declaration": ".publication_gate",
        "load_numbers_contract": ".numbers",
        "plan_comparison": ".plan",
        "plan_for_frames": ".compare",
        "require_check": ".checks",
        "run_check": ".checks",
        "schema_of": ".plan",
        "store_evidence": ".numbers",
        "values_equal": ".rows",
    },
)
