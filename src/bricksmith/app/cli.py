"""``bricksmith app``: serve the monitoring workspace locally, or as a Databricks App on behalf of the calling user.

FastAPI, uvicorn and the SDK are imported only when the verb runs (the ``app`` extra), so ``bricksmith --help`` and
the root import stay light. ``--lakebase-instance`` (Provisioned) or ``--lakebase-endpoint`` (Autoscaling) turns on the
Lakebase read accelerator (:mod:`bricksmith.app.lakebase`, the ``postgres`` extra) over the serving tables; host, port
and database default to the ``PGHOST``, ``PGPORT`` and ``PGDATABASE`` a Databricks App's database resource sets.
"""

from __future__ import annotations

import hashlib
import os
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from bricksmith.app.access import Access, Groups, parse_role_groups
from bricksmith.app.cache import ReadCache
from bricksmith.app.lakebase import Accelerator, Minter, Store, autoscaling_minter, provisioned_minter
from bricksmith.app.writeback import MAX_IGNORE_DAYS, Policy
from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, BricksmithError, UsageError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI

    from bricksmith.monitor.operations import Operations
    from bricksmith.monitor.settings_ops import SettingsOperations

DEFAULT_PORT = 8765
MONITORS = ("stability", "model")
_IDENTITIES = 256
_LAKEBASE_OPTIONS = ("host", "port", "database", "schema", "sync")
type OpsFactory = Callable[[str | None], Mapping[str, Operations]]


class _LazyJobs:
    """The app identity's jobs client, created on the first call so a read never needs the app's credentials."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - forwards to the JobsAPI
        return getattr(self._factory(), name)


def monitors_for(args: argparse.Namespace) -> Callable[[str | None], Mapping[str, Operations]]:
    """Return the factory of monitors: one explicit profile locally, the caller's own token on behalf of the user."""
    from bricksmith.clients import Clients, import_extra  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.monitor.model.ops import ModelOperations  # noqa: PLC0415
    from bricksmith.monitor.stability.ops import Operations as StabilityOperations  # noqa: PLC0415
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

    kinds = tuple(dict.fromkeys(args.monitor or MONITORS))

    def build(workspace: Any, jobs: Any = None) -> dict[str, Operations]:  # noqa: ANN401 - a WorkspaceClient, a JobsAPI
        jobs = jobs or workspace.jobs
        sql = SqlRunner(workspace, args.warehouse)
        built: dict[str, Operations] = {}
        if "stability" in kinds:
            built["stability"] = StabilityOperations(
                sql, args.scope, prefix=args.stability_prefix, jobs=jobs, serving=getattr(args, "serving", False)
            )
        if "model" in kinds:
            built["model"] = ModelOperations(
                sql, args.scope, prefix=args.model_prefix, jobs=jobs, serving=getattr(args, "serving", False)
            )
        return built

    if args.on_behalf_of:
        host = os.environ.get("DATABRICKS_HOST", "")
        if not host:
            msg = (
                "--on-behalf-of needs DATABRICKS_HOST; the user's token arrives in the x-forwarded-access-token header"
            )
            raise UsageError(msg)
        sdk = import_extra("databricks.sdk", "app")
        # The platform forwards no jobs scope: the user's token reads and writes through the warehouse, and the run is
        # started by the app's own identity (CAN_MANAGE_RUN on the bound job), after the app's role check passed.
        app_jobs: list[Any] = []

        def own_jobs() -> Any:  # noqa: ANN401 - a JobsAPI
            if not app_jobs:
                app_jobs.append(sdk.WorkspaceClient().jobs)
            return app_jobs[0]

        return lambda token: build(sdk.WorkspaceClient(host=host, token=token, auth_type="pat"), _LazyJobs(own_jobs))
    monitors = build(Clients(context_from_args(args)).workspace())
    return lambda _token: monitors


def settings_for(args: argparse.Namespace) -> Callable[[str | None], SettingsOperations] | None:
    """Return the factory of the settings table (``None`` without ``--settings-table``), built like the monitors."""
    if not getattr(args, "settings_table", None):
        return None
    from bricksmith.clients import Clients, import_extra  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.monitor.errors import MonitorError  # noqa: PLC0415
    from bricksmith.monitor.settings_ops import SettingsOperations, settings_table  # noqa: PLC0415
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

    try:
        table = settings_table(args.settings_table)
    except MonitorError as error:
        msg = f"--settings-table: {error.message}"
        raise UsageError(msg) from None
    if args.on_behalf_of:
        host = os.environ.get("DATABRICKS_HOST", "")
        sdk = import_extra("databricks.sdk", "app")
        return lambda token: SettingsOperations(
            SqlRunner(sdk.WorkspaceClient(host=host, token=token, auth_type="pat"), args.warehouse), table
        )
    ops = SettingsOperations(SqlRunner(Clients(context_from_args(args)).workspace(), args.warehouse), table)
    return lambda _token: ops


def groups_for(host: str) -> Callable[[str | None], Groups]:
    """Return the reader of a caller's workspace groups and display name, through the caller's own token."""
    from bricksmith.clients import import_extra  # noqa: PLC0415 - heavy integration, loaded where used

    def read(token: str | None) -> Groups:
        sdk = import_extra("databricks.sdk", "app")
        me = sdk.WorkspaceClient(host=host, token=token, auth_type="pat").current_user.me()
        return Groups((g.display for g in (me.groups or []) if g.display), display_name=me.display_name or "")

    return read


def access_for(args: argparse.Namespace) -> Access:
    """Return the access rules from the options: the role map, the group reader and the local author."""
    roles = parse_role_groups(args.role_group or [])
    if roles and not args.on_behalf_of:
        msg = "--role-group needs --on-behalf-of: groups are read from the caller's token"
        raise UsageError(msg)
    if args.author and args.on_behalf_of:
        msg = "--author is for a local run; on behalf of the user the forwarded email signs every write"
        raise UsageError(msg)
    host = os.environ.get("DATABRICKS_HOST", "")
    return Access(roles, groups_for=groups_for(host) if roles else None, local_author=args.author)


def cache_for(args: argparse.Namespace) -> ReadCache:
    """Return the read cache from the options (the defaults when the options are absent)."""
    size = getattr(args, "cache_size", 512)
    probe = getattr(args, "cache_probe_seconds", 5.0)
    stale = getattr(args, "cache_stale_seconds", 60.0)
    if size < 1 or probe < 0 or stale < 0:
        msg = "--cache-size must be at least 1, --cache-probe-seconds and --cache-stale-seconds at least 0"
        raise UsageError(msg)
    return ReadCache(max_entries=size, probe_seconds=probe, stale_seconds=stale)


def lakebase_for(args: argparse.Namespace) -> Accelerator | None:
    """Return the Lakebase accelerator from the options; ``None`` when neither an instance nor an endpoint is given."""
    instance, endpoint = getattr(args, "lakebase_instance", None), getattr(args, "lakebase_endpoint", None)
    if not instance and not endpoint:
        given = [f"--lakebase-{name}" for name in _LAKEBASE_OPTIONS if getattr(args, f"lakebase_{name}", None)]
        if given:
            msg = f"{', '.join(given)} need a credential source: --lakebase-instance or --lakebase-endpoint"
            raise UsageError(msg)
        return None
    if instance and endpoint:
        msg = "give --lakebase-instance (Provisioned) or --lakebase-endpoint (Autoscaling), not both"
        raise UsageError(msg)
    if not getattr(args, "serving", False):
        msg = "the Lakebase accelerator reads the synced serving tables: add --serving"
        raise UsageError(msg)
    host = getattr(args, "lakebase_host", None) or os.environ.get("PGHOST", "")
    database = getattr(args, "lakebase_database", None) or os.environ.get("PGDATABASE", "")
    port = getattr(args, "lakebase_port", None) or os.environ.get("PGPORT") or "5432"
    schema = getattr(args, "lakebase_schema", None) or args.scope.rsplit(".", 1)[-1]
    if not host or not database or not str(port).isdigit():
        msg = "the Lakebase accelerator needs --lakebase-host and --lakebase-database (or PGHOST and PGDATABASE)"
        raise UsageError(msg)
    store = Store(host=host, database=database, schema=schema, port=int(port))
    names = tuple(getattr(args, "lakebase_sync", None) or ())
    return Accelerator(store, sync=_sync_for(args, names) if names else None)


def _sync_for(args: argparse.Namespace, names: tuple[str, ...]) -> Callable[[], list[str]]:
    """Return the sync of ``names``, started by the app's own identity (or the local profile)."""
    from bricksmith.clients import Clients, import_extra  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.monitor.lakebase import sync_tables, synced_names  # noqa: PLC0415

    try:
        synced_names(list(names), "--lakebase-sync")
    except BricksmithError as error:
        raise UsageError(error.message) from None

    def sync() -> list[str]:
        if args.on_behalf_of:
            return sync_tables(import_extra("databricks.sdk", "app").WorkspaceClient(), names)
        return sync_tables(Clients(context_from_args(args)).workspace(), names)

    return sync


def accelerated(base: OpsFactory, args: argparse.Namespace, accelerator: Accelerator) -> OpsFactory:
    """Return ``base`` with the serving reads answered from Lakebase as the caller (or the local profile)."""
    from bricksmith.clients import Clients, import_extra  # noqa: PLC0415 - heavy integration, loaded where used

    instance, endpoint = getattr(args, "lakebase_instance", None), getattr(args, "lakebase_endpoint", None)

    def minter(client: Any) -> Minter:  # noqa: ANN401 - a WorkspaceClient
        return provisioned_minter(client, instance) if instance else autoscaling_minter(client, endpoint or "")

    if not args.on_behalf_of:
        local: list[tuple[str, Minter]] = []

        def build_local(token: str | None) -> Mapping[str, Operations]:
            if not local:
                client = Clients(context_from_args(args)).workspace()
                local.append((str(client.current_user.me().user_name), minter(client)))
            return accelerator.wrap(base(token), *local[0])

        return build_local
    host = os.environ.get("DATABRICKS_HOST", "")
    sdk = import_extra("databricks.sdk", "app")
    users: OrderedDict[str, str] = OrderedDict()

    def build(token: str | None) -> Mapping[str, Operations]:
        client = sdk.WorkspaceClient(host=host, token=token, auth_type="pat")
        key = hashlib.sha256((token or "").encode()).hexdigest()
        if key not in users:  # the Postgres user is the caller's own name, read once per forwarded token
            users[key] = str(client.current_user.me().user_name)
            while len(users) > _IDENTITIES:
                users.popitem(last=False)
        return accelerator.wrap(base(token), users[key], minter(client))

    return build


def build_app(args: argparse.Namespace) -> tuple[FastAPI, str, int]:
    """Return the app and the address it listens on, from the parsed options."""
    if not args.warehouse or not args.scope:
        msg = "the app needs --warehouse and --scope (catalog.schema of the monitoring tables)"
        raise UsageError(msg)
    from bricksmith.clients import import_extra  # noqa: PLC0415 - heavy integration, loaded where used

    import_extra("fastapi", "app")
    from bricksmith.app.server import create_app  # noqa: PLC0415 - imports FastAPI

    host = "0.0.0.0" if args.on_behalf_of else args.host  # noqa: S104 - an app listens for the platform proxy
    port = int(os.environ.get("DATABRICKS_APP_PORT") or args.port) if args.on_behalf_of else args.port
    allowed = tuple(args.allow_host) if args.on_behalf_of else (f"localhost:{port}", f"127.0.0.1:{port}")
    if args.on_behalf_of and not allowed:
        msg = "--on-behalf-of needs --allow-host: the host name the platform proxy forwards"
        raise UsageError(msg)
    access = access_for(args)
    cache = None if getattr(args, "no_cache", False) else cache_for(args)
    policy = Policy(ignore_days=args.ignore_days, ignore_max_days=args.ignore_max_days)
    lakebase = lakebase_for(args)
    ops_for = monitors_for(args)
    if lakebase is not None:
        ops_for = accelerated(ops_for, args, lakebase)
    app = create_app(
        ops_for, allowed_hosts=allowed, job_id=args.job, on_behalf_of=args.on_behalf_of, access=access,
        policy=policy, cache=cache, settings_for=settings_for(args), lakebase=lakebase,
    )  # fmt: skip
    return app, host, port


def _serve(args: argparse.Namespace) -> int:
    from bricksmith.clients import import_extra  # noqa: PLC0415 - heavy integration, loaded where used

    app, host, port = build_app(args)
    uvicorn = import_extra("uvicorn", "app")
    emit(args, {"url": f"http://{host}:{port}"}, f"monitoring workspace on http://{host}:{port} (Ctrl+C stops it)")
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``app``."""
    parser = subparsers.add_parser(
        "app",
        help="serve the monitoring workspace over stability and model monitoring (local, or a Databricks App)",
        parents=[global_parent()],
    )
    parser.add_argument("--warehouse", help="SQL warehouse id every query runs on")
    parser.add_argument("--scope", help="catalog.schema of the monitoring tables")
    parser.add_argument(
        "--monitor", action="append", choices=MONITORS, help="a monitor to serve (repeatable; default both)"
    )
    parser.add_argument("--stability-prefix", default="stability_", help="stability table prefix (default stability_)")
    parser.add_argument(
        "--model-prefix", default="model_monitoring_", help="model monitoring table prefix (default model_monitoring_)"
    )
    parser.add_argument(
        "--serving",
        action="store_true",
        help="read status and alerts from the serving tables the monitors' runs write (declare serving: true)",
    )
    parser.add_argument("--no-cache", action="store_true", help="answer every read from the warehouse (cache off)")
    parser.add_argument(
        "--cache-size", type=int, default=512, help="reads the cache holds, per identity and query (default 512)"
    )
    parser.add_argument(
        "--cache-probe-seconds",
        type=float,
        default=5.0,
        help="at most how often the data version is probed per user and monitor (default 5)",
    )
    parser.add_argument(
        "--cache-stale-seconds",
        type=float,
        default=60.0,
        help="how long a read whose data moved may still be served while it refreshes (default 60)",
    )
    parser.add_argument(
        "--job", help="workspace job id the reprocess (its runner takes --reprocess) and model rerun actions start"
    )
    parser.add_argument(
        "--ignore-days", type=int, default=7, help="days an ignore lasts unless the user picks a date (default 7)"
    )
    parser.add_argument(
        "--ignore-max-days",
        type=int,
        default=MAX_IGNORE_DAYS,
        help=f"the longest an ignore or acceptance may last, in days (default and at most {MAX_IGNORE_DAYS})",
    )
    parser.add_argument(
        "--settings-table",
        help="catalog.schema.table of the monitoring settings the app reads and changes (created on the first change)",
    )
    _lakebase_options(parser)
    parser.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port to bind (default {DEFAULT_PORT})")
    parser.add_argument(
        "--on-behalf-of", action="store_true", help="run as a Databricks App: authorize as the calling user"
    )
    parser.add_argument(
        "--allow-host", action="append", default=[], help="with --on-behalf-of: a Host the proxy sends (repeatable)"
    )
    parser.add_argument("--author", help="local run: the author every write is signed with (never read from a request)")
    parser.add_argument(
        "--role-group",
        action="append",
        default=[],
        metavar="ROLE=GROUP[,GROUP]",
        help="with --on-behalf-of: map a workspace group to viewer, operator or approver (repeatable)",
    )
    parser.set_defaults(handler=_serve)


def _lakebase_options(parser: argparse.ArgumentParser) -> None:
    """Add the options of the Lakebase read accelerator."""
    group = parser.add_argument_group("Lakebase read accelerator (needs --serving and the postgres extra)")
    group.add_argument("--lakebase-instance", help="a Lakebase Provisioned database instance: read the synced tables")
    group.add_argument(
        "--lakebase-endpoint", help="a Lakebase Autoscaling endpoint (projects/<p>/branches/<b>/endpoints/<e>)"
    )
    group.add_argument("--lakebase-host", help="Postgres host (default: PGHOST)")
    group.add_argument("--lakebase-port", help="Postgres port (default: PGPORT, else 5432)")
    group.add_argument("--lakebase-database", help="Postgres database (default: PGDATABASE)")
    group.add_argument("--lakebase-schema", help="Postgres schema of the synced tables (default: the scope's schema)")
    group.add_argument(
        "--lakebase-sync",
        action="append",
        default=[],
        metavar="CATALOG.SCHEMA.TABLE",
        help="a synced table whose snapshot sync starts after each write (repeatable)",
    )
