"""The configured values a screen shows on purpose: what looks like a secret in them is hidden, wherever they appear."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.portal.config import from_data, profile_state, shown_profile
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.costs import PANEL as COSTS
from bricksmith.portal.panels.jobs import PANEL as JOBS
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.shown import clean
from bricksmith.portal.work.models import WriteResult

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.portal.work.source import WorkSource

HIDDEN = "hunter2-invented"
ADDRESS = f"https://someone:{HIDDEN}@files.example/x"


def test_every_text_is_cleaned_whole_and_the_shape_stays() -> None:
    value = {"a": [ADDRESS, 3, None, True], "b": {"c": (ADDRESS, "plain")}, "d": "x" * 40_000}
    found = clean(value)
    assert HIDDEN not in json.dumps(found)
    assert found["a"][1:] == [3, None, True]
    assert found["b"]["c"][1] == "plain"
    assert found["d"] == value["d"]  # never cut


@pytest.mark.parametrize(
    ("profiles", "profile", "state"),
    [
        ("[free]\n", "free", "set"),
        ("[free]\n", HIDDEN, "wrong"),
        ("[free]\n", None, "unset"),
        ("bad\n", "free", "unread"),
    ],
)  # fmt: skip
def test_a_profile_is_shown_only_when_this_machine_has_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profiles: str, profile: str | None, state: str
) -> None:
    (tmp_path / "cfg").write_text(profiles, encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "cfg"))
    config = from_data({"portal": {"profile": profile} if profile else {}})
    assert (profile_state(config), shown_profile(config)) == (state, "free" if state == "set" else None)
    ctx = PortalContext(tmp_path, config)
    for panel in (JOBS, COSTS):
        assert panel.describe(ctx)["cli"].endswith("--profile free" if state == "set" else "--profile <profile>")


def test_the_quality_grid_hides_a_secret_and_its_gap_still_becomes_a_spec(tmp_path: Path) -> None:
    table: dict[str, Any] = {
        "dimensions": ["on-time"], "ledger": "https:/ledger.json?token=" + HIDDEN,
        "evidence": [{"dimension": "on-time", "kind": "check", "ref": ADDRESS}],
        "deliveries": [{"period": "2026-09", "milestone": ADDRESS, "deadline": "2026-10-05", "cause": ADDRESS}],
    }  # fmt: skip
    kept: list[str] = []

    class Work:
        def capture(self, title: str, problem: str) -> WriteResult:
            kept.extend((title, problem))
            return WriteResult(ok=True, spec_id="7")

    panel = Quality(work=lambda _ctx: cast("WorkSource", Work()))
    ctx = PortalContext(tmp_path, from_data({"portal": {"quality": table}}))
    grid = panel.grid(ctx, {})
    assert HIDDEN not in json.dumps([grid, panel.summary(ctx).payload()])
    [gap] = grid["gaps"]
    assert panel.gap_spec(ctx, {"evidence": gap["id"]})["ok"] is True
    assert HIDDEN not in "".join(kept)
