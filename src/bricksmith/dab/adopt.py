"""Adopt existing remote Genie spaces into a bundle by binding them, instead of creating duplicates.

:func:`match` decides, per declared space, which remote space it is: the id declared in ``[adopt]``, else the one
remote space with the exact same title. Several matches are never guessed. :func:`bind` runs the Databricks CLI's own
``bundle deployment bind``; bricksmith never writes deployment state. Nothing here changes a workspace until a
caller passes the matches to :func:`bind`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.dab import deploy

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import GenieSpaceResource

DECLARED = "declared"
TITLE = "title"
CREATE = "create"
AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class Match:
    """What a declared space is bound to: one remote id (``declared``, ``title``), nothing (``create``) or several."""

    key: str
    how: str
    ids: tuple[str, ...] = ()

    @property
    def address(self) -> str:
        """The resource address (``genie_spaces.sales``)."""
        return f"genie_spaces.{self.key}"

    @property
    def bindable(self) -> bool:
        """Whether exactly one remote id is known."""
        return self.how in {DECLARED, TITLE}

    def to_dict(self) -> dict[str, object]:
        """Return the machine-readable form."""
        return {"address": self.address, "how": self.how, "ids": list(self.ids)}

    def text(self) -> str:
        """Return the preview line."""
        if self.bindable:
            return f"bind {self.address} -> {self.ids[0]} ({self.how})"
        if self.how == AMBIGUOUS:
            return f"ambiguous {self.address}: {len(self.ids)} remote spaces share the title ({', '.join(self.ids)})"
        return f"create {self.address}: no remote space matches; the deploy creates it"


def match(
    spaces: Iterable[GenieSpaceResource], declared: Mapping[str, str], remote: Iterable[tuple[str, str]]
) -> tuple[Match, ...]:
    """Return one :class:`Match` per space, sorted by key; ``remote`` is ``(space id, title)`` of every space seen."""
    by_title: dict[str, list[str]] = {}
    for space_id, title in remote:
        by_title.setdefault(title, []).append(space_id)
    found: list[Match] = []
    for space in sorted(spaces, key=lambda item: item.key):
        explicit = declared.get(f"genie_spaces.{space.key}")
        ids = tuple(sorted(by_title.get(space.title, ())))
        if explicit:
            found.append(Match(space.key, DECLARED, (explicit,)))
        elif len(ids) == 1:
            found.append(Match(space.key, TITLE, ids))
        elif ids:
            found.append(Match(space.key, AMBIGUOUS, ids))
        else:
            found.append(Match(space.key, CREATE))
    return tuple(found)


def bind(matches: Iterable[Match], bundle_root: Path, context: ExecutionContext, target: str | None) -> dict[str, str]:
    """Bind every bindable match with ``databricks bundle deployment bind``; return ``address -> outcome`` lines.

    A refusal of the CLI (an id that does not exist, a resource already bound) is reported on its line, never hidden.
    """
    outcomes: dict[str, str] = {}
    for item in matches:
        if not item.bindable:
            continue
        args = [
            "bundle",
            "deployment",
            "bind",
            item.key,
            item.ids[0],
            "--auto-approve",
            *deploy.scope_flags(context, target),
        ]
        result = deploy.run_cli(args, bundle_root, deploy.child_environment(context))
        if result.returncode == 0:
            outcomes[item.address] = "bound"
        else:
            detail = (result.stderr or result.stdout).strip().splitlines()
            outcomes[item.address] = f"failed (exit {result.returncode}): {detail[-1] if detail else 'no output'}"
    return outcomes
