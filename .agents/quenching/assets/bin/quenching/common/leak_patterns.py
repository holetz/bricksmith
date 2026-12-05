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


# Paths whose content may carry sample secrets on purpose: the scanner's own tests and fixtures.
# Only the write-time guard honours it; `cq security leak` still scans every tracked file.
EXEMPT_PATH = re.compile(r"(?:^|/)(?:tests?|fixtures?|testdata)/")


def scan_generic(text: str) -> list[str]:
    """The labels of the generic patterns `text` matches, one per label, in declaration order."""
    return [label for label, pattern in GENERIC_PATTERNS.items() if pattern.search(text)]


def exempt(rel_path: str) -> bool:
    """Whether the root-relative `rel_path` is a test or fixture the write-time guard lets through."""
    return bool(EXEMPT_PATH.search(rel_path.replace("\\", "/")))
