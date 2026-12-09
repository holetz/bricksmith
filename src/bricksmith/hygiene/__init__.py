"""Repository hygiene checks over the files a project's git index tracks; stdlib only."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.hygiene.checks import (
        DEFAULT_MAX_FILE_BYTES,
        Finding,
        HygieneConfig,
        HygieneReport,
        check_repository,
        load_config,
        parse_config,
    )

__all__ = [
    "DEFAULT_MAX_FILE_BYTES",
    "Finding",
    "HygieneConfig",
    "HygieneReport",
    "check_repository",
    "load_config",
    "parse_config",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "DEFAULT_MAX_FILE_BYTES": ".checks",
        "Finding": ".checks",
        "HygieneConfig": ".checks",
        "HygieneReport": ".checks",
        "check_repository": ".checks",
        "load_config": ".checks",
        "parse_config": ".checks",
    },
)
