"""The levels a move writes: they give the order, and no smaller set does."""

from __future__ import annotations

import itertools
import math
import random

import pytest

from bricksmith.portal.work.order import fewest_levels, level_of, passed

INF = math.inf


def rises(keys: list[tuple[float, str, str]], levels: dict[int, int]) -> bool:
    new = [(levels.get(i, k[0]), k[1], k[2]) for i, k in enumerate(keys)]
    return all(a < b for a, b in itertools.pairwise(new))


def fewest_by_trying(keys: list[tuple[float, str, str]]) -> int:
    """The least number of keys whose level must change, by trying every set and every whole level near them."""
    span = range(-8, 14)
    for size in range(len(keys) + 1):
        for chosen in itertools.combinations(range(len(keys)), size):
            for levels in itertools.combinations_with_replacement(span, size):
                if rises(keys, dict(zip(chosen, levels, strict=True))):
                    return size
    raise AssertionError(keys)


def test_the_levels_give_the_order_with_the_fewest_writes() -> None:
    draw = random.Random(676)  # noqa: S311 - cases to try, not a secret
    for _ in range(150):
        keys = [
            (draw.choice([INF, INF, 1, 2, 3, 5]), draw.choice(["2025-01-01", "2025-01-02"]), str(n))
            for n in draw.sample(range(10, 99), draw.randint(1, 4))
        ]
        levels = fewest_levels(keys)
        assert rises(keys, levels), keys
        assert len(levels) == fewest_by_trying(keys), keys


def test_one_level_puts_a_spec_first_and_room_between_two_takes_one_write() -> None:
    plain = [(INF, "2025-01-01", str(n)) for n in range(10, 40)]
    assert fewest_levels([plain[9], *plain[:9], *plain[10:]]) == {0: 10}
    levelled = [(10.0, "", "1"), (40.0, "", "4"), (20.0, "", "2"), (30.0, "", "3")]
    assert fewest_levels(levelled) == {1: 15}
    assert fewest_levels(plain) == {}


@pytest.mark.parametrize(
    ("row", "level"),
    [({}, INF), ({"priority": None}, INF), ({"priority": {"level": "7"}}, 7), ({"priority": {"level": 2}}, 2),
     ({"priority": {"level": "high"}}, INF), ({"priority": {"level": "nan"}}, INF)],
)  # fmt: skip
def test_a_level_that_is_no_number_comes_last(row: dict[str, object], level: float) -> None:
    assert level_of(row) == level


def test_a_move_passes_the_specs_between_its_two_places() -> None:
    order = ["1", "2", "3", "4"]
    assert passed(order, "4", ["1", "4", "2", "3"]) == ["2", "3"]
    assert passed(order, "1", ["2", "3", "1", "4"]) == ["2", "3"]
    assert passed(order, "2", order) == []
