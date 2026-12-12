"""Publish an issued document version to a volume, once: an existing version is never overwritten.

The version lands under ``<prefix>/<id>/<version>/`` as the document file plus ``manifest.json`` (id, version,
status, owner, sources, sha256, revision). Planning reads the volume and never writes; only ``publish`` writes,
and only when the plan says ``write``. Identical bytes for an existing version are ``unchanged``; other bytes are
``refused``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.documents.model import Document, Finding
    from bricksmith.io.volumes import ArtifactStore

DEFAULT_PREFIX = "documents"
MANIFEST = "manifest.json"
Action = Literal["write", "unchanged", "refused"]


@dataclass(frozen=True)
class PublishPlan:
    """What publishing one document would do: the target paths, the action and, when refused, why."""

    document: str
    id: str
    version: str
    sha256: str
    file: str
    manifest_file: str
    action: Action
    reason: str = ""
    manifest: dict[str, object] = field(default_factory=dict[str, object])
    write_file: bool = False

    def as_dict(self) -> dict[str, object]:
        """Return the plan as JSON-ready data."""
        return {
            "document": self.document,
            "id": self.id,
            "version": self.version,
            "sha256": self.sha256,
            "file": self.file,
            "manifest_file": self.manifest_file,
            "action": self.action,
            "reason": self.reason,
        }


def _refusal(document: Document, findings: Iterable[Finding]) -> str:
    given = list(findings)
    problems = [f"{f.code} {f.subject}" for f in [*given, *(f for f in document.findings if f not in given)]]
    if problems:
        return "the document has findings: " + "; ".join(problems)
    if document.status != "issued":
        return f"only an issued document is published (status is {document.status or 'missing'})"
    return ""


def plan_publish(
    document: Document,
    store: ArtifactStore,
    *,
    revision: str,
    findings: Iterable[Finding] = (),
    prefix: str = DEFAULT_PREFIX,
) -> PublishPlan:
    """Return the plan for ``document``; ``findings`` are its check findings (any one refuses it, as do its own)."""
    digest = hashlib.sha256(document.raw).hexdigest()
    folder = f"{prefix.strip('/')}/{document.id}/{document.version}"
    relative_file, relative_manifest = f"{folder}/{document.path.name}", f"{folder}/{MANIFEST}"
    manifest: dict[str, object] = {
        "id": document.id,
        "version": document.version,
        "status": document.status,
        "owner": document.owner,
        "sources": list(document.sources),
        "file": document.path.name,
        "sha256": digest,
        "revision": revision,
    }
    reason = _refusal(document, findings)
    # A refused document may lack a valid version or id: its paths are shown, never validated or used.
    located = (lambda relative: f"{store.volume.root}/{relative}") if reason else store.path
    plan = PublishPlan(
        document=document.path.as_posix(),
        id=document.id,
        version=document.version,
        sha256=digest,
        file=located(relative_file),
        manifest_file=located(relative_manifest),
        action="refused" if reason else "write",
        reason=reason,
        manifest=manifest,
        write_file=not reason,
    )
    if reason:
        return plan
    if not store.exists(relative_file):
        if store.exists(relative_manifest):
            reason = f"version {document.version} of {document.id} is already published as a different file"
            return replace(plan, action="refused", reason=reason, write_file=False)
        return plan
    if hashlib.sha256(store.read(relative_file)).hexdigest() != digest:
        reason = f"version {document.version} of {document.id} is already published with different content"
        return replace(plan, action="refused", reason=reason, write_file=False)
    if store.exists(relative_manifest):
        return replace(plan, action="unchanged", reason="this version is already published", write_file=False)
    return replace(plan, write_file=False)


def publish(plan: PublishPlan, document: Document, store: ArtifactStore) -> PublishPlan:
    """Carry out a ``write`` plan (document first, then the manifest), never overwriting; other plans are returned."""
    if plan.action != "write":
        return plan
    root = f"{store.volume.root}/"
    if plan.write_file:
        store.write(plan.file.removeprefix(root), document.raw, overwrite=False)
    text = json.dumps(plan.manifest, sort_keys=True, indent=2) + "\n"
    store.write(plan.manifest_file.removeprefix(root), text, overwrite=False)
    return plan
