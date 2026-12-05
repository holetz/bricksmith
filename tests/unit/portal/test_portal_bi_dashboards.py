"""The declared Lakeview dashboards with owner and source-table freshness, over a fake workspace client."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from bricksmith.portal.bi.dashboards import catalog, owner_of, source_tables

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def ms(hours_ago: float) -> int:
    return int((NOW - timedelta(hours=hours_ago)).timestamp() * 1000)


def serialized(*queries: str) -> str:
    return json.dumps(
        {"datasets": [{"name": f"d{i}", "queryLines": q.splitlines(keepends=True)} for i, q in enumerate(queries)]}
    )


class Fake:
    def __init__(self) -> None:
        self.dashboards = {
            "d1": SimpleNamespace(
                dashboard_id="d1",
                display_name="Sales",
                update_time="2026-12-04T10:00:00Z",
                lifecycle_state=SimpleNamespace(value="ACTIVE"),
                path="/Shared/Sales.lvdash.json",
                serialized_dashboard=serialized(
                    "-- from main.skip.commented\n"
                    "WITH x AS (SELECT * FROM main.sales.orders o JOIN `main`.`sales`.`items` i ON 1=1)\n"
                    "SELECT * FROM x",
                    "SELECT * FROM view_in_schema",
                ),
            ),
            "d2": SimpleNamespace(
                dashboard_id="d2",
                display_name="Other",
                update_time="",
                lifecycle_state="ACTIVE",
                path="",
                serialized_dashboard="not json",
            ),
        }
        self.updated = {"main.sales.orders": ms(2), "main.sales.items": ms(50)}
        self.lakeview = SimpleNamespace(list=lambda: iter(self.dashboards.values()), get=lambda i: self.dashboards[i])
        self.permissions = SimpleNamespace(get=self._acl)
        self.tables = SimpleNamespace(get=self._table)

    def _acl(self, kind: str, _ident: str) -> Any:  # noqa: ANN401
        assert kind == "dashboards"
        readers = SimpleNamespace(
            user_name="reader@example.com",
            service_principal_name=None,
            group_name=None,
            all_permissions=[SimpleNamespace(permission_level="CAN_READ")],
        )
        owner = SimpleNamespace(
            user_name="owner@example.com",
            service_principal_name=None,
            group_name=None,
            all_permissions=[SimpleNamespace(permission_level=SimpleNamespace(value="IS_OWNER"))],
        )
        return SimpleNamespace(access_control_list=[readers, owner])

    def _table(self, name: str) -> Any:  # noqa: ANN401
        if name not in self.updated:
            raise PermissionError(name)
        return SimpleNamespace(updated_at=self.updated[name])


def test_source_tables_ignore_comments_and_ctes_and_split_unresolved() -> None:
    ok, other = source_tables(Fake().dashboards["d1"].serialized_dashboard)
    assert ok == ["main.sales.orders", "main.sales.items"]
    assert other == ["view_in_schema"]
    assert source_tables("not json") == ([], [])
    assert source_tables(None) == ([], [])


def test_catalog_lists_only_the_declaration_with_owner_and_freshness() -> None:
    found = catalog(Fake(), ["Sales", "Ghost"], stale_hours=24, now=NOW)
    assert [d["id"] for d in found["dashboards"]] == ["d1"]
    row = found["dashboards"][0]
    assert row["owner"] == "owner@example.com"
    assert row["lifecycle"] == "ACTIVE"
    assert {t["name"]: t["state"] for t in row["tables"]} == {"main.sales.orders": "fresh", "main.sales.items": "stale"}
    assert row["tables"][0]["age_hours"] == 2.0
    assert row["unresolved"] == ["view_in_schema"]
    assert row["state"] == "stale"
    assert found["missing"] == ["Ghost"]


def test_declaring_by_id_and_unreadable_tables_are_unknown_never_fresh() -> None:
    client = Fake()
    client.updated.clear()
    row = catalog(client, ["d1"], now=NOW)["dashboards"][0]
    assert {t["state"] for t in row["tables"]} == {"unknown"}
    assert row["tables"][0]["reason"] == "PermissionError"
    assert row["state"] == "unknown"
    assert catalog(client, ["d2"], now=NOW)["dashboards"][0]["state"] == "unknown"


def test_an_unreadable_acl_leaves_the_owner_empty() -> None:
    def boom(*_a: object) -> None:
        raise RuntimeError

    assert owner_of(SimpleNamespace(permissions=SimpleNamespace(get=boom)), "d1") == ""
