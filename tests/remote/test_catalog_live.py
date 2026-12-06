"""Catalog live detail on the selected workspace: one throwaway partitioned table in the test-owned schema."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.catalogdocs.live import read_detail, read_details
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext


def test_detail_reads_size_files_and_partitions_from_metadata(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str
) -> None:
    spark = remote_clients.spark()
    name = f"{remote_context.catalog}.{test_schema}.catalog_detail"
    spark.sql(f"CREATE TABLE {quote(name)} (id BIGINT, day STRING) USING DELTA PARTITIONED BY (day)")
    try:
        spark.sql(f"INSERT INTO {quote(name)} VALUES (1, 'a'), (2, 'b')")  # noqa: S608 - quoted test-owned name
        detail = read_detail(spark, name)
        assert detail is not None
        assert detail.partition_columns == ("day",)
        assert detail.num_files >= 2  # one file per written partition at least
        assert detail.size_bytes > 0
        missing = f"{remote_context.catalog}.{test_schema}.catalog_missing"
        assert read_details(spark, [name, missing]) == {name: detail}
    finally:
        spark.sql(f"DROP TABLE IF EXISTS {quote(name)}")
