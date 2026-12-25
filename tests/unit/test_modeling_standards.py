"""The modeling standards pages are complete, their examples run and their claims about bricksmith hold."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from bricksmith.mlops.selection.metrics import woe_table
from bricksmith.mlops.stages import parse_development
from bricksmith.mlops.stages.rows import build_abt
from bricksmith.monitor.bins import fit_bins

pytestmark = pytest.mark.docs

ROOT = Path(__file__).resolve().parents[2]
MODELING = ROOT / "docs" / "standards" / "modeling"
PAGES = (
    "sample-and-event.md",
    "model-family.md",
    "binning-and-woe.md",
    "imbalance-and-calibration.md",
    "rejects-and-low-default.md",
)
WITH_EXAMPLES = tuple(page for page in PAGES if page != "model-family.md")
PYTHON_BLOCK = re.compile(r"```python\n(.*?)```", re.DOTALL)
RELATIVE_LINK = re.compile(r"\]\((?!https?://)([^)#\s]+)")


def _read(page: str) -> str:
    return (MODELING / page).read_text(encoding="utf-8")


@pytest.mark.parametrize("page", PAGES)
def test_page_is_a_complete_decision_guide(page: str) -> None:
    text = _read(page)
    assert "type: standard" in text
    assert "authority: background" in text, "a guide stays a proposal until a study confirms it"
    for heading in ("## Record", "## Ask, never assume", "## References"):
        assert heading in text, f"{page} lacks {heading}"
    assert f"]({page})" in _read("index.md")


@pytest.mark.parametrize("page", ["index.md", *PAGES])
def test_relative_links_resolve(page: str) -> None:
    for target in RELATIVE_LINK.findall(_read(page)):
        assert (MODELING / target).exists(), f"{page} links to a missing {target}"


@pytest.mark.parametrize("page", WITH_EXAMPLES)
def test_examples_run(page: str) -> None:
    blocks = PYTHON_BLOCK.findall(_read(page))
    assert blocks
    for block in blocks:
        assert "assert" in block
        exec(compile(block, page, "exec"), {})  # noqa: S102 - the repository's own documented example


def test_a_lone_woe_variable_has_coefficient_minus_one() -> None:
    np = pytest.importorskip("numpy")
    from bricksmith.mlops.glm import fit_logit  # noqa: PLC0415

    counts = {"low": (10, 190), "mid": (30, 170), "high": (60, 140)}
    spec = fit_bins("risk", {k: sum(c) for k, c in counts.items()}, {"type": "categorical"})
    table = woe_table(spec, {spec.assign(k): c for k, c in counts.items()})
    x, y = [], []
    for value, (events, non_events) in counts.items():
        x += [[1.0, table.woe_of(value)]] * (events + non_events)
        y += [1.0] * events + [0.0] * non_events
    model = fit_logit(("intercept", "risk_woe"), np.array(x), np.array(y), {})
    assert model.estimates == pytest.approx((math.log(100 / 500), -1.0))


def test_stratify_also_samples_an_out_of_time_training_abt() -> None:
    development = parse_development(
        {
            "model": "churn",
            "entity_keys": ["account_id"],
            "as_of": "2024-12-31",
            "samples": {
                "dev": {"role": "train", "start": "2024-01-31", "end": "2024-01-31"},
                "oot": {"role": "out_of_time", "start": "2024-05-31", "end": "2024-05-31"},
            },
            "label": {"name": "bad", "horizon": 3, "definition": "synthetic"},
            "stratify": {"seed": 11, "fractions": {"0": 0.5}},
        }
    )
    rows = [{"account_id": i, "closing_date": "2024-05-31", "bad": int(i < 20)} for i in range(400)]
    training = list(build_abt(rows, development, "oot").data)
    scoring = list(build_abt(rows, development, "oot", purpose="scoring").data)
    assert sum(r["bad"] for r in training) == 20
    assert len(training) < 300
    assert len(scoring) == 400
