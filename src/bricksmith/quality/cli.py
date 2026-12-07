"""The ``quality`` command group: ``compare``, ``check``, ``numbers``, ``gate``, ``counterfactual``; each gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.params import parse_date
from bricksmith.quality.checks import evaluate_checks, load_checks
from bricksmith.quality.compare import compare, plan_for_frames
from bricksmith.quality.errors import QualityError
from bricksmith.quality.plan import Tolerance
from bricksmith.quality.regression import GatePolicy, RegressionReport, build_regression_report

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def _table(args: argparse.Namespace, name: str) -> Any:  # noqa: ANN401
    """Open a table as a Spark DataFrame in the explicit context (replaced by fakes in tests)."""
    from bricksmith.clients import Clients  # noqa: PLC0415

    return Clients(context_from_args(args)).spark().table(name)


def parse_tolerance(text: str) -> tuple[str, Tolerance]:
    """Parse ``column=abs:0.5,rel:0.01`` (either part optional) into a column and a tolerance."""
    column, _, spec = text.partition("=")
    values = {"abs": 0.0, "rel": 0.0}
    for part in filter(None, spec.split(",")):
        key, _, number = part.partition(":")
        if key not in values:
            msg = f"bad tolerance {text!r}: use column=abs:N,rel:N"
            raise QualityError(msg)
        try:
            values[key] = float(number)
        except ValueError as error:
            msg = f"bad tolerance {text!r}: {number!r} is not a number"
            raise QualityError(msg) from error
    if not column or not spec:
        msg = f"bad tolerance {text!r}: use column=abs:N,rel:N"
        raise QualityError(msg)
    return column, Tolerance(values["abs"], values["rel"])


def _policy(path: str | None) -> GatePolicy:
    if not path:
        return GatePolicy()
    return GatePolicy.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _finish(args: argparse.Namespace, report: RegressionReport) -> int:
    if args.report_out:
        Path(args.report_out).write_text(report.to_json() + "\n", encoding="utf-8")
    emit(args, report.to_dict(), report.to_text())
    return report.exit_code


def _compare(args: argparse.Namespace) -> int:
    left, right = _table(args, args.left), _table(args, args.right)
    tolerances = dict(parse_tolerance(t) for t in args.tolerance)
    default = Tolerance(args.default_abs, args.default_rel)
    plan = plan_for_frames(
        left,
        right,
        args.key,
        columns=args.column or None,
        exclude=args.exclude,
        tolerances=tolerances,
        default_tolerance=default,
        left_name=args.left,
        right_name=args.right,
    )
    result = compare(left, right, plan, sample_limit=args.sample_limit)
    report = build_regression_report(
        args.name or f"{args.left} vs {args.right}", comparisons={"comparison": result}, policy=_policy(args.policy)
    )
    return _finish(args, report)


def _check(args: argparse.Namespace) -> int:
    path = Path(args.checks)
    checks = load_checks(path.read_text(encoding="utf-8"), fmt="toml" if path.suffix == ".toml" else "json")
    data = _table(args, args.table)
    other = _table(args, args.other) if args.other else None
    results = evaluate_checks(checks, data, other, sample_limit=args.sample_limit)
    policy = GatePolicy(allow_unavailable=args.allow_unavailable)
    return _finish(args, build_regression_report(args.name or args.table, checks=results, policy=policy))


def _numbers_source(args: argparse.Namespace) -> Any:  # noqa: ANN401
    """Return the numbers source of the explicit context (replaced by fakes in tests)."""
    from bricksmith.clients import Clients  # noqa: PLC0415
    from bricksmith.quality.numbers import SparkNumbersSource  # noqa: PLC0415

    return SparkNumbersSource(Clients(context_from_args(args)).spark())


def _numbers(args: argparse.Namespace) -> int:
    from bricksmith.quality.numbers import evaluate_contract, load_numbers_contract, store_evidence  # noqa: PLC0415

    path = Path(args.contract)
    contract = load_numbers_contract(path.read_text(encoding="utf-8"), fmt="json" if path.suffix == ".json" else "toml")
    evidence = evaluate_contract(_numbers_source(args), contract)
    stored = str(store_evidence(evidence, args.evidence_dir)) if args.evidence_dir else None
    policy = GatePolicy(allow_unavailable=args.allow_unavailable)
    report = build_regression_report(contract.name, checks=evidence.to_check_results(), policy=policy)
    if args.report_out:
        Path(args.report_out).write_text(report.to_json() + "\n", encoding="utf-8")
    payload = {"evidence": evidence.to_dict(), "evidence_path": stored, "report": report.to_dict()}
    text = "\n".join(filter(None, [evidence.to_text(), report.to_text(), stored and f"evidence: {stored}"]))
    emit(args, payload, text)
    return report.exit_code


def _add_numbers(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = commands.add_parser(
        "numbers",
        help="check each published measure against its source query on pinned table versions",
        parents=[global_parent()],
    )
    cmd.set_defaults(handler=_numbers)
    cmd.add_argument("--contract", required=True, help="TOML or JSON numbers contract")
    cmd.add_argument("--evidence-dir", help="store the versioned evidence as <dir>/<contract>/<fingerprint>.json")
    cmd.add_argument("--report-out", help="also write the stable JSON regression report to this file")
    cmd.add_argument("--allow-unavailable", action="store_true", help="do not fail on measures not verified")


def _gate_sources(args: argparse.Namespace) -> tuple[Any, Any]:
    """Return the gate source and the numbers source of the explicit context (replaced by fakes in tests)."""
    from bricksmith.clients import Clients  # noqa: PLC0415
    from bricksmith.quality.gate_sources import SparkGateSource, SparkResultsStore, StabilityStoreLights  # noqa: PLC0415
    from bricksmith.quality.numbers import SparkNumbersSource  # noqa: PLC0415

    spark = Clients(context_from_args(args)).spark()
    lights = StabilityStoreLights(SparkResultsStore(spark, args.stability_results)) if args.stability_results else None
    return SparkGateSource(spark, lights), SparkNumbersSource(spark)


def _gate_outputs(args: argparse.Namespace, tables: Sequence[str]) -> dict[str, str]:
    """Return consumed -> staging names: the ``--output`` pairs, else the declared tables under ``[staging]``."""
    if not args.output:
        from bricksmith.staging import load_staging  # noqa: PLC0415 - only for a staged project

        rule = load_staging(args.project)
        return {table: rule.name(table) for table in tables}
    pairs = dict(item.partition("=")[::2] for item in args.output)
    if not all(pairs.items()):
        msg = "--output must be CONSUMED=STAGING"
        raise QualityError(msg)
    return pairs


def _gate(args: argparse.Namespace) -> int:
    from bricksmith.quality.publication_gate import evaluate_gate, load_gate_declaration  # noqa: PLC0415

    path = Path(args.declaration)
    declaration = load_gate_declaration(
        path.read_text(encoding="utf-8"), fmt="json" if path.suffix == ".json" else "toml", base=path.parent
    )
    outputs = _gate_outputs(args, [t for g in declaration.gates for t in g.tables])
    source, numbers = _gate_sources(args)
    report = evaluate_gate(declaration, outputs, source, numbers, allow_unverified=args.allow_unverified)
    if args.report_out:
        Path(args.report_out).write_text(report.to_json() + "\n", encoding="utf-8")
    emit(args, report.to_dict(), report.to_text())
    return report.exit_code


def _add_gate(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = commands.add_parser(
        "gate",
        help="judge staged tables before publication: checks, stability light and numbers, one verdict per table",
        parents=[global_parent()],
    )
    cmd.set_defaults(handler=_gate)
    cmd.add_argument("--declaration", required=True, help="TOML or JSON gate declaration")
    cmd.add_argument("--output", action="append", default=[], help="CONSUMED=STAGING (repeatable; default: [staging])")
    cmd.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    cmd.add_argument("--stability-results", help="stability results table to read each table's light from")
    cmd.add_argument("--allow-unverified", action="store_true", help="publish tables that could not be verified")
    cmd.add_argument("--report-out", help="also write the stable JSON report to this file")


def _counterfactual_io(args: argparse.Namespace) -> tuple[Any, Any]:
    """Return the table I/O and the versioned store of the explicit context (replaced by fakes in tests)."""
    from bricksmith.experiments.spark import SparkExperimentStore  # noqa: PLC0415 - heavy integrations load where used
    from bricksmith.runner.io import default_table_io  # noqa: PLC0415

    context = context_from_args(args)
    return default_table_io(context), SparkExperimentStore.for_context(context)


def _counterfactual(args: argparse.Namespace) -> int:
    from bricksmith.quality.counterfactual import run_counterfactual  # noqa: PLC0415 - loads the runner when used

    table_io, store = _counterfactual_io(args)
    result = run_counterfactual(
        args.project,
        task=args.task,
        rev_a=args.rev_a,
        rev_b=args.rev_b,
        period=parse_date(args.period, "--period"),
        context=context_from_args(args),
        table_io=table_io,
        store=store,
        keys=args.key,
        tolerances=dict(parse_tolerance(t) for t in args.tolerance),
        default_tolerance=Tolerance(args.default_abs, args.default_rel),
        policy=_policy(args.policy),
        sample_limit=args.sample_limit,
    )
    if args.report_out:
        Path(args.report_out).write_text(result.report.to_json() + "\n", encoding="utf-8")
    emit(args, result.to_dict(), result.to_text())
    return result.exit_code


def _add_counterfactual(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = commands.add_parser(
        "counterfactual",
        help="run one task at two Git revisions on identical frozen inputs and compare what each writes",
        parents=[global_parent()],
    )
    cmd.set_defaults(handler=_counterfactual)
    cmd.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    cmd.add_argument("--task", required=True, help="task id (catalog.schema.task)")
    cmd.add_argument("--rev-a", required=True, help="reference Git revision (commit, branch or tag)")
    cmd.add_argument("--rev-b", required=True, help="candidate Git revision")
    cmd.add_argument("--period", required=True, metavar="DATE", help="reference date both runs take (YYYY-MM-DD)")
    cmd.add_argument("--key", action="append", default=[], help="comparison key column (default: the primary_key)")
    cmd.add_argument("--tolerance", action="append", default=[], help="column=abs:N,rel:N (repeatable)")
    cmd.add_argument("--default-abs", type=float, default=0.0, help="absolute tolerance for numeric columns")
    cmd.add_argument("--default-rel", type=float, default=0.0, help="relative tolerance for numeric columns")
    cmd.add_argument("--policy", help="JSON file with gate thresholds")
    cmd.add_argument("--sample-limit", type=int, help="return at most N discrepancy samples (default: none)")
    cmd.add_argument("--report-out", help="also write the stable JSON regression report to this file")


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``quality compare``, ``check``, ``numbers``, ``gate`` and ``counterfactual``."""
    group = subparsers.add_parser(
        "quality", help="data comparison, checks and regression gates", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)
    for name, handler, text in (
        ("compare", _compare, "compare two tables"),
        ("check", _check, "run declared checks on a table"),
    ):
        cmd = commands.add_parser(name, help=text, parents=[global_parent()])
        cmd.add_argument("--name", help="report name (default: derived from the tables)")
        cmd.add_argument("--sample-limit", type=int, help="return at most N discrepancy samples (default: none)")
        cmd.add_argument("--report-out", help="also write the stable JSON report to this file")
        cmd.set_defaults(handler=handler)
        if name == "compare":
            cmd.add_argument("--left", required=True, help="reference table (catalog.schema.table)")
            cmd.add_argument("--right", required=True, help="candidate table")
            cmd.add_argument("--key", action="append", required=True, help="key column (repeatable)")
            cmd.add_argument("--column", action="append", help="compare only this column (repeatable)")
            cmd.add_argument("--exclude", action="append", default=[], help="skip this column (repeatable)")
            cmd.add_argument("--tolerance", action="append", default=[], help="column=abs:N,rel:N (repeatable)")
            cmd.add_argument("--default-abs", type=float, default=0.0, help="absolute tolerance for numeric columns")
            cmd.add_argument("--default-rel", type=float, default=0.0, help="relative tolerance for numeric columns")
            cmd.add_argument("--policy", help="JSON file with gate thresholds")
        else:
            cmd.add_argument("--table", required=True, help="table to check")
            cmd.add_argument("--other", help="second table, for cardinality checks")
            cmd.add_argument("--checks", required=True, help="JSON or TOML file declaring the checks")
            cmd.add_argument("--allow-unavailable", action="store_true", help="do not fail on unavailable checks")
    _add_numbers(commands)
    _add_gate(commands)
    _add_counterfactual(commands)
