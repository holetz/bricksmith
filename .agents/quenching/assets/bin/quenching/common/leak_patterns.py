"""The generic leak patterns, alone: `re` and nothing else.

Two callers read them: the leak scanner (`quenching.common.leak`) and the `guard-edits` hook, which
loads this file by path so a write is judged before it lands without importing the `cq` package.
A match is reported by label only, never by the text it matched.
"""
from __future__ import annotations

import re

GENERIC_PATTERNS: dict[str, re.Pattern[str]] = {
    "brazilian-cpf": re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"),
    "brazilian-cnpj": re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b"),
    "azure-databricks-host": re.compile(r"adb-\d{6,}\.\d+\.azuredatabricks\.net", re.IGNORECASE),
    "databricks-pat": re.compile(r"\bdapi[0-9a-f]{32}\b"),
    "classic-cluster-id": re.compile(r"\b\d{4}-\d{6}-[a-z0-9]{8}\b"),
    "private-key": re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----"),
    # Provider tokens with a fixed prefix: the prefix makes a match near-certain, so these stay
    # precise where a generic `password=` or `token:` pattern would refuse ordinary prose.
    "github-token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})"),
    "aws-access-key-id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "anthropic-api-key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "openai-project-key": re.compile(r"\bsk-proj-[A-Za-z0-9_-]{40,}"),
    "slack-token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    "gitlab-token": re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),
    # Characters a reader cannot see but a model reads: zero-width and bidi controls, the BOM
    # anywhere but where an editor puts it, and the Unicode tag block that smuggles ASCII. Every
    # command body, reference and imported doc is loaded straight into an agent's context, so a
    # hidden instruction there is an injection no review catches by eye. ZWJ (U+200D) is left
    # out: it joins emoji sequences in ordinary prose.
    "hidden-unicode": re.compile(
        "[\u200b\u200c\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069"
        "\U000e0000-\U000e007f]|(?!^)\ufeff"),
}


# Paths that hold samples on purpose: the scanner's own tests and fixtures. The write-time guard
# no longer lets the whole path through (a real secret pasted into a test is a real leak): it only
# honours the two example marks below there. `cq security leak` still scans every tracked file.
EXEMPT_PATH = re.compile(r"(?:^|/)(?:tests?|fixtures?|testdata)/")

# An example mark on the matched value itself: the `EXAMPLE` suffix of AWS's documentation keys, or
# `fake`, `dummy`, `example`, `placeholder` anywhere in the token the edges below cut around it.
SAMPLE_MARK = re.compile(r"fake|dummy|example|placeholder", re.IGNORECASE)
# An explicit annotation on the same line, for a value that cannot carry the mark (a CPF, a hex id).
SAMPLE_NOTE = re.compile(r"\bleak-ok\b")
# What bounds the value around a match: whitespace, quotes and the punctuation that glues a variable
# name (`FAKE_KEY=`), another CSV column (`a@example.com,`) or a URL host (`example.com/?k=`) to it.
# A narrower token only tightens the guard: a mark outside the value no longer exempts it.
VALUE_EDGE = re.compile(r"[\s\"'`=,:;?&/@()\[\]{}<>]")


def scan_generic(text: str) -> list[str]:
    """The labels of the generic patterns `text` matches, one per label, in declaration order."""
    return [label for label, pattern in GENERIC_PATTERNS.items() if pattern.search(text)]


def _marked(text: str, start: int, end: int) -> bool:
    """Whether the match `text[start:end]` carries an example mark or a same-line annotation."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    if SAMPLE_NOTE.search(text[line_start:line_end]):
        return True
    left = start
    while left > line_start and not VALUE_EDGE.match(text[left - 1]):
        left -= 1
    right = end
    while right < line_end and not VALUE_EDGE.match(text[right]):
        right += 1
    return bool(SAMPLE_MARK.search(text[left:right]))


def scan_unmarked(text: str) -> list[str]:
    """Like `scan_generic`, but a label counts only while one of its matches is not marked as an example."""
    return [label for label, pattern in GENERIC_PATTERNS.items()
            if any(not _marked(text, m.start(), m.end()) for m in pattern.finditer(text))]


def exempt(rel_path: str) -> bool:
    """Whether the root-relative `rel_path` is a test or fixture, where the example marks are honoured."""
    return bool(EXEMPT_PATH.search(rel_path.replace("\\", "/")))
