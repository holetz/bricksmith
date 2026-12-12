"""A versioned platform knowledge store: Databricks release feeds normalized into records the project keeps."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.platformkb.config import PlatformConfig, Source, load_config
    from bricksmith.platformkb.model import Record

__all__ = ["PlatformConfig", "Record", "Source", "load_config"]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "PlatformConfig": ".config",
        "Record": ".model",
        "Source": ".config",
        "load_config": ".config",
    },
)
