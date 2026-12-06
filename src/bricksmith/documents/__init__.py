"""Versioned documents traceable to code: front matter, citations ``path@sha:lines`` and immutable publishing.

The model is stdlib only; checking citations runs the ``git`` executable and publishing writes through a volume
``ArtifactStore``, each imported from its own submodule (``citations``, ``affected``, ``publish``).
"""

from bricksmith.documents.model import STATUSES, Citation, Document, Finding, discover, parse_document

__all__ = ["STATUSES", "Citation", "Document", "Finding", "discover", "parse_document"]
