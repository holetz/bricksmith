"""Versioned documents traceable to code: front matter, citations ``path@sha:lines`` and immutable publishing.

The model is stdlib only; checking citations runs the ``git`` executable and publishing writes through a volume
``ArtifactStore``, each imported from its own submodule (``citations``, ``affected``, ``publish``).
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.documents.model import STATUSES, Citation, Document, Finding, discover, parse_document

__all__ = ["STATUSES", "Citation", "Document", "Finding", "discover", "parse_document"]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Citation": ".model",
        "Document": ".model",
        "Finding": ".model",
        "STATUSES": ".model",
        "discover": ".model",
        "parse_document": ".model",
    },
)
