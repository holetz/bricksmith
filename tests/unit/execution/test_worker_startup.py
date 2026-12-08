"""The worker record: four instants, the intervals between them, and how a submitter hands them to a worker."""

from __future__ import annotations

from bricksmith.runner.startup import (
    ENV_COMPUTE_READY,
    ENV_ENV_INSTALLED,
    ENV_SUBMITTED,
    PHASES,
    WorkerStartup,
)


def full() -> WorkerStartup:
    return WorkerStartup(
        "w1", "big", submitted=100.0, compute_ready=130.0, environment_installed=190.0, first_claim=200.0
    )


def test_the_three_intervals_and_the_total_come_from_the_four_instants() -> None:
    phases = full().phases()
    assert tuple(phases) == PHASES
    assert phases == {
        "submit_to_ready": 30.0, "ready_to_installed": 60.0, "installed_to_claim": 10.0, "total": 100.0,
    }  # fmt: skip


def test_an_interval_with_an_unknown_endpoint_is_absent() -> None:
    record = WorkerStartup("w1", compute_ready=5.0, first_claim=9.0)
    assert record.phases() == {
        "submit_to_ready": None, "ready_to_installed": None, "installed_to_claim": None, "total": None,
    }  # fmt: skip
    assert WorkerStartup("w1", submitted=1.0, first_claim=4.0).phases()["total"] == 3.0


def test_claiming_stamps_the_first_claim_and_keeps_the_rest() -> None:
    record = WorkerStartup("w1", submitted=1.0).claimed(7.0)
    assert (record.submitted, record.first_claim) == (1.0, 7.0)


def test_the_json_form_names_the_known_instants_and_round_trips() -> None:
    record = WorkerStartup("w1", "big", submitted=1.5, first_claim=4.0)
    assert record.to_dict() == {"worker_id": "w1", "worker_class": "big", "submitted": 1.5, "first_claim": 4.0}
    assert WorkerStartup.from_dict(record.to_dict()) == record


def test_a_dict_without_a_worker_is_no_record_and_a_bad_instant_is_unknown() -> None:
    assert WorkerStartup.from_dict({"submitted": 1.0}) is None
    record = WorkerStartup.from_dict({"worker_id": "w", "submitted": "soon", "first_claim": True, "compute_ready": 2})
    assert record == WorkerStartup("w", compute_ready=2.0)


def test_from_environ_reads_the_variables_and_ignores_malformed_ones() -> None:
    environ = {ENV_SUBMITTED: "10.5", ENV_COMPUTE_READY: "12", ENV_ENV_INSTALLED: "not-a-time"}
    record = WorkerStartup.from_environ(environ, worker_id="w1", worker_class="big")
    assert record == WorkerStartup("w1", "big", submitted=10.5, compute_ready=12.0)
    assert WorkerStartup.from_environ({ENV_SUBMITTED: "nan"}, worker_id="w").submitted is None
    assert WorkerStartup.from_environ({}, worker_id="w") == WorkerStartup("w")
    assert WorkerStartup.from_environ({ENV_SUBMITTED: "inf"}, worker_id="w").submitted is None
