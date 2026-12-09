"""Native Databricks bundle integration: a Spark-free resource model and a thin ``databricks-bundles`` adapter.

Nothing is generated to YAML. A project's ``databricks.yml`` references ``bricksmith.dab:load_resources``
under ``python: resources:``; the offline entry points are :func:`build_resources` and the
``bricksmith bundle`` command group.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.dab.adapter import job_dict, load_resources, to_resources
    from bricksmith.dab.build import Assembly, assemble, build_resources
    from bricksmith.dab.jobs import task_key
    from bricksmith.dab.model import (
        CatalogResource,
        ClusterResource,
        Dependency,
        Environment,
        GenieSpaceResource,
        JobResource,
        JobTask,
        Notifications,
        ResourceSet,
        RunIdentity,
        Schedule,
        SchemaResource,
        TableTrigger,
        VolumeResource,
    )
    from bricksmith.dab.spec import BundleSettings, ClusterSpec, JobSpec, ScopeOptions, VolumeSpec, load_settings

__all__ = [
    "Assembly",
    "BundleSettings",
    "CatalogResource",
    "ClusterResource",
    "ClusterSpec",
    "Dependency",
    "Environment",
    "GenieSpaceResource",
    "JobResource",
    "JobSpec",
    "JobTask",
    "Notifications",
    "ResourceSet",
    "RunIdentity",
    "Schedule",
    "SchemaResource",
    "ScopeOptions",
    "TableTrigger",
    "VolumeResource",
    "VolumeSpec",
    "assemble",
    "build_resources",
    "job_dict",
    "load_resources",
    "load_settings",
    "task_key",
    "to_resources",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Assembly": ".build",
        "BundleSettings": ".spec",
        "CatalogResource": ".model",
        "ClusterResource": ".model",
        "ClusterSpec": ".spec",
        "Dependency": ".model",
        "Environment": ".model",
        "GenieSpaceResource": ".model",
        "JobResource": ".model",
        "JobSpec": ".spec",
        "JobTask": ".model",
        "Notifications": ".model",
        "ResourceSet": ".model",
        "RunIdentity": ".model",
        "Schedule": ".model",
        "SchemaResource": ".model",
        "ScopeOptions": ".spec",
        "TableTrigger": ".model",
        "VolumeResource": ".model",
        "VolumeSpec": ".spec",
        "assemble": ".build",
        "build_resources": ".build",
        "job_dict": ".adapter",
        "load_resources": ".adapter",
        "load_settings": ".spec",
        "task_key": ".jobs",
        "to_resources": ".adapter",
    },
)
