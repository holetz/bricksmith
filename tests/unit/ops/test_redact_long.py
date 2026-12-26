"""A long text is masked in a time that grows with its length, and reads as it did when each name searched alone."""

from __future__ import annotations

import logging
import random
import re
import time
import tracemalloc
from typing import TYPE_CHECKING

import pytest

from bricksmith.ops import redact
from bricksmith.ops.redact import redact_text
from bricksmith.portal.shown import clean
from bricksmith.sdk_log import mask_sdk_log

if TYPE_CHECKING:
    from collections.abc import Callable

SECRET = "Frost-1234"  # noqa: S105 - an invented value
# The longer text is 16 times the shorter one: a cost in proportion to the length is about 16 times as much, and one
# that grows with its square 256 times. The bound between them leaves room for a loaded machine on one side and for the
# part of an old cost that was not square on the other.
TIMES, BOUND = 16, 40


def _whole(text: str) -> str:
    return redact_text(text, limit=len(text) + 1)


def _logged(text: str) -> str:
    """Return ``text`` as the filter on the SDK's logger leaves it."""
    logger = logging.getLogger("databricks.sdk")
    kept = list(logger.filters)
    record = logging.LogRecord(logger.name, logging.WARNING, __file__, 1, text, None, None)
    try:
        mask_sdk_log()
        logger.filter(record)
    finally:
        logger.filters[:] = kept
    return record.getMessage()


def _seconds(mask: Callable[[str], str], text: str, runs: int) -> float:
    """Return the least processor time of ``runs`` runs in this thread."""
    times = []
    for _ in range(runs):
        start = time.thread_time()
        mask(text)
        times.append(time.thread_time() - start)
    return min(times)


def _grows_with_the_length(mask: Callable[[str], str], short: str, long: str) -> bool:
    """Compare the two times; the long text runs again only when it was slow, as on a loaded machine."""
    least = _seconds(mask, short, 3)
    return any(_seconds(mask, long, 1) < BOUND * least for _ in range(3))


# Each of these took the square of its length: every name read the rest of its line, or of the part, once more.
@pytest.mark.parametrize(
    ("mask", "unit", "end"),
    [
        (_whole, "data=[", ""),
        (clean, "data=[", ""),
        (_logged, "data=[", ""),
        (_whole, "data=[]x ", ""),
        (_whole, "rows = (", ""),
        (_whole, "eyJaaaaaaaa-", ""),
        (_whole, "token: | # ", "\r x"),
    ],
)
def test_the_time_grows_with_the_length_and_not_with_its_square(
    mask: Callable[[str], str], unit: str, end: str
) -> None:
    units = 4_000 // len(unit)
    assert _grows_with_the_length(mask, unit * units + end, unit * units * TIMES + end)


def _peak(text: str) -> int:
    """Return the most memory that masking ``text`` holds at one time, in bytes."""
    tracemalloc.start()
    try:
        _whole(text)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _shared(opening: str, names: str, size: int) -> str:
    return f"password='token=x' token={opening * (size // 2 // len(opening))}{names * (size // 2 // len(names))}"


# A name inside a quoted value goes away with it, so the names count differently before and after: then each one is
# given the widest opening of them all. That opening was stored again for each name. Memory does not vary with the load.
@pytest.mark.parametrize(
    ("opening", "names"),
    [("(", " token=a"), ("({[", " token=a"), ("(", " token=a)"), ("({", " token=a})"), ("(", " token=(a")],
)
def test_the_memory_of_many_names_that_share_a_long_opening_grows_with_the_length(opening: str, names: str) -> None:
    assert _peak(_shared(opening, names, 250 * TIMES)) < BOUND * _peak(_shared(opening, names, 250))


def test_the_time_of_many_names_that_share_a_long_opening_grows_with_the_length() -> None:
    assert _grows_with_the_length(_whole, _shared("(", " token=a", 500), _shared("(", " token=a", 500 * TIMES))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"data=[{SECRET}] ok", "data=<redacted> ok"),
        (f"data=[1]x {SECRET}] ok", "data=<redacted> ok"),
        (f"data=[1]x {SECRET}\nrows: ({SECRET}), b", f"data=[1]x {SECRET}\nrows: <redacted>, b"),
        (f"data=[ data=[{SECRET}] data=[{SECRET}", f"data=<redacted> data=[{SECRET}"),
        ("records = {a}\nvalues=[b}", "records = <redacted>\nvalues=<redacted>"),
        ("database=[1] ok", "database=[1] ok"),
        ("eyJaaaaaaaa-eyJbbbbbbbb.eyJcccccccc.dddddddd x", "<redacted> x"),
        ("eyJaaaaaaaa eyJbbbbbbbb.dddddddd", "eyJaaaaaaaa <redacted>"),
        ("eyJaaaaaaaa-eyJbbbbbbbb.ddd eyJcccccccc.dddddddd", "eyJaaaaaaaa-eyJbbbbbbbb.ddd <redacted>"),
        (f"token: | # note\n  {SECRET}\nok", "token: <redacted>\nok"),
        ("token: | # note\r x", "token: <redacted> # note\r x"),
        (f"  password=[\r\n    {SECRET}\r\n  ok", "  password=<redacted>\r\n  ok"),
        (f"a\rpassword=[\r  {SECRET}\nok", "a\rpassword=<redacted>\nok"),
        ("password='token=x' token=({[ token=a) b] c}) d", "password='<redacted>' token=<redacted> d"),
        ("password='token=x' token=(( token=a) token=b) c) d", "password='<redacted>' token=<redacted>"),
        (f"  export MY_TOKEN=a {SECRET} ;b=1", "  export MY_TOKEN=<redacted>;b=1"),
    ],
)
def test_the_forms_read_as_before(text: str, expected: str) -> None:
    assert redact_text(text, limit=5000) == expected


_PLAIN_ROWS = re.compile(
    r"(?i)\b(rows?|records?|values|sample|data)(\s*[=:]\s*)[\[({].*?[\])}](?=\s|$|[,;])"
)  # the one pattern each search replaces, slow on a long text
_PLAIN_TOKEN = re.compile(r"\b(?:eyJ[A-Za-z0-9_-]{8,}\.){1,2}[A-Za-z0-9_-]{8,}\b")


@pytest.mark.parametrize("seed", range(4))
def test_each_search_finds_what_its_plain_pattern_finds(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - not for a secret
    rows = ["data=[", "rows: (", "Values =\n{", "x", "]", ")", "}", " ", ",", "\n", "\r", "[1]", "data"]
    tokens = ["eyJ", "eyJabcdefgh", "abcdefgh", "-", "--------", ".", " ", "\n", "é", "eyJabcdefgh-eyJabcdefgh."]
    for _ in range(1000):
        text = "".join(rng.choices(rows, k=rng.randrange(1, 20)))
        assert redact._mask_rows(text) == _PLAIN_ROWS.sub(r"\1\2<redacted>", text)  # noqa: SLF001
        text = "".join(rng.choices(tokens, k=rng.randrange(1, 20)))
        assert redact._mask_web_tokens(text) == _PLAIN_TOKEN.sub("<redacted>", text)  # noqa: SLF001


@pytest.mark.parametrize(
    ("mask", "shape"),
    [
        (clean, "password={}"),
        (_logged, "password={}"),
        (clean, 'password="a {}"'),
        (clean, "token=['a',\n  '{}']"),
        (clean, "data=[{}]"),
        (clean, "--token {}"),
        (clean, "https://u:{}@h.example/x"),
        (clean, f"-----BEGIN {'PRIVATE KEY'}-----\n{{}}\n-----END {'PRIVATE KEY'}-----"),
    ],
)
def test_a_long_text_is_whole_and_hides_a_secret_across_the_bound(mask: Callable[[str], str], shape: str) -> None:
    secret = shape.format(SECRET)
    inside = secret.index(SECRET) + len(SECRET) // 2
    for back in (1, inside, len(secret) - 1):  # how much of it lies before the 32,768 characters of the default bound
        lead = ("word " * 6554)[: 32_768 - back - 1]
        out = mask(f"{lead} {secret}\nmore and the end-of-text")
        assert SECRET not in out
        assert "<redacted>" in out
        assert out.endswith("end-of-text")
