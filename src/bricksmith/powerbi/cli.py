"""The ``powerbi`` command group: ``powerbi publish``, a dry run unless ``--apply`` is given.

Without ``--apply`` the verb reads the report file (and the artifact root) and prints what it would do; no secret is
read and no request is sent. With ``--apply`` it reads the service principal's secret from ``--secret-env``, stores
the file as an artifact version when ``--artifacts`` is given, uploads it and waits for the import.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, BricksmithError, ConfigError

if TYPE_CHECKING:
    import argparse

    from bricksmith.portal.bi.powerbi import PowerBI

DEFAULT_SECRET_ENV = "POWERBI_CLIENT_SECRET"  # noqa: S105 - the variable's name, not a secret
#: The client's ``CONFLICT_MODES``, repeated so the parser does not import the HTTP client at start-up.
CONFLICTS = ("CreateOrOverwrite", "Overwrite", "Abort")


class PublishFailedError(BricksmithError):
    """The upload was refused, or the import failed or timed out."""

    code = "publish_failed"
    exit_code = EXIT_RUN_FAILED


def _client(args: argparse.Namespace) -> PowerBI:
    from bricksmith.portal.bi import powerbi  # noqa: PLC0415 - loaded where used

    variable = args.secret_env

    def secret() -> str:
        value = os.environ.get(variable, "")
        if not value:
            msg = f"the environment variable {variable} is not set; it holds the service principal's secret"
            raise ConfigError(msg)
        return value

    secret()  # fail before an artifact is stored or a request is sent
    return powerbi.PowerBI(
        workspace_id=args.workspace_id,
        model_ids=[],
        tenant_id=args.tenant_id,
        client_id=args.client_id,
        secret=secret,
        http=powerbi.urllib_http,  # read at call time, so a test can replace the transport
    )


def _publish(args: argparse.Namespace) -> int:
    from bricksmith.portal.bi.semantic import SemanticError  # noqa: PLC0415
    from bricksmith.powerbi.publish import plan_publish, publish  # noqa: PLC0415

    plan = plan_publish(
        args.workspace_id,
        args.name,
        args.file,
        conflict=args.conflict,
        artifact_root=args.artifacts,
        artifact_name=args.artifact_name,
    )
    if not args.apply:
        reused = " (unchanged, reused)" if plan.artifact_reused else ""
        artifact = (
            f"artifact {plan.artifact_name} v{plan.artifact_version}{reused}"
            if plan.artifact_root
            else "no artifact stored (pass --artifacts DIR)"
        )
        text = (
            f"dry run: would upload {plan.file} ({plan.size} bytes, sha256 {plan.sha256}) as {plan.name!r}\n"
            f"  workspace {plan.workspace_id}, conflict {plan.conflict}, {artifact}\n"
            "  pass --apply to publish"
        )
        emit(args, {"applied": False, "plan": plan.payload()}, text)
        return EXIT_OK
    client = _client(args)
    try:
        result = publish(client, plan, timeout_seconds=args.timeout)
    except SemanticError as error:
        raise PublishFailedError(str(error)) from None
    stored = f", artifact {result.artifact.name} v{result.artifact.version}" if result.artifact else ""
    text = (
        f"published {plan.name!r}: import {result.import_id} {result.state}; "
        f"reports {', '.join(result.reports) or '-'}, datasets {', '.join(result.datasets) or '-'}{stored}"
    )
    emit(args, {"applied": True, **result.payload()}, text)
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``powerbi publish``."""
    group = subparsers.add_parser("powerbi", help="publish Power BI report files", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    publish = commands.add_parser(
        "publish", help="upload a report file with a service principal (default: dry run)", parents=[global_parent()]
    )
    publish.add_argument("file", help="the report file to upload (.pbix)")
    publish.add_argument("--workspace-id", required=True, help="the Power BI workspace (group) id")
    publish.add_argument("--name", required=True, help="the report's display name in the workspace")
    publish.add_argument("--tenant-id", required=True, help="the service principal's tenant id")
    publish.add_argument("--client-id", required=True, help="the service principal's client id")
    publish.add_argument(
        "--secret-env",
        default=DEFAULT_SECRET_ENV,
        help=f"environment variable holding the service principal's secret (default: {DEFAULT_SECRET_ENV})",
    )
    publish.add_argument(
        "--conflict",
        choices=CONFLICTS,
        default="CreateOrOverwrite",
        help="what to do when a report of that name exists (default: CreateOrOverwrite)",
    )
    publish.add_argument("--artifacts", help="store the file as a new artifact version under this directory")
    publish.add_argument("--artifact-name", help="the artifact's name under --artifacts (default: the file's stem)")
    publish.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for the import (default: 600)")
    publish.add_argument("--apply", action="store_true", help="publish (default: print the dry run only)")
    publish.set_defaults(handler=_publish)
