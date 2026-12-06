"""The ``documents`` command group: ``check``, ``affected``, ``render`` and ``publish`` (preview unless ``--apply``)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError

if TYPE_CHECKING:
    import argparse

    from bricksmith.documents.model import Document, Finding
    from bricksmith.io.volumes import ArtifactStore


def _load(paths: list[str]) -> tuple[list[Document], list[Finding]]:
    from bricksmith.documents.model import discover, parse_document  # noqa: PLC0415

    found, findings = discover(list(paths))
    documents: list[Document] = []
    for path in found:
        try:
            documents.append(parse_document(path))
        except OSError as error:
            msg = f"cannot read {path}: {error}"
            raise UsageError(msg) from None
    return documents, findings


def _finding_dict(finding: Finding) -> dict[str, str]:
    return {"document": finding.document, "code": finding.code, "subject": finding.subject, "message": finding.message}


def _check(args: argparse.Namespace) -> int:
    from bricksmith.documents.citations import Git, check_documents  # noqa: PLC0415

    documents, findings = _load(args.paths)
    findings += check_documents(Git(args.repo), documents, revision=args.revision)
    lines = [f"{f.document}: {f.code} {f.subject}: {f.message}" for f in findings]
    lines.append(f"{len(documents)} document(s) checked, {len(findings)} finding(s)")
    payload: dict[str, object] = {"documents": len(documents), "findings": [_finding_dict(f) for f in findings]}
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if findings else EXIT_OK


def _affected(args: argparse.Namespace) -> int:
    from bricksmith.documents.affected import affected  # noqa: PLC0415
    from bricksmith.documents.citations import Git  # noqa: PLC0415

    documents, findings = _load(args.paths)
    if findings:
        raise UsageError("; ".join(f"{f.document}: {f.message}" for f in findings))
    found = affected(Git(args.repo), documents, args.base, args.head)
    lines = [f"{a.document}: {', '.join(map(str, a.citations))}" for a in found]
    lines.append(f"{len(found)} of {len(documents)} document(s) cite files changed in {args.base}...{args.head}")
    payload: dict[str, object] = {
        "base": args.base,
        "head": args.head,
        "affected": [{"document": a.document, "citations": [str(c) for c in a.citations]} for a in found],
    }
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if found and args.fail else EXIT_OK


def _render(args: argparse.Namespace) -> int:
    from bricksmith.documents.analysis import render  # noqa: PLC0415
    from bricksmith.documents.model import parse_document  # noqa: PLC0415

    path = Path(args.document)
    if not path.is_file():
        msg = f"{args.document} is not a file"
        raise UsageError(msg)
    text = render(parse_document(path))
    emit(args, {"document": path.as_posix(), "text": text}, text)
    return EXIT_OK


def _store(args: argparse.Namespace) -> ArtifactStore:
    from bricksmith.io.volumes import ArtifactStore, FilesystemVolumeClient, files_api_client  # noqa: PLC0415

    if args.volumes_root:
        return ArtifactStore(args.volume, FilesystemVolumeClient(args.volumes_root))
    from bricksmith.cli.common import context_from_args  # noqa: PLC0415
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used

    return ArtifactStore(args.volume, files_api_client(Clients(context_from_args(args))))


def _publish(args: argparse.Namespace) -> int:
    from bricksmith.documents.citations import Git, check_documents  # noqa: PLC0415
    from bricksmith.documents.model import parse_document  # noqa: PLC0415
    from bricksmith.documents.publish import plan_publish, publish  # noqa: PLC0415

    path = Path(args.document)
    if not path.is_file():
        msg = f"{args.document} is not a file"
        raise UsageError(msg)
    document = parse_document(path)
    git = Git(args.repo)
    findings = check_documents(git, [document], revision=args.revision)
    revision = git.commit(args.revision) or args.revision
    store = _store(args)
    plan = plan_publish(document, store, revision=revision, findings=findings, prefix=args.prefix)
    if args.apply:
        plan = publish(plan, document, store)
    verb = {"write": "published" if args.apply else "would publish", "unchanged": "unchanged", "refused": "refused"}
    text = f"{verb[plan.action]}: {plan.document} {plan.version} -> {plan.file}"
    if plan.reason:
        text += f"\n  {plan.reason}"
    if plan.action == "write" and not args.apply:
        text += "\n  preview only; rerun with --apply to write"
    emit(args, {**plan.as_dict(), "applied": bool(args.apply and plan.action == "write")}, text)
    return EXIT_VALIDATION if plan.action == "refused" else EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``documents check``, ``documents affected`` and ``documents publish``."""
    group = subparsers.add_parser("documents", help="versioned documents traceable to code", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    repo_help = "a directory inside the git repository the citations refer to (default: .)"

    check = commands.add_parser(
        "check", help="validate front matter and citations path@sha:lines", parents=[global_parent()]
    )
    check.add_argument("paths", nargs="+", help="document files, or directories scanned for *.md with +++ front matter")
    check.add_argument("--repo", default=".", help=repo_help)
    check.add_argument("--revision", default="HEAD", help="revision a cited file must still match (default: HEAD)")
    check.set_defaults(handler=_check)

    changed = commands.add_parser(
        "affected", help="list documents citing files changed in a diff", parents=[global_parent()]
    )
    changed.add_argument("paths", nargs="+", help="document files or directories")
    changed.add_argument("--base", required=True, help="base revision; the diff is base...head (from their merge base)")
    changed.add_argument("--head", default="HEAD", help="head revision (default: HEAD)")
    changed.add_argument("--repo", default=".", help=repo_help)
    changed.add_argument("--fail", action="store_true", help="exit 4 when any document is affected")
    changed.set_defaults(handler=_affected)

    show = commands.add_parser(
        "render", help="print a document with its analysis record and validation level", parents=[global_parent()]
    )
    show.add_argument("document", help="the document file")
    show.set_defaults(handler=_render)

    release = commands.add_parser(
        "publish", help="store an issued version in a volume, never overwriting", parents=[global_parent()]
    )
    release.add_argument("document", help="the document file")
    release.add_argument("--volume", required=True, help="target volume catalog.schema.volume")
    release.add_argument("--prefix", default="documents", help="folder inside the volume (default: documents)")
    release.add_argument("--repo", default=".", help=repo_help)
    release.add_argument("--revision", default="HEAD", help="revision recorded in the manifest (default: HEAD)")
    release.add_argument(
        "--volumes-root",
        help="use the /Volumes filesystem mounted at this path instead of the Files API (on compute: /Volumes)",
    )
    release.add_argument("--apply", action="store_true", help="write the version (default: preview)")
    release.set_defaults(handler=_publish)
