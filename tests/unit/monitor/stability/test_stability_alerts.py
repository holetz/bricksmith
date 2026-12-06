"""The stability SQL alerts as native bundle resources, rendered offline."""

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.monitor.stability.bundle import ALERT_CONDITIONS, load_alert_resources, stability_alerts

pytest.importorskip("databricks.bundles")

SCOPE = {"dataset_catalog": "lake", "dataset_schema": "quality", "warehouse_id": "wh-1"}


def _alerts(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 - native resources
    arguments: dict[str, Any] = {**SCOPE, "destinations": ["dest-a"], **overrides}
    return stability_alerts(**arguments).alerts


def _dict(alert: Any) -> dict[str, Any]:  # noqa: ANN401 - a native resource
    return alert.as_dict()


def test_the_default_is_one_critical_alert_over_the_open_alerts_view() -> None:
    alerts = _alerts()
    assert list(alerts) == ["stability_critical"]
    alert = alerts["stability_critical"]
    assert alert.query_text == (
        "SELECT count(*) AS critical FROM `lake`.`quality`.`stability_open_alerts` "
        "WHERE effective_state = 'open' AND severity = 'critical'"
    )
    assert alert.warehouse_id == "wh-1"
    assert alert.display_name == "Data stability: critical open alerts"
    evaluation = _dict(alert)["evaluation"]
    assert evaluation["source"] == {"name": "critical"}
    assert evaluation["comparison_operator"] == "GREATER_THAN"
    assert evaluation["threshold"] == {"value": {"double_value": 0.0}}
    assert evaluation["empty_result_state"] == "OK"
    assert _dict(alert)["schedule"] == {"quartz_cron_schedule": "0 0 7 * * ?", "timezone_id": "UTC"}


def test_every_condition_renders_one_alert_over_its_view_with_the_prefix() -> None:
    alerts = _alerts(conditions=list(ALERT_CONDITIONS), prefix="st_", key_prefix="q_")
    assert list(alerts) == [f"q_{c}" for c in ALERT_CONDITIONS]
    for condition, (view, where, _) in ALERT_CONDITIONS.items():
        query = alerts[f"q_{condition}"].query_text
        assert f"AS {condition} FROM `lake`.`quality`.`st_{view}`" in query
        assert query.endswith(where)
    assert "status = 'red'" in alerts["q_red"].query_text
    assert "last_run_status = 'failed'" in alerts["q_failed"].query_text


def test_destinations_and_users_become_sorted_unique_subscriptions() -> None:
    alerts = _alerts(destinations=["dest-b", "dest-a", "dest-b"], users=["oncall@example.com"], notify_on_ok=True)
    notification = _dict(alerts["stability_critical"])["evaluation"]["notification"]
    assert notification["subscriptions"] == [
        {"destination_id": "dest-a"}, {"destination_id": "dest-b"}, {"user_email": "oncall@example.com"},
    ]  # fmt: skip
    assert notification["notify_on_ok"] is True


def test_rendering_does_not_depend_on_the_order_of_the_inputs() -> None:
    one = _alerts(conditions=["red", "critical"], destinations=["d2", "d1"], users=["b@example.com", "a@example.com"])
    two = _alerts(conditions=["critical", "red"], destinations=["d1", "d2"], users=["a@example.com", "b@example.com"])
    assert list(one) == list(two) == ["stability_critical", "stability_red"]
    assert [_dict(a) for a in one.values()] == [_dict(a) for a in two.values()]


def test_schedule_location_and_permissions_pass_through() -> None:
    alert = _alerts(
        schedule="0 30 6 * * ?", timezone="Europe/Lisbon", parent_path="/Shared/stability",
        permissions=[{"level": "CAN_MANAGE", "group_name": "data-quality"}],
    )["stability_critical"]  # fmt: skip
    assert _dict(alert)["schedule"] == {"quartz_cron_schedule": "0 30 6 * * ?", "timezone_id": "Europe/Lisbon"}
    assert alert.parent_path == "/Shared/stability"
    assert alert.permissions[0].group_name == "data-quality"


@pytest.mark.parametrize(
    "overrides",
    [
        {"destinations": [], "users": []},
        {"conditions": ["sometimes"]},
        {"conditions": []},
        {"dataset_catalog": ""},
        {"dataset_schema": "bad`schema"},
        {"warehouse_id": ""},
        {"prefix": "st-"},
        {"destinations": ["https://hooks.example.com/token"]},
        {"users": [""]},
    ],
)
def test_invalid_declarations_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _alerts(**overrides)


def test_load_alert_resources_defers_every_target_to_bundle_variables() -> None:
    from databricks.bundles.core import Bundle  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    for target in ("dev", "prod"):
        alert = load_alert_resources(Bundle(target=target)).alerts["stability_critical"]
        assert "`${var.dataset_catalog}`.`${var.dataset_schema}`.`stability_open_alerts`" in str(alert.query_text)
        assert str(alert.warehouse_id) == "${var.warehouse_id}"
        notification = _dict(alert)["evaluation"]["notification"]
        assert notification["subscriptions"] == [{"destination_id": "${var.alert_destination_id}"}]
