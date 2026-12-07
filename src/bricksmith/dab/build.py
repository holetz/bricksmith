"""Build the resource set from the metadata graph, the project mappings and the bundle settings."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bricksmith.dab.genie import load_specs, render_space
from bricksmith.dab.jobs import Findings, assemble_jobs
from bricksmith.dab.model import CatalogResource, ResourceSet, SchemaResource, VolumeResource
from bricksmith.dab.paths import apply_paths
from bricksmith.dab.spec import ScopeOptions, load_settings
from bricksmith.dab.units import (
    assign,
    deploy_order,
    job_units,
    pin_artifact,
    require_unit,
    started_jobs,
    unit_contracts,
    unit_slice,
    unpinned_units,
)
from bricksmith.graph import load_graph
from bricksmith.graph.build import graph_naming
from bricksmith.tasks.diagnostics import ERROR, Diagnostic
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.jobs import JobEdge
    from bricksmith.dab.spec import BundleSettings
    from bricksmith.dab.units import Owner, UnitContract
    from bricksmith.graph import TaskGraph
    from bricksmith.tasks.naming import Naming
    from bricksmith.tasks.project import Project

_PRESERVED = re.compile(r"[a-z_]+\.[A-Za-z0-9_]+")
_VOLUME_TYPES = ("MANAGED", "EXTERNAL")
_SCOPE_PARTS = 2


@dataclass(frozen=True)
class Assembly:
    """The outcome of building resources: the set (complete even when invalid) and every finding.

    ``owners`` maps every address of the project to its deployment unit (empty without units);
    ``unit`` names the unit ``resources`` was sliced to, or is empty. ``contracts`` are the cross-job
    contracts between units, ``unit_after`` the units each unit deploys after and ``unit_order`` a deploy
    order. ``started`` maps the jobs of other units the slice starts, by key, to the name they resolve by.
    """

    resources: ResourceSet
    diagnostics: tuple[Diagnostic, ...]
    owners: Mapping[str, Owner] = field(default_factory=dict)
    unit: str = ""
    contracts: tuple[UnitContract, ...] = ()
    unit_after: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    unit_order: tuple[str, ...] = ()
    started: Mapping[str, str] = field(default_factory=dict)

    @property
    def errors(self) -> tuple[Diagnostic, ...]:
        """Return the findings that block deployment."""
        return tuple(item for item in self.diagnostics if item.severity == ERROR)

    @property
    def ok(self) -> bool:
        """Tell whether the set can be deployed."""
        return not self.errors


def resource_key(*parts: str) -> str:
    """Return a bundle resource key from physical name parts (non-word characters become ``_``)."""
    return re.sub(r"\W+", "_", "_".join(parts)).strip("_")


def _scoped(options: ScopeOptions | None, *, default: bool) -> tuple[bool, str, str, tuple[str, ...]]:
    if options is None:
        return default, "", "", ()
    return (default if options.managed is None else options.managed), options.owner, options.comment, options.targets


def _structure(  # noqa: C901 - catalogs, schemas, volumes and their collisions in one pass
    graph: TaskGraph,
    settings: BundleSettings,
    naming: Naming,
    findings: Findings,
) -> tuple[list[CatalogResource], list[SchemaResource], list[VolumeResource]]:
    scopes = {node.scope for node in graph.tasks} | set(settings.schemas)
    catalogs: dict[str, CatalogResource] = {}
    schemas: dict[str, SchemaResource] = {}
    physical_scope: dict[tuple[str, str], str] = {}
    for scope in sorted(scopes):
        parts = scope.split(".")
        if len(parts) != _SCOPE_PARTS:
            findings.error("unknown_scope", scope, "a schema scope must be 'catalog.schema'")
            continue
        logical_catalog, logical_schema = parts
        catalog = naming.catalog(logical_catalog)
        schema = naming.schema(logical_schema)
        if (catalog, schema) in physical_scope:
            message = f"scopes {physical_scope[catalog, schema]} and {scope} map to {catalog}.{schema}"
            findings.error("resource_collision", scope, message)
        physical_scope[catalog, schema] = scope
        if logical_catalog not in catalogs:
            managed, owner, comment, targets = _scoped(
                settings.catalogs.get(logical_catalog), default=settings.manage_catalogs
            )
            catalogs[logical_catalog] = CatalogResource(
                resource_key(catalog), catalog, managed, owner, comment, targets
            )
        managed, owner, comment, targets = _scoped(settings.schemas.get(scope), default=settings.manage_schemas)
        key = resource_key(catalog, schema)
        schemas[scope] = SchemaResource(key, scope, catalog, schema, managed, owner, comment, targets)
    for name in sorted(set(settings.catalogs) - set(catalogs)):
        findings.error("unknown_scope", name, "[bundle.catalogs] names a catalog that no scope uses")
    volumes: list[VolumeResource] = []
    for spec in settings.volumes:
        schema = schemas.get(spec.schema)
        if schema is None:
            findings.error("unknown_scope", spec.key, f"volume schema {spec.schema!r} is not a known scope")
            continue
        if spec.volume_type not in _VOLUME_TYPES:
            findings.error("unsupported_option", spec.key, f"volume_type must be one of {', '.join(_VOLUME_TYPES)}")
        volumes.append(
            VolumeResource(
                key=resource_key(schema.catalog, schema.name, spec.name or spec.key),
                schema_scope=spec.schema,
                catalog=schema.catalog,
                schema=schema.name,
                name=spec.name or spec.key,
                volume_type=spec.volume_type,
                managed=spec.managed,
                owner=spec.owner,
                comment=spec.comment,
                targets=spec.targets,
            )
        )
    for kind, items in (("schemas", list(schemas.values())), ("volumes", volumes)):
        seen: dict[str, str] = {}
        for item in items:
            label = getattr(item, "scope", None) or item.name
            if item.key in seen and seen[item.key] != label:
                findings.error(
                    "key_collision", item.key, f"{kind} {seen[item.key]} and {label} share the key {item.key!r}"
                )
            seen[item.key] = label
    return list(catalogs.values()), list(schemas.values()), volumes


def _visible(targets: tuple[str, ...], target: str | None) -> bool:
    return target is None or not targets or target in targets


def assemble(  # noqa: PLR0913 - target, context, unit and keep are keyword-only
    graph: TaskGraph,
    project: Project,
    settings: BundleSettings,
    *,
    target: str | None = None,
    context: ExecutionContext | None = None,
    unit: str | None = None,
    keep: Iterable[str] = (),
) -> Assembly:
    """Build and validate the resource set; ``target`` keeps only the resources scoped to it.

    Physical names follow ``target`` (else the context's bundle target) like the graph's. Validation
    and unit ownership run over every target first, so a target filter can never hide an error.
    ``unit`` keeps only the resources that deployment unit owns, plus the addresses in ``keep`` (what a unit
    migration still unbinds from it).
    """
    require_unit(settings, unit)
    findings = Findings()
    if not graph.ok:
        for item in graph.errors:
            findings.error("invalid_graph", item.subject, f"{item.code}: {item.message}")
    naming = graph_naming(project, context, target)
    catalogs, schemas, volumes = _structure(graph, settings, naming, findings)
    edges: list[JobEdge] = []
    jobs = assemble_jobs(graph, settings.jobs, settings, findings, unit_of_job=job_units(graph, settings), edges=edges)
    for entry in settings.preserved:
        if not _PRESERVED.fullmatch(entry):
            findings.error("invalid_preserved", entry, "preserved entries look like 'jobs.legacy_export'")
    python_defined = {
        *(f"schemas.{s.key}" for s in schemas if s.managed),
        *(f"volumes.{v.key}" for v in volumes if v.managed),
        *(f"catalogs.{c.key}" for c in catalogs if c.managed),
        *(f"jobs.{j.key}" for j in jobs),
    }
    for entry in sorted(set(settings.preserved) & python_defined):
        findings.error("preserved_collision", entry, "a hand-written resource has the same key as a Python-defined one")
    genie_spaces = tuple(
        space
        for spec in apply_paths(settings, load_specs(project.root, settings.genie_spaces, findings), findings)
        if (space := render_space(spec, graph, findings)) is not None
    )
    owners = assign(
        graph,
        settings,
        ResourceSet(
            catalogs=tuple(catalogs),
            schemas=tuple(schemas),
            volumes=tuple(volumes),
            jobs=jobs,
            preserved=tuple(sorted(set(settings.preserved))),
            genie_spaces=genie_spaces,
        ),
        findings,
    )
    resources = ResourceSet(
        catalogs=tuple(c for c in catalogs if _visible(c.targets, target)),
        schemas=tuple(s for s in schemas if _visible(s.targets, target)),
        volumes=tuple(v for v in volumes if _visible(v.targets, target)),
        jobs=tuple(j for j in jobs if _visible(j.targets, target)),
        preserved=tuple(sorted(set(settings.preserved))),
        target=target or "",
        genie_spaces=tuple(g for g in genie_spaces if _visible(g.targets, target)),
    )
    unpinned_units(settings, jobs, owners, findings)
    contracts = unit_contracts(edges, owners)
    unit_after, unit_order = (
        deploy_order((u.name for u in settings.units), contracts, findings) if settings.units else ({}, ())
    )
    started: dict[str, str] = {}
    if unit is not None:
        resources = pin_artifact(unit_slice(resources, owners, unit, keep=keep), settings, unit)
        started = started_jobs(resources, jobs)
    return Assembly(
        resources, tuple(sorted(findings.items)), owners, unit or "", contracts, unit_after, unit_order, started
    )


def build_resources(
    root: Path | str = ".",
    *,
    target: str | None = None,
    context: ExecutionContext | None = None,
    unit: str | None = None,
    keep: Iterable[str] = (),
) -> Assembly:
    """Load the project under ``root`` offline (no Spark, no ``databricks-bundles``) and assemble its resources.

    ``unit`` keeps only what that deployment unit owns, plus the addresses in ``keep``.
    """
    project = load_project(root)
    graph = load_graph(root, context=context, target=target)
    return assemble(graph, project, load_settings(root), target=target, context=context, unit=unit, keep=keep)
