"""The names of the Databricks system tables the cost code reads: the only place they are spelled.

Every name is a full three-part name. :data:`STAGE` lists the tables the platform ships in Beta, which the platform
surface inventory reads; a table absent from it is generally available.
"""

from __future__ import annotations

USAGE = "system.billing.usage"
LIST_PRICES = "system.billing.list_prices"
ATTRIBUTED_COST = "system.billing.attributed_cost"
COST = "system.billing.cost"
JOBS = "system.lakeflow.jobs"
JOB_RUN_TIMELINE = "system.lakeflow.job_run_timeline"
QUERY_HISTORY = "system.query.history"

#: The release stage of each table that is not generally available.
STAGE: dict[str, str] = {ATTRIBUTED_COST: "beta", COST: "beta"}

__all__ = [
    "ATTRIBUTED_COST",
    "COST",
    "JOBS",
    "JOB_RUN_TIMELINE",
    "LIST_PRICES",
    "QUERY_HISTORY",
    "STAGE",
    "USAGE",
]
