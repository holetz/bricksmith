"""Run a list of validators and fold their answers into one report and one exit code.

Every validator answers ``passed``, ``failed`` or ``not_verified`` with its reasons. ``not_verified`` is listed and
counted but is never read as passed: with ``strict`` it exits non-zero. A validator that raises a library error does
not hide the others; its check becomes ``not_verified`` with the message. So does any other exception raised while
reading a validator's input.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION, BricksmithError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from bricksmith.consumption.checks import Verdict
    from bricksmith.quality.numbers import NumbersSource

PASSED = "passed"
FAILED = "failed"
NOT_VERIFIED = "not_verified"
DEFAULT_SHEET = "fidelity.toml"
NOTHING_APPLIES = "no validator applies: declare a [consumption] table, a fidelity sheet or pass report-file options"


@dataclass(frozen=True)
class Finding:
    """One violation reported by a validator."""

    rule: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Return the finding as a plain mapping."""
        return {"rule": self.rule, "message": self.message}


@dataclass(frozen=True)
class Entry:
    """The normalised answer of one validator for one subject."""

    validator: str
    subject: str
    verdict: str
    findings: tuple[Finding, ...] = ()
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the entry as a JSON-ready mapping."""
        return {
            "validator": self.validator,
            "subject": self.subject,
            "verdict": self.verdict,
            "findings": [finding.to_dict() for finding in self.findings],
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class Check:
    """One applicable validator: ``run`` returns its entries and is called by :func:`run_checks`."""

    validator: str
    subject: str
    run: Callable[[], Iterable[Entry]]


@dataclass(frozen=True)
class PanelReport:
    """Every entry of one ``panel check`` and the exit code they map to."""

    entries: tuple[Entry, ...] = field(default_factory=tuple)
    strict: bool = False

    @property
    def counts(self) -> dict[str, int]:
        """Count the entries per verdict."""
        return {name: sum(entry.verdict == name for entry in self.entries) for name in (PASSED, FAILED, NOT_VERIFIED)}

    @property
    def exit_code(self) -> int:
        """4 when any entry failed; 3 when nothing applied or, in strict mode, any entry is not verified; else 0."""
        counts = self.counts
        if counts[FAILED]:
            return EXIT_VALIDATION
        if not self.entries or (self.strict and counts[NOT_VERIFIED]):
            return EXIT_CONFIG
        return EXIT_OK

    @property
    def ok(self) -> bool:
        """Tell whether the exit code is 0."""
        return self.exit_code == EXIT_OK

    def to_dict(self) -> dict[str, object]:
        """Return the report as a JSON-ready mapping."""
        return {
            "ok": self.ok,
            "strict": self.strict,
            "exit_code": self.exit_code,
            "counts": self.counts,
            "checks": [entry.to_dict() for entry in self.entries],
            "notes": [] if self.entries else [NOTHING_APPLIES],
        }

    def to_text(self) -> str:
        """Return a readable summary, one line per entry and one per finding or reason."""
        lines: list[str] = []
        for entry in self.entries:
            lines.append(f"{entry.verdict}: {entry.validator} {entry.subject}")
            lines.extend(f"  {finding.rule}: {finding.message}" for finding in entry.findings)
            lines.extend(f"  not verified: {reason}" for reason in entry.reasons)
        if not self.entries:
            lines.append(NOTHING_APPLIES)
        lines.append(f"panel check: {self.counts} exit {self.exit_code}")
        return "\n".join(lines)


def run_checks(checks: Iterable[Check], *, strict: bool = False) -> PanelReport:
    """Run every check in order; any error in one becomes its ``not_verified`` entry."""
    entries: list[Entry] = []
    for check in checks:
        try:
            entries.extend(check.run())
        except BricksmithError as error:
            entries.append(Entry(check.validator, check.subject, NOT_VERIFIED, reasons=(error.message,)))
        except Exception as error:  # noqa: BLE001 - any unreadable input must not hide the later checks
            reason = str(error) or type(error).__name__
            entries.append(Entry(check.validator, check.subject, NOT_VERIFIED, reasons=(reason,)))
    return PanelReport(tuple(entries), strict)


# --- adapters: each existing validator becomes Check objects; imports load inside each run ---


def consumption_checks(project: Path) -> list[Check]:
    """Return the consumption check when ``bricksmith.toml`` declares a ``[consumption]`` table."""
    from bricksmith.consumption.config import load_config  # noqa: PLC0415

    if load_config(project) is None:
        return []

    def run() -> list[Entry]:
        from bricksmith.consumption.checks import run_check  # noqa: PLC0415
        from bricksmith.consumption.cli import _consumers  # noqa: PLC0415
        from bricksmith.consumption.config import load_config as load  # noqa: PLC0415
        from bricksmith.governance.config import load_config as load_governance  # noqa: PLC0415

        config = load(project)
        assert config is not None  # noqa: S101
        governance = load_governance(project / config.governance) if config.governance else None
        report = run_check(config, _consumers(project, config), governance)
        return [_consumption_entry(item) for item in report.verdicts]

    return [Check("consumption", str(project), run)]


def _consumption_entry(item: Verdict) -> Entry:
    """Fold one consumption verdict; an unresolved read fails it, as ``consumption check`` does."""
    findings = tuple(Finding(finding.rule, finding.message) for finding in item.findings)
    verdict = item.verdict
    if item.unresolved:
        verdict = FAILED
        findings += tuple(
            Finding("consumption.unresolved", f"read could not be resolved: {read}") for read in item.unresolved
        )
    return Entry("consumption", f"{item.kind} {item.consumer}", verdict, findings, item.reasons)


def fidelity_checks(project: Path, sheet: str | None) -> list[Check]:
    """Return the fidelity check; a missing default sheet is not applicable, a missing named one is not verified."""
    name = sheet or DEFAULT_SHEET
    path = Path(name) if Path(name).is_absolute() else project / name
    if not path.is_file():
        if sheet is None:
            return []
        return [
            Check(
                "fidelity",
                name,
                lambda: [Entry("fidelity", name, NOT_VERIFIED, reasons=(f"sheet {name!r} not found",))],
            )
        ]

    def run() -> list[Entry]:
        from bricksmith.fidelity.checks import built_elements, check_sheet  # noqa: PLC0415
        from bricksmith.fidelity.cli import _load_dashboards  # noqa: PLC0415
        from bricksmith.fidelity.sheet import load_sheet  # noqa: PLC0415

        loaded = load_sheet(path)
        report = check_sheet(loaded, built_elements(_load_dashboards(project, loaded.dashboard)))
        findings = tuple(Finding(item.rule, item.message) for item in report.findings)
        return [Entry("fidelity", name, report.verdict, findings)]

    return [Check("fidelity", name, run)]


def numbers_checks(
    contract: str | None, source: Callable[[], NumbersSource] | None, project: Path | None = None
) -> list[Check]:
    """Return the numbers check; without a live source it is ``not_verified`` with that reason.

    A relative ``contract`` resolves against ``project`` when given.
    """
    if contract is None:
        return []

    def run() -> list[Entry]:
        if source is None:
            return [Entry("numbers", contract, NOT_VERIFIED, reasons=("reads a workspace: pass --live to run it",))]
        from bricksmith.quality.numbers import evaluate_contract, load_numbers_contract  # noqa: PLC0415

        path = Path(contract)
        if project is not None and not path.is_absolute():
            path = project / path
        loaded = load_numbers_contract(
            path.read_text(encoding="utf-8"), fmt="json" if path.suffix == ".json" else "toml"
        )
        evidence = evaluate_contract(source(), loaded)
        entries: list[Entry] = []
        for measure in evidence.measures:
            subject = f"{contract} {measure.name}"
            if measure.status == PASSED:
                entries.append(Entry("numbers", subject, PASSED))
            elif measure.status == FAILED:
                entries.append(Entry("numbers", subject, FAILED, (Finding("numbers.mismatch", measure.reason),)))
            else:
                entries.append(Entry("numbers", subject, NOT_VERIFIED, reasons=(measure.reason,)))
        return entries

    return [Check("numbers", contract, run)]


def report_file_checks(  # noqa: PLR0913
    files: Sequence[str],
    *,
    schema: str | None,
    model: str | None,
    against: str | None,
    key: str,
    entity_key: str,
    field_key: str,
    ignore: Sequence[str],
) -> list[Check]:
    """Return one check per validator that applies to each ``--report-file``."""
    from bricksmith.reportfiles import validators  # noqa: PLC0415

    checks: list[Check] = []
    for name in files:
        file = Path(name)
        runs: list[tuple[str, Callable[[], validators.Verdict]]] = [
            ("report-file references", lambda file=file: validators.validate_references(file, key))
        ]
        if schema:
            runs.append(("report-file schema", lambda file=file: validators.validate_schema(file, Path(schema))))
        if model:
            runs.append(
                (
                    "report-file fields",
                    lambda file=file: validators.validate_fields(file, Path(model), entity_key, field_key),
                )
            )
        if against:
            runs.append(
                ("report-file parity", lambda file=file: validators.validate_parity(file, Path(against), ignore))
            )
        for validator, call in runs:
            checks.append(Check(validator, name, _wrap(validator, name, call)))
    return checks


def _wrap(validator: str, subject: str, call: Callable[[], object]) -> Callable[[], Iterable[Entry]]:
    def run() -> list[Entry]:
        verdict = call()
        return [
            Entry(
                validator,
                subject,
                verdict.verdict,  # type: ignore[attr-defined]
                tuple(Finding(item.rule, item.message) for item in verdict.findings),  # type: ignore[attr-defined]
                tuple(verdict.reasons),  # type: ignore[attr-defined]
            )
        ]

    return run
