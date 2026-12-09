"""The consumption boundary: offline rules over what dashboards, Genie spaces and semantic models read."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bricksmith.tasks.sqltext import (
    REF_PLACEHOLDER,
    _lex,  # the reader's own lexer, so a quoted part is found exactly where the reader found it
    mask_literals,
    opaque_sources,
    resolve_identifiers,
    table_references,
    unrecognised_text,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from bricksmith.consumption.config import ConsumptionConfig, KindConfig
    from bricksmith.governance.config import GovernanceConfig

OUT_OF_SCOPE = "consumption.out_of_scope"
JOIN = "consumption.join"
AGGREGATION = "consumption.aggregation"
NO_SCOPES = "consumption.no_scopes"
READER_ACCESS = "consumption.reader_access"

PASSED = "passed"
FAILED = "failed"
NOT_VERIFIED = "not_verified"
#: The unresolved read of a query in which no table is found.
NO_TABLE = "no table"

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
_JOIN = re.compile(r"\b(?:JOIN|UNION|INTERSECT|EXCEPT)\b", re.IGNORECASE)
_AGGREGATION = re.compile(
    r"\bGROUP\s+BY\b|\bHAVING\b|\bOVER\s*\(|"
    r"\b(?:SUM|COUNT|AVG|MIN|MAX|MEAN|STDDEV\w*|VAR_\w+|VARIANCE|COLLECT_LIST|COLLECT_SET|MEDIAN|"
    r"PERCENTILE\w*|APPROX_\w+|ARRAY_AGG|STRING_AGG|ANY_VALUE)\s*\(",
    re.IGNORECASE,
)
_READ = frozenset({"SELECT", "ALL PRIVILEGES"})
#: ``catalog.schema.table``: the only part count a relation name is placed by.
_RELATION_PARTS = 3


@dataclass(frozen=True)
class Finding:
    """One violation of one rule by one consumer."""

    rule: str
    consumer: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Return the finding as a plain mapping."""
        return {"rule": self.rule, "consumer": self.consumer, "message": self.message}


@dataclass(frozen=True)
class SqlFacts:
    """What a dataset query reads: its table references and the joins and aggregation it uses."""

    tables: tuple[str, ...]
    joins: tuple[str, ...]
    aggregations: tuple[str, ...]
    unresolved: tuple[str, ...] = ()
    #: The lower-cased quoted identifiers holding a dot: a table name containing one cannot have its parts counted.
    dotted_quotes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Consumer:
    """A dataset-like consumer: ``queries`` are ``(name, sql)`` pairs and ``tables`` are literal table names."""

    id: str
    kind: str
    queries: tuple[tuple[str, str], ...] = ()
    tables: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()


@dataclass(frozen=True)
class Verdict:
    """The result for one consumer: ``passed``, ``failed`` or ``not_verified`` with its reasons.

    ``unresolved`` names the reads the check could not resolve; any of them fails the report.
    """

    consumer: str
    kind: str
    verdict: str
    findings: tuple[Finding, ...] = ()
    reasons: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the verdict as a JSON-ready mapping."""
        return {
            "consumer": self.consumer,
            "kind": self.kind,
            "verdict": self.verdict,
            "findings": [finding.to_dict() for finding in self.findings],
            "reasons": list(self.reasons),
            "unresolved": list(self.unresolved),
        }


@dataclass(frozen=True)
class Report:
    """Every verdict of one check."""

    verdicts: tuple[Verdict, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        """Tell whether no consumer failed and no read is unresolved; ``not_verified`` is never counted as passed."""
        return all(item.verdict != FAILED and not item.unresolved for item in self.verdicts)

    def to_dict(self) -> dict[str, object]:
        """Return the report as a JSON-ready mapping."""
        counts = {name: sum(item.verdict == name for item in self.verdicts) for name in (PASSED, FAILED, NOT_VERIFIED)}
        return {"ok": self.ok, "counts": counts, "verdicts": [item.to_dict() for item in self.verdicts]}

    def to_text(self) -> str:
        """Return a readable summary, one line per finding or reason."""
        lines: list[str] = []
        for item in self.verdicts:
            lines.append(f"{item.verdict}: {item.kind} {item.consumer}")
            lines.extend(f"  {finding.rule}: {finding.message}" for finding in item.findings)
            lines.extend(f"  not verified: {reason}" for reason in item.reasons)
        counts = self.to_dict()["counts"]
        lines.append(f"consumption: {counts}")
        return "\n".join(lines)


def _resolve(sql: str) -> str:
    plain = REF_PLACEHOLDER.sub(lambda match: match.group(1), sql)
    plain = _PLACEHOLDER.sub(lambda match: match.group(1), plain)
    return resolve_identifiers(plain)


def analyze_sql(sql: str) -> SqlFacts:
    """Read the table references, joins, aggregation and unresolved reads of ``sql``.

    ``{{logical}}`` and ``{{ref:<name>}}`` placeholders and ``IDENTIFIER('<name>')`` keep their name.
    A source that is not a table name (``read_files(...)``, ``IDENTIFIER(:param)``, a path query) is
    unresolved, and so is SQL the reader does not recognise (named by ``unrecognised_text``) and a query in
    which no table is found at all.
    """
    plain = _resolve(sql)
    masked = mask_literals(plain)
    tables = table_references(plain)
    unresolved = (*opaque_sources(plain), *(f"unrecognised SQL {text}" for text in unrecognised_text(plain)))
    unresolved = unresolved or (() if tables else (NO_TABLE,))
    joins = tuple(dict.fromkeys(match.group().upper() for match in _JOIN.finditer(masked)))
    if len(tables) > 1 and not joins:
        joins = ("FROM list",)
    aggregations = tuple(
        dict.fromkeys(
            re.sub(r"\s+", " ", match.group().rstrip("( ").upper()) for match in _AGGREGATION.finditer(masked)
        )
    )
    dotted = tuple(
        dict.fromkeys(
            body
            for kind, text, _, _ in _lex(plain)[0]
            if kind == "quoted" and "." in (body := text[1:-1].replace("``", "`").lower())
        )
    )
    return SqlFacts(tables=tables, joins=joins, aggregations=aggregations, unresolved=unresolved, dotted_quotes=dotted)


def _textually_under(table: str, scopes: Iterable[str]) -> bool:
    """Apply the rule from before parts were counted (a scope or under ``scope.``); its failures stay failed."""
    name = table.lower()
    return any(name == scope.lower() or name.startswith(scope.lower() + ".") for scope in scopes)


def _parts(name: str) -> tuple[str, ...] | None:
    """Return the lower-cased parts of a dotted name; ``None`` when a part is empty or still quoted."""
    parts = tuple(name.lower().split("."))
    return None if any(not part or "`" in part for part in parts) else parts


def in_scope(table: str, scopes: Iterable[str]) -> bool:
    """Tell whether ``table`` is proven to sit under a scope; names compare case-insensitively.

    A relation is ``catalog.schema.table``: ``table`` is in scope only when it has exactly those three parts and its
    leading parts equal every part of a scope of one, two or three parts. A name of another part count resolves against
    a catalog or schema the check cannot know offline, so it is never proven in scope.
    """
    parts = _parts(table)
    if parts is None or len(parts) != _RELATION_PARTS:
        return False
    return any(
        scope_parts is not None and scope_parts == parts[: len(scope_parts)]
        for scope_parts in (_parts(scope) for scope in scopes)
    )


def _uncounted_reason(table: str, quoted: Iterable[str]) -> str | None:
    """Say why the parts of ``table`` cannot be counted, or ``None`` when they can."""
    lowered = table.lower()
    if "`" in table or any(body in lowered for body in quoted):
        return "a quoted part holds a dot, so its parts cannot be counted"
    count = len(table.split("."))
    if count == _RELATION_PARTS - 1:
        return "two parts name no catalog, so it resolves against one the check cannot know offline"
    if count != _RELATION_PARTS:
        return f"{count} parts are not a catalog.schema.table name"
    return None


def _place_tables(
    consumer: Consumer, tables: Iterable[str], scopes: Sequence[str], where: str, quoted: Iterable[str] = ()
) -> tuple[list[Finding], list[str]]:
    """Return the out-of-scope findings and the not-verified reasons of ``tables``.

    Narrowing only: a name the textual rule fails is a finding; a name it passes is passed only when its three counted
    parts fall under a scope, and is otherwise not verified with its reason.
    """
    findings: list[Finding] = []
    unverified: list[str] = []
    for table in tables:
        reason = _uncounted_reason(table, quoted) if _textually_under(table, scopes) else None
        if reason:
            unverified.append(f"{where}reads {table!r}: {reason}")
        elif not in_scope(table, scopes):
            message = f"{where}reads {table!r}, outside the {consumer.kind} scopes {list(scopes)}"
            findings.append(Finding(OUT_OF_SCOPE, consumer.id, message))
    return findings, unverified


def _unresolved_reason(dataset: str, read: str) -> str:
    if read == NO_TABLE:
        return f"dataset {dataset!r} names no table the check can resolve offline"
    return f"dataset {dataset!r} reads {read}, which the check cannot resolve offline"


def check_consumer(consumer: Consumer, kind: KindConfig) -> Verdict:
    """Check one consumer against the scopes of its kind and the no-join, no-aggregation rule of its queries."""
    findings: list[Finding] = []
    unresolved: list[str] = []
    if not kind.scopes:
        findings.append(Finding(NO_SCOPES, consumer.id, f"no scopes are declared for {consumer.kind}"))
    else:
        placed, uncounted = _place_tables(consumer, consumer.tables, kind.scopes, "")
        findings += placed
        unresolved += uncounted
    for name, sql in consumer.queries:
        facts = analyze_sql(sql)
        if kind.scopes:
            placed, uncounted = _place_tables(
                consumer, facts.tables, kind.scopes, f"dataset {name!r} ", facts.dotted_quotes
            )
            findings += placed
            unresolved += uncounted
        unresolved += (_unresolved_reason(name, read) for read in facts.unresolved)
        if facts.joins:
            findings.append(Finding(JOIN, consumer.id, f"dataset {name!r} combines tables ({', '.join(facts.joins)})"))
        if facts.aggregations:
            findings.append(
                Finding(AGGREGATION, consumer.id, f"dataset {name!r} aggregates ({', '.join(facts.aggregations)})")
            )
    reasons = (*consumer.unverified, *unresolved)
    if findings:
        return Verdict(consumer.id, consumer.kind, FAILED, tuple(findings), reasons, tuple(unresolved))
    if reasons:
        return Verdict(consumer.id, consumer.kind, NOT_VERIFIED, reasons=reasons, unresolved=tuple(unresolved))
    return Verdict(consumer.id, consumer.kind, PASSED)


def _covers(object_name: str, scope: str) -> bool:
    name, target = object_name.lower(), scope.lower()
    return target == name or target.startswith(name + ".")


def _can_read(governance: GovernanceConfig, reader: str, scope: str) -> bool:
    return any(
        grant.principal == reader and _READ & set(grant.privileges)
        for resource in governance.resources
        if _covers(resource.object, scope)
        for grant in resource.grants
    )


def check_readers(kind_name: str, kind: KindConfig, governance: GovernanceConfig | None) -> Verdict | None:
    """Check that every reader of a kind holds ``SELECT`` on each scope; ``None`` when the kind declares no readers."""
    if not kind.readers:
        return None
    consumer = f"readers of {kind_name}"
    if governance is None:
        return Verdict(consumer, kind_name, NOT_VERIFIED, reasons=("no governance file declared",))
    findings = tuple(
        Finding(READER_ACCESS, consumer, f"{reader!r} holds no SELECT grant covering {scope!r}")
        for reader in kind.readers
        for scope in kind.scopes
        if not _can_read(governance, reader, scope)
    )
    return Verdict(consumer, kind_name, FAILED if findings else PASSED, findings)


def semantic_consumers(config: ConsumptionConfig) -> tuple[Consumer, ...]:
    """Return the declared semantic models as consumers reading their listed tables."""
    return tuple(Consumer(id=model.name, kind="semantic_model", tables=model.tables) for model in config.models)


def run_check(
    config: ConsumptionConfig, consumers: Iterable[Consumer], governance: GovernanceConfig | None = None
) -> Report:
    """Check every consumer and the readers of every declared kind."""
    verdicts = [check_consumer(consumer, config.kind(consumer.kind)) for consumer in consumers]
    for name, kind in config.kinds.items():
        readers = check_readers(name, kind, governance)
        if readers is not None:
            verdicts.append(readers)
    return Report(tuple(verdicts))
