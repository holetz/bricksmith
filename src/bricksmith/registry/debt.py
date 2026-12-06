"""Exemption debt: every exception, override and baselined finding, counted per rule with its age and expiry."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.registry.model import Registry
    from bricksmith.registry.preset import Preset

EXCEPTION = "exception"
OVERRIDE = "override"
BASELINE = "baseline"
OVERRIDE_RULE = "override"


@dataclass(frozen=True)
class DebtEntry:
    """One exemption: what it exempts, why, since when and until when."""

    kind: str
    rule: str
    subject: str
    reason: str = ""
    since: str = ""
    expires: str = ""
    age_days: int | None = None
    days_left: int | None = None

    @property
    def expired(self) -> bool:
        """True when the expiry date is before today."""
        return self.days_left is not None and self.days_left < 0

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "kind": self.kind,
            "rule": self.rule,
            "subject": self.subject,
            "reason": self.reason,
            "since": self.since or None,
            "expires": self.expires or None,
            "age_days": self.age_days,
            "days_left": self.days_left,
            "expired": self.expired,
        }


@dataclass(frozen=True)
class RuleDebt:
    """The debt of one rule: how many exemptions name it, how old, how soon they expire."""

    rule: str
    count: int
    oldest_age_days: int | None
    nearest_expiry: str | None
    expired: int
    ceiling: int | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "rule": self.rule,
            "count": self.count,
            "oldest_age_days": self.oldest_age_days,
            "nearest_expiry": self.nearest_expiry,
            "expired": self.expired,
            "ceiling": self.ceiling,
        }


def rule_of(pattern: str) -> str:
    """Return the rule a finding id or glob names: the text before its first ``:``."""
    return pattern.split(":", 1)[0]


def _days(later: dt.date, earlier: dt.date) -> int:
    return (later - earlier).days


def collect_debt(
    registry: Registry, preset: Preset, baseline: Iterable[str] = (), today: dt.date | None = None
) -> tuple[DebtEntry, ...]:
    """List every exemption, sorted by rule then subject; age is ``None`` where no ``since`` date is declared."""
    today = today or dt.datetime.now(tz=dt.UTC).date()
    raw = [DebtEntry(EXCEPTION, rule_of(e.finding), e.finding, e.reason, e.since, e.expires) for e in preset.exemptions]
    raw.extend(
        DebtEntry(
            OVERRIDE, OVERRIDE_RULE, f"{o.table}.{o.column}", f"{o.reason} (author {o.author})", o.since, o.expires
        )
        for o in registry.overrides
    )
    raw.extend(DebtEntry(BASELINE, rule_of(finding), finding) for finding in sorted(set(baseline)))
    return tuple(sorted((_aged(entry, today) for entry in raw), key=lambda e: (e.rule, e.subject, e.kind)))


def _aged(entry: DebtEntry, today: dt.date) -> DebtEntry:
    age = _days(today, dt.date.fromisoformat(entry.since)) if entry.since else None
    left = _days(dt.date.fromisoformat(entry.expires), today) if entry.expires else None
    return replace(entry, age_days=age, days_left=left)


def per_rule(entries: Iterable[DebtEntry], ceilings: dict[str, int] | None = None) -> tuple[RuleDebt, ...]:
    """Fold the entries into one row per rule, sorted by rule; rules that only a ceiling names count zero."""
    grouped: dict[str, list[DebtEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.rule, []).append(entry)
    for rule in ceilings or {}:
        grouped.setdefault(rule, [])
    rows: list[RuleDebt] = []
    for rule in sorted(grouped):
        members = grouped[rule]
        ages = [e.age_days for e in members if e.age_days is not None]
        dated = sorted(e.expires for e in members if e.expires)
        rows.append(
            RuleDebt(
                rule,
                len(members),
                max(ages) if ages else None,
                dated[0] if dated else None,
                sum(1 for e in members if e.expired),
                (ceilings or {}).get(rule),
            )
        )
    return tuple(rows)
