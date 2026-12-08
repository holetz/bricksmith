"""Move resources between deployment units by unbinding them from one unit's state and binding them into another's.

A migration compares two ownership maps of one project: **before**, the ``bundle units --json`` payload saved at the
revision currently deployed, and **after**, the ownership the working tree computes now. Every address whose unit
changed is a :class:`Move`; it carries the identity ``bundle deployment bind`` needs, derived offline from the current
assembly. :func:`plan` orders the steps and counts the moves that would be recreated instead of moved; nothing here
calls a workspace. :func:`resolve` and :func:`execute` are the ``--apply`` half: every job name and Genie title
resolves before the first unbind (catalog, schema, volume and declared Genie ids are taken as-is), and the Databricks
CLI's own ``bundle deployment unbind``/``bind`` move the state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.dab import adopt, deploy
from bricksmith.errors import ConfigError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.build import Assembly
    from bricksmith.dab.spec import UnitSpec

#: How a move's remote id is known: offline (``catalog``, ``schema``, ``volume``, a ``declared`` Genie id) or
#: resolved at apply time (a job ``name``, a Genie space ``title``).
OFFLINE = frozenset({"catalog", "schema", "volume", "declared"})
UNBIND = "unbind"
BIND = "bind"
#: The pseudo-unit that names the project-root bundle of a project that declared no units: every address the working
#: tree owns was deployed by it, from the project root.
PROJECT_UNIT = "(project)"


@dataclass(frozen=True)
class Identity:
    """What ``bundle deployment bind`` binds a move to: a known id, or a name or title resolved at apply time."""

    how: str
    value: str

    @property
    def offline(self) -> bool:
        """Whether ``value`` already is the remote id."""
        return self.how in OFFLINE

    def to_dict(self) -> dict[str, str]:
        """Return the machine-readable form."""
        return {"how": self.how, "value": self.value}


@dataclass(frozen=True)
class Move:
    """A resource whose owner changed from ``source`` to ``destination``; ``recreation`` says why it cannot move."""

    address: str
    source: str
    source_root: str
    destination: str
    destination_root: str
    identity: Identity | None
    recreation: str = ""

    @property
    def key(self) -> str:
        """The bundle resource key the CLI's bind and unbind take (``nightly`` for ``jobs.nightly``)."""
        return self.address.split(".", 1)[1]

    def to_dict(self) -> dict[str, object]:
        """Return the machine-readable form."""
        return {
            "address": self.address,
            "destination": self.destination,
            "destination_root": self.destination_root,
            "identity": self.identity.to_dict() if self.identity else None,
            "recreation": self.recreation or None,
            "source": self.source,
            "source_root": self.source_root,
        }


@dataclass(frozen=True)
class Step:
    """One CLI call of the migration: unbind ``address`` from ``unit``'s state, or bind it into it."""

    action: str
    address: str
    unit: str
    root: str

    def to_dict(self) -> dict[str, str]:
        """Return the machine-readable form."""
        return {"action": self.action, "address": self.address, "root": self.root, "unit": self.unit}

    def text(self) -> str:
        """Return the plan line."""
        return f"{self.action} {self.address}  {'from' if self.action == UNBIND else 'into'} {self.unit} ({self.root})"


@dataclass(frozen=True)
class Migration:
    """The moves between units, the addresses only one side has, the ordered steps and the units to deploy after."""

    moves: tuple[Move, ...]
    creates: tuple[tuple[str, str], ...]
    removals: tuple[tuple[str, str], ...]
    steps: tuple[Step, ...]
    deploy: tuple[str, ...]

    @property
    def recreations(self) -> tuple[Move, ...]:
        """The moves an unbind and bind cannot carry: the deploy would recreate them."""
        return tuple(move for move in self.moves if move.recreation)

    def to_dict(self) -> dict[str, object]:
        """Return the machine-readable form."""
        return {
            "creates": [{"address": a, "unit": u} for a, u in self.creates],
            "deploy": list(self.deploy),
            "moves": [move.to_dict() for move in self.moves],
            "recreations": len(self.recreations),
            "removals": [{"address": a, "unit": u} for a, u in self.removals],
            "steps": [step.to_dict() for step in self.steps],
        }

    def text(self) -> str:
        """Return the human-readable preview."""
        lines = ["do not deploy a source unit before the migration: its deploy would delete what it moves"]
        lines += [f"move {m.address}: {m.source} -> {m.destination}" for m in self.moves]
        lines += [f"  recreated: {m.address} ({m.recreation})" for m in self.recreations]
        lines += [f"create {a} in {u} (its next deploy creates it)" for a, u in self.creates]
        lines += [f"remove {a} from {u} (its next deploy deletes it)" for a, u in self.removals]
        lines += [f"step {index}: {step.text()}" for index, step in enumerate(self.steps, 1)]
        if any(move.source == PROJECT_UNIT for move in self.moves):
            lines.append("the project-root bundle is retired by this migration: never deploy it again")
        if self.deploy:
            lines.append(f"then deploy: {', '.join(self.deploy)} (bundle plan --unit U --save F, then bundle apply F)")
        lines.append(f"recreations: {len(self.recreations)}")
        return "\n".join(lines)


@dataclass(frozen=True)
class Before:
    """The ownership saved before the change: every address's unit, and each unit's bundle root."""

    owners: Mapping[str, str]
    roots: Mapping[str, str]


def _invalid(path: Path | str, why: str) -> ConfigError:
    return ConfigError(f"{path} is not a `bundle units --json` payload: {why}")


def read_before(path: Path) -> Before:
    """Read a saved ``bundle units --json`` payload; one without units, or of another shape, is a config error."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        msg = f"cannot read a `bundle units --json` payload from {path}"
        raise ConfigError(msg) from None
    units = data.get("units") if isinstance(data, dict) else None
    if not isinstance(units, list) or not units:
        msg = f"{path} declares no deployment units: pass --from-project to migrate a project-root bundle"
        raise ConfigError(msg)
    return parse_before(units, path)


def parse_before(units: Sequence[object], path: Path | str = "--from") -> Before:
    """Return the ownership a payload's ``units`` list carries; an address owned twice is a configuration error."""
    owners: dict[str, str] = {}
    roots: dict[str, str] = {}
    for unit in units:
        name = unit.get("name") if isinstance(unit, dict) else None
        root = unit.get("root") if isinstance(unit, dict) else None
        owns = unit.get("owns") if isinstance(unit, dict) else None
        if not isinstance(name, str) or not isinstance(root, str) or not isinstance(owns, list):
            raise _invalid(path, "every unit needs a name, a root and an owns list")
        roots[name] = root
        for item in owns:
            address = item.get("address") if isinstance(item, dict) else None
            if not isinstance(address, str) or "." not in address:
                raise _invalid(path, f"unit {name} owns an entry without an address")
            if address in owners:
                raise _invalid(path, f"units {owners[address]} and {name} both own {address}")
            owners[address] = name
    return Before(owners, roots)


def project_before(assembly: Assembly) -> Before:
    """Return the ownership of a project with no units: the project-root bundle owns every address of ``assembly``.

    The working tree stands for what that bundle deployed. Only a job or a Genie space matched by title that it never
    deployed fails to resolve at ``--apply`` before the first unbind; a catalog, schema, volume or declared Genie id
    is bound as-is, so the CLI refuses one it never deployed at its own step.
    """
    return Before(dict.fromkeys(assembly.owners, PROJECT_UNIT), {PROJECT_UNIT: "."})


def _deployed(assembly: Assembly) -> dict[str, str]:
    """Map every address the selected target deploys to the offline identity its kind binds by."""
    resources = assembly.resources
    found: dict[str, str] = {}
    found.update({f"catalogs.{c.key}": c.name for c in resources.catalogs if c.managed})
    found.update({f"schemas.{s.key}": f"{s.catalog}.{s.name}" for s in resources.schemas if s.managed})
    found.update({f"volumes.{v.key}": f"{v.catalog}.{v.schema}.{v.name}" for v in resources.volumes if v.managed})
    found.update({f"jobs.{j.key}": j.name for j in resources.jobs})
    found.update({f"genie_spaces.{g.key}": g.title for g in resources.genie_spaces})
    found.update(dict.fromkeys(resources.preserved, ""))
    return found


def identity(address: str, value: str, adopted: Mapping[str, str]) -> Identity | None:
    """Return the bind identity of ``address`` (``value`` is its name, title or full name); ``None`` when unbindable."""
    kind = address.split(".", 1)[0]
    if kind == "genie_spaces":
        explicit = adopted.get(address)
        return Identity("declared", explicit) if explicit else Identity("title", value)
    how = {"catalogs": "catalog", "schemas": "schema", "volumes": "volume", "jobs": "name"}.get(kind)
    return Identity(how, value) if how and value else None


def plan(
    before: Before, assembly: Assembly, units: Sequence[UnitSpec], adopted: Mapping[str, str] | None = None
) -> Migration:
    """Compare ``before`` with the current ownership of ``assembly`` (built for one target, not sliced to a unit).

    ``units`` are the units declared now and ``adopted`` the ``[adopt]`` ids by address. An address the selected
    target does not deploy moves nothing there. A move is a recreation when its kind has no bind identity (a
    hand-written ``preserved`` entry) or when its source unit is no longer declared, so its unbind cannot run.
    The project-root bundle (:data:`PROJECT_UNIT`) is a source whose root always exists.
    """
    after = {address: owner.unit for address, owner in assembly.owners.items()}
    roots = {unit.name: unit.root for unit in units}
    deployed = _deployed(assembly)
    moves: list[Move] = []
    for address in sorted(set(before.owners) & set(after)):
        source, destination = before.owners[address], after[address]
        if source == destination or address not in deployed:
            continue
        found = identity(address, deployed[address], adopted or {})
        why = ""
        if found is None:
            why = "a hand-written resource has no bind identity"
        elif source not in roots and source != PROJECT_UNIT:
            why = f"source unit {source} is no longer declared, so nothing can unbind it"
        source_root = roots.get(source) or before.roots.get(source, "")
        moves.append(Move(address, source, source_root, destination, roots[destination], found, why))
    creates = tuple((a, after[a]) for a in sorted(set(after) - set(before.owners)))
    removals = tuple((a, before.owners[a]) for a in sorted(set(before.owners) - set(after)))
    position = {name: index for index, name in enumerate(assembly.unit_order)}
    last = len(position)
    movable = [move for move in moves if not move.recreation]
    unbinds = sorted(movable, key=lambda m: (m.source, m.address))
    binds = sorted(movable, key=lambda m: (position.get(m.destination, last), m.destination, m.address))
    steps = (
        *(Step(UNBIND, m.address, m.source, m.source_root) for m in unbinds),
        *(Step(BIND, m.address, m.destination, m.destination_root) for m in binds),
    )
    affected = {unit for move in moves for unit in (move.source, move.destination) if unit in roots}
    deploy = tuple(sorted(affected, key=lambda name: (position.get(name, last), name)))
    return Migration(tuple(moves), creates, removals, steps, deploy)


def resolve(
    migration: Migration,
    assembly: Assembly,
    adopted: Mapping[str, str],
    *,
    job_ids: Callable[[Mapping[str, str]], Mapping[str, int]],
    remote: Callable[[], Iterable[tuple[str, str]]],
) -> dict[str, str]:
    """Return the remote id of every movable resource, by address, before anything is unbound.

    Only a job name and a Genie title are proven against the workspace here; a catalog, schema, volume or declared
    Genie id is taken as-is, offline, and is not proven deployed.

    ``job_ids`` resolves job names (mapped to the unit that deploys them) to ids and refuses a missing or repeated
    name; ``remote`` lists ``(space id, title)`` of the workspace's Genie spaces and runs only when a space binds by
    title. A space no remote title matches, or several do, is a :class:`ValidationError` naming every one.
    """
    movable = [move for move in migration.moves if not move.recreation and move.identity is not None]
    ids = {move.address: move.identity.value for move in movable if move.identity and move.identity.offline}
    wanted = {m.identity.value: m.destination for m in movable if m.identity and m.identity.how == "name"}
    resolved = job_ids(wanted) if wanted else {}
    ids.update({m.address: str(resolved[m.identity.value]) for m in movable if m.identity and m.identity.how == "name"})
    titled = {m.key for m in movable if m.identity and m.identity.how == "title"}
    if not titled:
        return ids
    spaces = [space for space in assembly.resources.genie_spaces if space.key in titled]
    problems: list[str] = []
    for found in adopt.match(spaces, adopted, remote()):
        if found.bindable:
            ids[found.address] = found.ids[0]
        else:
            problems.append(found.text())
    if problems:
        msg = f"cannot resolve every moved resource, so nothing was unbound: {'; '.join(problems)}"
        raise ValidationError(msg)
    return ids


def execute(  # noqa: PLR0913 - the scope and the loader environment are explicit
    migration: Migration,
    project: Path,
    ids: Mapping[str, str],
    context: ExecutionContext,
    target: str | None,
    *,
    environment: Callable[[str, tuple[str, ...]], Mapping[str, str]],
) -> tuple[tuple[Step, str], ...]:
    """Run every step in order with the Databricks CLI and return each step's outcome; stop at the first refusal.

    An unbind runs in the source unit's root with the loader keeping what that unit releases; ``environment(unit,
    keep)`` returns the loader's variables for a unit. Steps after a refusal are ``not run``.
    """
    releases: dict[str, tuple[str, ...]] = {}
    for step in migration.steps:
        if step.action == UNBIND:
            releases[step.unit] = (*releases.get(step.unit, ()), step.address)
    outcomes: list[tuple[Step, str]] = []
    failed = False
    for step in migration.steps:
        if failed:
            outcomes.append((step, "not run"))
            continue
        key = step.address.split(".", 1)[1]
        if step.action == UNBIND:
            args, keep = ["bundle", "deployment", "unbind", key], releases[step.unit]
        else:
            args, keep = ["bundle", "deployment", "bind", key, ids[step.address], "--auto-approve"], ()
        args += deploy.scope_flags(context, target)
        env = {**deploy.child_environment(context), **environment(step.unit, keep)}
        result = deploy.run_cli(args, project / step.root, env)
        if result.returncode == 0:
            outcomes.append((step, "unbound" if step.action == UNBIND else "bound"))
            continue
        failed = True
        detail = (result.stderr or result.stdout).strip().splitlines()
        outcomes.append((step, f"failed (exit {result.returncode}): {detail[-1] if detail else 'no output'}"))
    return tuple(outcomes)
