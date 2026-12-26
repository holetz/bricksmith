"""One rule tells a Delta concurrency conflict from a permanent error, for the task queue and for monitoring."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.monitor.retry import pause_before_retry
from bricksmith.runner.queue import QueueConflictError
from bricksmith.runner.queue_delta import DeltaQueueStore

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

TRACE = (
    "\n\tat org.apache.spark.sql.delta.ConflictChecker.checkConflicts(ConflictChecker.scala:150)"
    "\n\tat java.base/java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1144)"
    "\nCaused by: java.util.concurrent.ExecutionException: org.apache.hadoop.fs.ChecksumException: Checksum error"
    "\n\tat java.base/java.util.concurrent.FutureTask.run(FutureTask.java:317)"
)
# The conflict codes of delta-error-classes.json in delta-spark 4.0.0, each with a shortened message, and texts like
# those of the queue's and the monitor's tests.
CONFLICTS = [
    "[DELTA_CONCURRENT_APPEND] ConcurrentAppendException: Files were added to the root by a concurrent update.",
    (
        "[DELTA_CONCURRENT_DELETE_DELETE] ConcurrentDeleteDeleteException: This transaction attempted to delete one or"
        " more files that were deleted by a concurrent update."
    ),
    "[DELTA_CONCURRENT_DELETE_READ] This transaction attempted to read files deleted by a concurrent update.",
    (
        "[DELTA_CONCURRENT_TRANSACTION] ConcurrentTransactionException: This error occurs when multiple streaming"
        " queries are using the same checkpoint to write into this table."
    ),
    "[DELTA_CONCURRENT_WRITE] ConcurrentWriteException: A concurrent transaction has written new data.",
    "[DELTA_METADATA_CHANGED] The metadata of the Delta table has been changed by a concurrent update.",
    "[DELTA_PROTOCOL_CHANGED] The protocol version of the Delta table has been changed by a concurrent update.",
    "[DELTA_MAX_COMMIT_RETRIES_EXCEEDED] This commit has failed as it has been tried 10 times but did not succeed.",
    (
        "[DELTA_FEATURE_DROP_CONFLICT_REVALIDATION_FAIL] Cannot drop feature because a concurrent transaction modified"
        " the table."
    ),
    "io.delta.exceptions.ConcurrentAppendException",
    "ConcurrentAppendException",
    "Transaction conflict detected",
    "a concurrent update won",
    "CONCURRENT update",
]
PERMANENT = [
    "[TABLE_OR_VIEW_NOT_FOUND] The table or view `main`.`s`.`conflicts` cannot be found.",
    "[TABLE_OR_VIEW_NOT_FOUND] The table or view main.s.concurrent_updates cannot be found.",
    "[UNRESOLVED_COLUMN] A column `concurrent update` cannot be resolved. Did you mean `transaction conflict`?",
    "[UNRESOLVED_COLUMN] A column `ConcurrentAppendException` cannot be resolved.",
    "[UNRESOLVED_COLUMN] `delta_concurrent_append` cannot be resolved.\n== SQL ==\nUPDATE main.s.conflict_log SET x",
    "[DELTA_CONFLICT_SET_COLUMN] There is a conflict from these SET columns: a, a.",
    "java.util.ConcurrentModificationException",
    "[FAILED_READ_FILE.NO_HINT] Encountered error while reading file /queue/0.json.",
    "PERMISSION_DENIED",
]


def _wrapped(text: str) -> str:
    """Return ``text`` as a failed Spark job reports a chained error."""
    return (
        f"An error occurred while calling o9.sql.\n: org.apache.spark.SparkException: Job aborted.\nCaused by: {text}"
    )


SHAPES = {
    "plain": str,
    "traced": lambda text: text + TRACE,
    "wrapped": _wrapped,
    "wrapped and traced": lambda text: _wrapped(text) + TRACE,
}


class Failing:
    """Raise ``error`` on every statement, counting them."""

    def __init__(self, error: Exception) -> None:
        self.error, self.calls = error, 0

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
        del statement, params
        self.calls += 1
        raise self.error


def _queue_retries(error: Exception) -> bool:
    sql = Failing(error)
    with pytest.raises((QueueConflictError, type(error))):
        DeltaQueueStore(sql, "main.ops.queue", retries=1, wait=lambda _s: None).rows("run-1")
    return sql.calls == 2


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("text", CONFLICTS)
def test_a_conflict_is_retried_by_the_queue_and_by_monitoring(text: str, shape: str) -> None:
    error = RuntimeError(SHAPES[shape](text))

    assert _queue_retries(error)
    assert pause_before_retry(error, 2) == 2.0


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("text", PERMANENT)
def test_a_permanent_error_is_raised_by_the_queue_and_by_monitoring(text: str, shape: str) -> None:
    error = RuntimeError(SHAPES[shape](text))

    assert not _queue_retries(error)
    assert pause_before_retry(error, 2) is None


@pytest.mark.parametrize("name", ["ConcurrentAppendException", "MetadataChangedException", "ResourceConflict"])
def test_the_class_of_the_error_alone_says_it_is_a_conflict(name: str) -> None:
    error = type(name, (Exception,), {})("the write was refused")

    assert _queue_retries(error)
    assert pause_before_retry(error, 1) == 1.0


def test_the_rule_loads_neither_pyspark_nor_delta() -> None:
    code = "import sys, bricksmith._conflict; print(sorted({'pyspark', 'delta'} & set(sys.modules)))"

    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout == "[]\n"
