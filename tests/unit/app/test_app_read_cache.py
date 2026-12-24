"""The app's read cache: warm reads, no leakage between identities, exact invalidation, ETag, metrics, the flags."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import argparse
import re
import time
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app import cli
from bricksmith.app.cache import Key, ReadCache
from bricksmith.app.server import create_app
from bricksmith.errors import UsageError
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.ops import Operations

if TYPE_CHECKING:
    from collections.abc import Mapping

HOST = "localhost:8765"
NOW = "2026-02-01T00:00:00+00:00"


class _Warehouse:
    """A seeded warehouse: rows per table and the latest timestamps the probe reads; every statement is recorded."""

    def __init__(self, owner: str = "ana") -> None:
        self.owner, self.calls = owner, []
        self.latest = {"runs": "r1", "actions": "a1", "marks": "m1"}

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        if statement.startswith("INSERT"):
            return []
        if statement.startswith("SELECT (SELECT MAX("):  # the one-statement probe: a scalar subquery per table
            tables = re.findall(r"FROM (\S+)\) AS `(p\d)`", statement)
            return [{a: next(v for k, v in self.latest.items() if f"_{k}" == t[-len(k) - 1 :]) for t, a in tables}]
        if "_datasets" in statement:
            return [{"dataset": "orders", "owner": self.owner}, {"dataset": "items", "owner": self.owner}]
        if "model_monitoring_model_status" in statement:
            return [{"model": "churn", "owner": self.owner}]
        return []

    def selects(self) -> int:
        """The data reads so far (the version probes are not counted)."""
        return sum(1 for s, _ in self.calls if s.startswith("SELECT") and not s.startswith("SELECT (SELECT MAX("))


def _client(**cache: Any) -> tuple[TestClient, dict[str, _Warehouse], list[str | None], ReadCache]:  # noqa: ANN401
    """An on-behalf-of app: each user token reaches that user's own warehouse; the cache runs jobs inline."""
    houses = {"tok-ana": _Warehouse("ana"), "tok-bob": _Warehouse("bob")}
    tokens: list[str | None] = []
    store = ReadCache(spawn=lambda job: job(), **cache)

    def ops_for(token: str | None) -> Mapping[str, Any]:
        tokens.append(token)
        if token == "tok-denied":  # noqa: S105 - a test token
            msg = "PERMISSION_DENIED: user does not have SELECT on table"
            raise MonitorError(msg)
        sql = houses[token or ""]
        return {
            "stability": Operations(sql, "main.mon", now=lambda: NOW),
            "model": ModelOperations(sql, "main.mon", now=lambda: NOW),
        }

    app = create_app(ops_for, allowed_hosts=(HOST,), on_behalf_of=True, clock=lambda: NOW, cache=store)
    return TestClient(app, base_url=f"http://{HOST}"), houses, tokens, store


def _who(name: str) -> dict[str, str]:
    return {"x-forwarded-access-token": f"tok-{name}", "x-forwarded-email": f"{name}@example.com"}


def test_a_warm_read_issues_no_query_and_answers_fast() -> None:
    client, houses, _, _ = _client()
    first = client.get("/api/stability/status", headers=_who("ana"))
    assert first.headers["x-cache"] == "miss" and first.json()["status"][0]["owner"] == "ana"
    queries = len(houses["tok-ana"].calls)
    started = time.perf_counter()
    warm = client.get("/api/stability/status", headers=_who("ana"))
    elapsed = time.perf_counter() - started
    assert warm.headers["x-cache"] == "hit" and warm.json() == first.json()
    assert len(houses["tok-ana"].calls) == queries and elapsed < 0.2


def test_a_warm_read_does_not_build_the_callers_clients_again() -> None:
    client, _, tokens, _ = _client()
    client.get("/api/overview", headers=_who("ana"))
    built = len(tokens)
    client.get("/api/overview", headers=_who("ana"))
    assert len(tokens) == built


def test_two_users_never_see_each_others_cached_rows() -> None:
    client, _, _, _ = _client()
    ana = client.get("/api/stability/status", headers=_who("ana")).json()["status"]
    bob = client.get("/api/stability/status", headers=_who("bob"))
    assert bob.headers["x-cache"] == "miss" and bob.json()["status"][0]["owner"] == "bob"
    assert ana[0]["owner"] == "ana"
    again = client.get("/api/stability/status", headers=_who("ana")).json()["status"]
    assert again[0]["owner"] == "ana"
    overview_a = client.get("/api/overview", headers=_who("ana")).json()["monitors"]
    overview_b = client.get("/api/overview", headers=_who("bob")).json()["monitors"]
    assert overview_a["model"][0]["owner"] == "ana" and overview_b["model"][0]["owner"] == "bob"


def test_a_user_the_grants_refuse_is_refused_on_a_warm_cache() -> None:
    client, _, _, _ = _client()
    assert client.get("/api/stability/status", headers=_who("ana")).status_code == 200
    denied = {"x-forwarded-access-token": "tok-denied", "x-forwarded-email": "eve@example.com"}
    refused = client.get("/api/stability/status", headers=denied)
    assert refused.status_code == 403 and "ana" not in refused.text


def test_without_an_identity_nothing_is_served_from_the_cache() -> None:
    client, _, _, _ = _client()
    client.get("/api/stability/status", headers=_who("ana"))
    assert client.get("/api/stability/status").status_code == 401


def test_a_decision_drops_exactly_the_reads_it_can_change() -> None:
    client, houses, _, store = _client()
    who = _who("ana")
    for path in (
        "/api/stability/alerts?name=orders", "/api/stability/alerts?name=items", "/api/stability/actions?name=orders",
        "/api/stability/status", "/api/stability/series?name=orders", "/api/model/alerts", "/api/overview",
    ):  # fmt: skip
        client.get(path, headers=who)
    held = len(store)
    body = {"name": "orders", "alert_id": "a1", "action": "analysis", "reason": "looking"}
    assert client.post("/api/stability/action", json=body, headers=who).status_code == 200
    dropped = held - len(store)
    assert dropped == 4  # orders' alerts and actions, the status of the monitor, the overview
    selects = houses["tok-ana"].selects()
    assert client.get("/api/stability/alerts?name=items", headers=who).headers["x-cache"] == "hit"
    assert client.get("/api/stability/series?name=orders", headers=who).headers["x-cache"] == "hit"
    assert client.get("/api/model/alerts", headers=who).headers["x-cache"] == "hit"
    assert houses["tok-ana"].selects() == selects  # the survivors cost no data read


def test_a_decision_of_one_user_is_seen_at_once_by_the_other() -> None:
    client, _, _, _ = _client()
    client.get("/api/stability/alerts?name=orders", headers=_who("bob"))
    body = {"name": "orders", "alert_id": "a1", "action": "analysis", "reason": "looking"}
    client.post("/api/stability/action", json=body, headers=_who("ana"))
    assert client.get("/api/stability/alerts?name=orders", headers=_who("bob")).headers["x-cache"] == "miss"


def test_a_mark_drops_the_marks_series_and_status_of_its_entity() -> None:
    client, _, _, store = _client()
    who = _who("ana")
    for path in ("/api/stability/marks?name=orders", "/api/stability/alerts?name=orders", "/api/stability/status"):
        client.get(path, headers=who)
    mark = {"name": "orders", "period": "2025-04", "mark": "excluded", "reason": "migration"}
    assert client.post("/api/stability/mark", json=mark, headers=who).status_code == 200
    assert len(store) == 1  # only the alerts, which a mark does not change until the next run
    assert client.get("/api/stability/marks?name=orders", headers=who).headers["x-cache"] == "miss"


def test_a_new_run_is_seen_through_the_probe_and_the_stale_value_is_refreshed() -> None:
    client, houses, _, _ = _client(probe_seconds=0, stale_seconds=60)
    who = _who("ana")
    assert client.get("/api/stability/status", headers=who).headers["x-cache"] == "miss"
    houses["tok-ana"].owner, houses["tok-ana"].latest["runs"] = "ana-2", "r2"
    stale = client.get("/api/stability/status", headers=who)
    assert stale.headers["x-cache"] == "stale" and stale.json()["status"][0]["owner"] == "ana"
    fresh = client.get("/api/stability/status", headers=who)
    assert fresh.headers["x-cache"] == "hit" and fresh.json()["status"][0]["owner"] == "ana-2"


def test_the_etag_answers_304_to_a_client_that_holds_the_body() -> None:
    client, _, _, _ = _client()
    first = client.get("/api/stability/status", headers=_who("ana"))
    tag = first.headers["etag"]
    same = client.get("/api/stability/status", headers={**_who("ana"), "if-none-match": tag})
    assert same.status_code == 304 and same.headers["etag"] == tag and not same.content
    other = client.get("/api/stability/status", headers={**_who("ana"), "if-none-match": 'W/"nope"'})
    assert other.status_code == 200 and other.headers["etag"] == tag
    assert client.get("/api/stability/status", headers=_who("bob")).headers["etag"] != tag


def test_the_metrics_report_the_hit_rate() -> None:
    client, _, _, _ = _client()
    for _ in range(4):
        client.get("/api/stability/status", headers=_who("ana"))
    stats = client.get("/api/cache", headers=_who("ana")).json()["cache"]
    assert stats["enabled"] and stats["hits"] == 3 and stats["misses"] == 1 and stats["hit_rate"] == 0.75


def test_without_a_cache_reads_are_unchanged() -> None:
    sql = _Warehouse()
    app = create_app(
        lambda _t: {"stability": Operations(sql, "main.mon", now=lambda: NOW)},
        allowed_hosts=(HOST,),
        clock=lambda: NOW,
    )
    client = TestClient(app, base_url=f"http://{HOST}")
    first, second = client.get("/api/stability/status"), client.get("/api/stability/status")
    assert "x-cache" not in first.headers and "etag" not in first.headers and second.json() == first.json()
    assert sql.selects() == 2
    assert client.get("/api/cache").json() == {"cache": {"enabled": False}}


def _args(**overrides: Any) -> argparse.Namespace:  # noqa: ANN401
    return argparse.Namespace(**overrides)


def test_the_flags_build_the_cache_and_no_cache_turns_it_off() -> None:
    cache = cli.cache_for(_args(cache_size=10, cache_probe_seconds=2.0, cache_stale_seconds=9.0))
    assert (cache.max_entries, cache.probe_seconds, cache.stale_seconds) == (10, 2.0, 9.0)
    defaults = cli.cache_for(_args())
    assert (defaults.max_entries, defaults.probe_seconds, defaults.stale_seconds) == (512, 5.0, 60.0)
    with pytest.raises(UsageError, match="--cache-size"):
        cli.cache_for(_args(cache_size=0))
    parsed = argparse.ArgumentParser()
    sub = parsed.add_subparsers()
    cli.register(sub)
    args = parsed.parse_args(["app", "--no-cache", "--cache-size", "7"])
    assert args.no_cache and args.cache_size == 7


def test_peek_returns_what_is_held_without_computing_or_counting() -> None:
    cache = ReadCache()
    key = Key("ana", "stability", "status")
    assert cache.peek(key) == (False, None)
    calls: list[int] = []
    cache.get(key, lambda: "v1", lambda: calls.append(1) or {"rows": 1})
    assert cache.peek(key) == (True, {"rows": 1})
    assert cache.peek(Key("bo", "stability", "status")) == (False, None)
    assert calls == [1] and cache.snapshot()["misses"] == 1 and cache.snapshot()["hits"] == 0


def test_a_press_drops_the_callers_reads_once_and_nobody_elses() -> None:
    client, houses, _, _ = _client()
    paths = ("/api/overview", "/api/stability/status", "/api/model/alerts")

    def served(name: str, mark: str = "") -> list[str]:
        headers = {**_who(name), **({"x-read-again": mark} if mark else {})}
        return [client.get(path, headers=headers).headers["x-cache"] for path in paths]

    assert served("ana") == served("bob") == ["miss"] * 3
    before = houses["tok-ana"].selects()
    assert served("ana", "press-1") == ["miss"] * 3  # the reads of one press share one drop
    assert houses["tok-ana"].selects() > before
    after = houses["tok-ana"].selects()
    assert served("ana", "press-1") == served("ana") == ["hit"] * 3  # one press, one read; a refresh uses the cache
    assert served("bob") == ["hit"] * 3
    assert houses["tok-ana"].selects() == after
    assert served("ana", "press-2") == ["miss"] * 3


def test_a_press_of_a_refused_caller_drops_nothing() -> None:
    client, _, _, store = _client()
    client.get("/api/stability/status", headers=_who("ana"))
    assert client.get("/api/stability/status", headers={"x-read-again": "press-1"}).status_code == 401
    assert len(store) == 1
