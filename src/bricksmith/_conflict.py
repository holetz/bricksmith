"""Tell a Delta concurrency conflict from any other error, for the task queue and the monitor table writes.

It reads the class of the error and Delta's own exception names, codes and sentences. Java stack frames and names in
backticks are left out: Spark's thread pool (``java.util.concurrent``) is in the trace of every failed job, and a table
or a column can be called ``concurrent_updates``.
"""

from __future__ import annotations

import re

#: One line of a Java stack trace: ``at package.Class.method(File.scala:1)``.
_FRAME = re.compile(r"^\s*at\s+\S+\(.*\).*$", re.MULTILINE)
#: A name quoted in backticks, such as a table or a column.
_QUOTED = re.compile(r"`[^`\n]*`")
_NAMES = re.compile(
    r"\b(?:Concurrent(?:Write|Append|DeleteRead|DeleteDelete|Transaction)|DeltaConcurrentModification"
    r"|MetadataChanged|ProtocolChanged)Exception\b"
)
_CODES = re.compile(
    r"\bDELTA_(?:CONCURRENT_\w+|METADATA_CHANGED|PROTOCOL_CHANGED|MAX_COMMIT_RETRIES_EXCEEDED"
    r"|FEATURE_DROP_CONFLICT_REVALIDATION_FAIL)\b"
)
_SENTENCES = re.compile(r"\b(?:concurrent (?:update|transaction|commit)|transaction conflict)", re.IGNORECASE)


def is_conflict(error: BaseException) -> bool:
    """Tell whether ``error`` says a concurrent writer got in the way, so the same write may land on a new try."""
    kind = type(error).__name__
    if "concurrent" in kind.lower() or "conflict" in kind.lower():
        return True
    words = _QUOTED.sub("", _FRAME.sub("", f"{kind} {error}"))
    return any(pattern.search(words) for pattern in (_NAMES, _CODES, _SENTENCES))


__all__ = ["is_conflict"]
