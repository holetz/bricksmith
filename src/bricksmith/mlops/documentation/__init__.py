"""Technical model documentation, rendered deterministically from the artifacts a run persisted.

The run carries the development declaration and its exclusion composition, the selection ledger and WoE tables,
the evaluation tables, the model specification and a declared narrative (text without numbers). The document is
rendered from those alone, so regenerating from the same run yields the same bytes except the explicit
``generated_at``. Importing this package loads only the standard library; MLflow loads where it is used.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.mlops.documentation.artifacts import (
        DOCUMENT_HTML,
        DOCUMENT_MARKDOWN,
        NARRATIVE_FIELDS,
        PATHS,
        DocumentationError,
        DocumentInputs,
        check_narrative,
        development_files,
        log_development,
        log_narrative,
        log_specification,
        read_directory,
        write_directory,
    )
    from bricksmith.mlops.documentation.publish import TAG_DOCUMENTATION, Publication, collect_run, publish_document
    from bricksmith.mlops.documentation.render import Document, render_document
    from bricksmith.mlops.documentation.specification import Scaling, model_specification

__all__ = [
    "DOCUMENT_HTML",
    "DOCUMENT_MARKDOWN",
    "NARRATIVE_FIELDS",
    "PATHS",
    "TAG_DOCUMENTATION",
    "Document",
    "DocumentInputs",
    "DocumentationError",
    "Publication",
    "Scaling",
    "check_narrative",
    "collect_run",
    "development_files",
    "log_development",
    "log_narrative",
    "log_specification",
    "model_specification",
    "publish_document",
    "read_directory",
    "render_document",
    "write_directory",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "DOCUMENT_HTML": ".artifacts",
        "DOCUMENT_MARKDOWN": ".artifacts",
        "Document": ".render",
        "DocumentInputs": ".artifacts",
        "DocumentationError": ".artifacts",
        "NARRATIVE_FIELDS": ".artifacts",
        "PATHS": ".artifacts",
        "Publication": ".publish",
        "Scaling": ".specification",
        "TAG_DOCUMENTATION": ".publish",
        "check_narrative": ".artifacts",
        "collect_run": ".publish",
        "development_files": ".artifacts",
        "log_development": ".artifacts",
        "log_narrative": ".artifacts",
        "log_specification": ".artifacts",
        "model_specification": ".specification",
        "publish_document": ".publish",
        "read_directory": ".artifacts",
        "render_document": ".render",
        "write_directory": ".artifacts",
    },
)
