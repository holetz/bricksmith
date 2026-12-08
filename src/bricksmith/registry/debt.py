"""Exemption debt: every exception, override and baselined finding, counted per rule with its age and expiry."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.registry.errors import fail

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


CEILINGS_VERSION = 1


def load_ceilings(path: Path | str) -> dict[str, int]:
    """Read a ceilings file; a missing file means no ceilings."""
    target = Path(path)
    if not target.exists():
        return {}
    try:
        return _parse_ceilings(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        fail(f"{target}: invalid ceilings file ({error})")


def _parse_ceilings(text: str) -> dict[str, int]:
    data = json.loads(text)
    if data["version"] != CEILINGS_VERSION:
        fail("ceilings file has an unsupported version")
    ceilings = {str(rule): value for rule, value in data["ceilings"].items()}
    if not all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in ceilings.values()):
        msg = "every ceiling must be a non-negative integer"
        raise ValueError(msg)
    return ceilings


def over_ceiling(rows: Iterable[RuleDebt], ceilings: dict[str, int]) -> tuple[str, ...]:
    """Return the rules whose debt is above their ceiling; a rule with no ceiling has ceiling 0."""
    return tuple(sorted(row.rule for row in rows if row.count > ceilings.get(row.rule, 0)))


def raised_ceilings(current: dict[str, int], previous: dict[str, int]) -> tuple[str, ...]:
    """Return the rules whose ceiling is above the previous one; a rule absent from ``previous`` had 0."""
    return tuple(sorted(rule for rule, value in current.items() if value > previous.get(rule, 0)))


def lowered_ceilings(
    rows: Iterable[RuleDebt], existing: dict[str, int] | None
) -> tuple[dict[str, int], tuple[str, ...]]:
    """Return the ceilings a write would record and the rules it refuses to raise.

    Without a file the current counts become the ceilings (first adoption). With one, each rule keeps the
    smaller of its ceiling and its debt, and a rule whose debt is above its ceiling is refused, not raised.
    """
    counts = {row.rule: row.count for row in rows}
    if existing is None:
        return {rule: count for rule, count in counts.items() if count}, ()
    refused = tuple(sorted(rule for rule, count in counts.items() if count > existing.get(rule, 0)))
    kept = {rule: min(ceiling, counts.get(rule, 0)) for rule, ceiling in existing.items()}
    return {rule: value for rule, value in sorted(kept.items()) if value}, refused


def write_ceilings(path: Path | str, ceilings: dict[str, int]) -> None:
    """Write a ceilings file with sorted keys."""
    payload = {"version": CEILINGS_VERSION, "ceilings": dict(sorted(ceilings.items()))}
    Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def ceilings_at(ref: str, path: Path | str, repo: Path | str = ".") -> dict[str, int]:
    """Read the ceilings file as it stood at a git ``ref``; no file there means no ceilings (first adoption)."""
    return ceilings_ref(ref, path, repo) or {}


def ceilings_ref(ref: str, path: Path | str, repo: Path | str = ".") -> dict[str, int] | None:
    """Read the ceilings file at a git ``ref``; ``None`` when the ref holds no file, ``{}`` when it holds no rules."""
    target = Path(path)
    relative = os.path.relpath(target.resolve(), Path(repo).resolve()).replace(os.sep, "/")
    try:
        verified = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],  # noqa: S607
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if verified.returncode != 0:
            fail(f"git ref '{ref}' cannot be resolved in {repo}")
        shown = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(repo), "show", f"{ref}:./{relative}"],  # noqa: S607
            capture_output=True, text=True, check=False,
        )  # fmt: skip
    except OSError as error:
        fail(f"cannot run git ({error})")
    if shown.returncode != 0:
        return None
    try:
        return _parse_ceilings(shown.stdout)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        fail(f"{relative} at {ref}: invalid ceilings file ({error})")
