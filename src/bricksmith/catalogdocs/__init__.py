"""Deterministic offline catalog of tables, models and lineage; stdlib plus graph and registry only."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.catalogdocs.model import CatalogReport, ExternalRead, SourceDoc, TableDetail, build_catalog
    from bricksmith.catalogdocs.pages import to_pages, write_pages
    from bricksmith.catalogdocs.render import to_dict, to_json, to_markdown

__all__ = [
    "CatalogReport",
    "ExternalRead",
    "SourceDoc",
    "TableDetail",
    "build_catalog",
    "to_dict",
    "to_json",
    "to_markdown",
    "to_pages",
    "write_pages",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "CatalogReport": ".model",
        "ExternalRead": ".model",
        "SourceDoc": ".model",
        "TableDetail": ".model",
        "build_catalog": ".model",
        "to_dict": ".render",
        "to_json": ".render",
        "to_markdown": ".render",
        "to_pages": ".pages",
        "write_pages": ".pages",
    },
)
