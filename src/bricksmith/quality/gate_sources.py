"""Sources of the publication gate: staged data and the stability light, over Spark or a stability store."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bricksmith.monitor.stability.tables import RESULTS
from bricksmith.quality.publication_gate import Light, light_from_rows

if TYPE_CHECKING:
    from bricksmith.monitor.stability.engine import Store


class StabilityStoreLights:
    """Read a dataset's stability light from the ``results`` rows of any stability :class:`Store`."""

    def __init__(self, store: Store) -> None:
        """Keep the store the stability results are read from."""
        self.store = store

    def light(self, dataset: str) -> Light:
        """Return the light of ``dataset``'s latest judged period."""
        return light_from_rows(self.store.rows(RESULTS, dataset))


class SparkResultsStore:
    """A stability :class:`Store` over one Spark ``results`` table (the other kinds are not read)."""

    def __init__(self, spark: Any, results_table: str) -> None:  # noqa: ANN401 - Spark session
        """Wrap ``spark`` and the fully qualified results table."""
        self.spark = spark
        self.results_table = results_table

    def rows(self, kind: str, dataset: str, **_filters: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - Store filters
        """Return the ``results`` rows of ``dataset``; only the results kind is stored here."""
        if kind != RESULTS:
            return []
        from pyspark.sql import functions as F  # noqa: PLC0415, N812 - Spark only when a table is read

        frame = self.spark.table(self.results_table).where(F.col("dataset") == dataset)
        return [row.asDict() for row in frame.select("period", "status", "mark").collect()]


class SparkGateSource:
    """Read staged tables through a Spark session; a missing table answers ``None``, never an error."""

    def __init__(self, spark: Any, lights: StabilityStoreLights | None = None) -> None:  # noqa: ANN401 - Spark session
        """Wrap ``spark``; ``lights`` reads the stability light (absent: the light is not verified)."""
        self.spark = spark
        self.lights = lights

    def data(self, table: str) -> Any:  # noqa: ANN401 - a Spark DataFrame
        """Return the staged table as a DataFrame, or ``None`` when it does not exist."""
        if not self.spark.catalog.tableExists(table):
            return None
        return self.spark.table(table)

    def light(self, dataset: str) -> Light:
        """Return the stability light, or an unread light when no stability store was given."""
        if self.lights is None:
            return Light(None, reason="no stability store configured")
        return self.lights.light(dataset)
