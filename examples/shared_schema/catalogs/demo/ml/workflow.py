"""A Databricks workflow task in the same graph: it runs a notebook after ``sales_report`` in a deployed job.

Workflow tasks write nothing and wait for other tasks through ``after``; a local run plans them as skipped.
"""

from bricksmith.tasks import Notebook


class PublishSalesReport(Notebook):
    """Publish the monthly sales report once it is written."""

    path = "notebooks/publish_sales_report.py"
    base_parameters = {"report": "sales_report"}
    after = "sales_report"
