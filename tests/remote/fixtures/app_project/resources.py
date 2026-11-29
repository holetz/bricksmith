"""Python-defined bundle resources of the proof: the stability dashboard and the monitoring app."""

from databricks.bundles.core import Bundle, Resources

from bricksmith.app.bundle import monitoring_app
from bricksmith.monitor.stability.bundle import stability_dashboard


def load_resources(bundle: Bundle) -> Resources:  # noqa: ARG001 - signature fixed by databricks-bundles
    """Return the dashboard and the app bound to the warehouse and to the bundle's stability job."""
    resources = Resources()
    resources.add_resources(
        stability_dashboard(
            dataset_catalog="${var.catalog}", dataset_schema="${var.schema}", warehouse_id="${var.warehouse_id}"
        )
    )
    resources.add_resources(
        monitoring_app(
            warehouse_id="${var.warehouse_id}",
            scope="${var.catalog}.${var.schema}",
            # The proxy forwards Host as localhost:<DATABRICKS_APP_PORT> (8000); the public host is the browser Origin.
            allow_hosts=("localhost:8000", "${var.app_allow_host}"),
            name="${var.app_name}",
            source_code_path="./app",
            job_key="stability_run",
            monitors=("stability",),
        )
    )
    return resources
