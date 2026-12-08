"""The Genie promotion gate: fingerprints, the workspace ledger, rehearsal evidence, recreations and rollback."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.dab import deploy
from bricksmith.dab import genie_promotion as promotion
from bricksmith.dab.genie_promotion import Entry, GenieGateError, Ledger
from bricksmith.dab.model import GenieSpaceResource
from bricksmith.dab.plan import parse_plan
from bricksmith.errors import ConfigError, UsageError
from bricksmith.tasks.project import TargetNames

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

REVISION = "a" * 40
OTHER = "b" * 40
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
DECLARED = TargetNames(name="prod", protected=True, origins=("svc",), branch="main")
CONTEXT = ExecutionContext(environment="test", bundle_target="prod", profile="p")


def space(body: str = '{"version": 2}', title: str = "Sales questions", key: str = "sales") -> GenieSpaceResource:
    return GenieSpaceResource(key=key, title=title, warehouse_id="w1", serialized_space=body)


def store(folder: Path, name: str, verdicts: dict[str, str], **fields: Any) -> None:  # noqa: ANN401 - JSON fields
    folder.mkdir(parents=True, exist_ok=True)
    run = {
        "revision": REVISION,
        "target": "prod",
        "status": "DONE",
        "verdicts": verdicts,
        "fingerprint": promotion.fingerprint(space()),
    } | fields
    (folder / f"{name}.json").write_text(json.dumps(run), encoding="utf-8")


def judge(history: Path, latest: Entry | None = None, min_pass_rate: float | None = None) -> promotion.GateResult:
    return promotion.gate_space(space(), latest, history, revision=REVISION, target="prod", min_pass_rate=min_pass_rate)


def test_the_fingerprint_follows_title_and_body() -> None:
    assert promotion.fingerprint(space()) == promotion.fingerprint(space())
    assert promotion.fingerprint(space()) != promotion.fingerprint(space(title="Renamed"))
    assert promotion.fingerprint(space()) != promotion.fingerprint(space(body='{"version": 3}'))


def test_an_unchanged_agent_needs_no_evidence(tmp_path: Path) -> None:
    result = judge(tmp_path, Entry.deployed(space(), OTHER, NOW))
    assert result.ok
    assert not result.changed


@pytest.mark.parametrize("field", ["warehouse_id", "description", "parent_path"])
def test_a_change_of_warehouse_description_or_parent_path_alone_needs_a_rehearsal(tmp_path: Path, field: str) -> None:
    deployed = GenieSpaceResource(
        key="sales",
        title="Sales questions",
        warehouse_id="wh-1",
        serialized_space='{"version": 2}',
        description="old",
        parent_path="/a",
    )
    changed = GenieSpaceResource(
        key="sales",
        title="Sales questions",
        warehouse_id="wh-1",
        serialized_space='{"version": 2}',
        description="old",
        parent_path="/a",
    )
    changed = type(changed)(**{**changed.__dict__, field: "new"})
    result = promotion.gate_space(
        changed, Entry.deployed(deployed, OTHER, NOW), tmp_path, revision=REVISION, target="prod", min_pass_rate=None
    )
    assert result.changed
    assert not result.ok
    assert "genie-rehearse --space sales" in result.problems[0]


def test_a_change_without_a_rehearsal_is_blocked(tmp_path: Path) -> None:
    result = judge(tmp_path, Entry.deployed(space(body="{}"), OTHER, NOW))
    assert result.changed
    assert not result.ok
    assert "genie-rehearse --space sales" in result.problems[0]


def test_a_passing_rehearsal_allows_the_change(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "pass", "q2": "pass"})
    store(tmp_path / "published", "20261207T110000Z-r2", {"q1": "pass", "q2": "fail"})
    result = judge(tmp_path, min_pass_rate=0.9)
    assert result.ok
    assert result.pass_rate == pytest.approx(1.0)
    assert result.evidence.endswith("20261207T110000Z-r1.json")


def test_a_regression_against_the_published_agent_blocks(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "fail", "q2": "pass"})
    store(tmp_path / "published", "20261207T110000Z-r2", {"q1": "pass", "q2": "pass"})
    result = judge(tmp_path)
    assert not result.ok
    assert result.problems == ("regression 'q1': passes in the published agent, fails in the candidate",)


def test_a_pass_rate_below_the_threshold_blocks(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "pass", "q2": "review", "q3": "fail", "q4": "pass"})
    result = judge(tmp_path, min_pass_rate=0.75)
    assert result.pass_rate == pytest.approx(0.5)
    assert result.problems == ("pass rate 50% is below the target's genie_min_pass_rate 75%",)
    assert judge(tmp_path, min_pass_rate=0.5).ok


def test_a_rehearsal_that_graded_nothing_blocks(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {})
    assert "graded no benchmark" in judge(tmp_path).problems[0]


@pytest.mark.parametrize(
    "fields", [{"revision": OTHER}, {"target": "dev"}, {"status": "FAILED"}], ids=["revision", "target", "status"]
)
def test_a_run_for_another_revision_target_or_unfinished_is_ignored(tmp_path: Path, fields: dict[str, str]) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "pass"}, **fields)
    assert "no finished rehearsal" in judge(tmp_path).problems[0]


def test_an_unfinished_published_run_blocks_instead_of_skipping_the_regression_check(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "fail", "q2": "pass"})
    store(tmp_path / "published", "20261207T110000Z-r2", {"q1": "pass", "q2": "pass"}, status="FAILED")
    result = judge(tmp_path)
    assert not result.ok
    assert "published" in result.problems[0]
    assert "FAILED" in result.problems[0]


def test_a_rehearsal_of_another_body_is_not_evidence(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "pass"}, fingerprint=promotion.fingerprint(space("{}")))
    result = judge(tmp_path)
    assert not result.ok
    assert "no finished rehearsal" in result.problems[0]


def test_a_run_without_a_body_fingerprint_is_not_evidence(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T110000Z-r1", {"q1": "pass"}, fingerprint="")
    run = json.loads((tmp_path / "candidate" / "20261207T110000Z-r1.json").read_text(encoding="utf-8"))
    del run["fingerprint"]
    (tmp_path / "candidate" / "20261207T110000Z-r1.json").write_text(json.dumps(run), encoding="utf-8")
    assert "no finished rehearsal" in judge(tmp_path).problems[0]


def test_the_latest_matching_run_is_the_evidence(tmp_path: Path) -> None:
    store(tmp_path / "candidate", "20261207T100000Z-r1", {"q1": "fail"})
    store(tmp_path / "candidate", "20261207T110000Z-r2", {"q1": "pass"})
    store(tmp_path / "candidate", "20261207T120000Z-r3", {"q1": "fail"}, revision=OTHER)
    (tmp_path / "candidate" / "20261207T130000Z-broken.json").write_text("{", encoding="utf-8")
    assert judge(tmp_path, min_pass_rate=1).ok


def test_check_gate_reads_each_agents_default_history(tmp_path: Path) -> None:
    store(promotion.rehearsal_history(tmp_path, "sales") / "candidate", "20261207T110000Z-r1", {"q1": "pass"})
    other = space(key="ops", title="Ops")
    ledger = Ledger().record([Entry.deployed(other, OTHER, NOW)])
    results = promotion.check_gate(tmp_path, [space(), other], ledger, revision=REVISION, declared=DECLARED)
    assert [(item.key, item.changed, item.ok) for item in results] == [("sales", True, True), ("ops", False, True)]
    assert [entry.key for entry in promotion.deployed_entries([space(), other], results, REVISION, NOW)] == ["sales"]


def plan(action: str, key: str = "resources.genie_spaces.sales") -> Any:  # noqa: ANN401 - a BundlePlan
    return parse_plan({"plan_version": 2, "plan": {key: {"action": action}, "resources.jobs.a": {"action": "delete"}}})


@pytest.mark.parametrize("action", ["delete", "recreate"])
def test_an_undeclared_recreation_is_refused(action: str) -> None:
    assert promotion.recreations(plan(action), ()) == [f"sales ({action})"]
    assert promotion.recreations(plan(action), ("sales",)) == []
    assert promotion.recreations(plan("update"), ()) == []


def test_enforce_names_every_reason() -> None:
    blocked = promotion.GateResult("sales", changed=True, problems=("no rehearsal",))
    with pytest.raises(GenieGateError, match="sales: no rehearsal; the plan deletes or recreates ops") as caught:
        promotion.enforce(DECLARED, [blocked], ["ops (recreate)"])
    assert caught.value.code == "genie_gate_refused"
    promotion.enforce(DECLARED, [promotion.GateResult("sales", changed=False)], [])


def test_the_ledger_keeps_the_last_bodies_per_agent() -> None:
    ledger = Ledger()
    for number in range(promotion.KEEP + 2):
        ledger = ledger.record([Entry.deployed(space(body=f'{{"n": {number}}}'), f"{number:040d}", NOW)])
    history = ledger.history("sales")
    assert len(history) == promotion.KEEP
    assert history[-1].serialized_space == f'{{"n": {promotion.KEEP + 1}}}'
    assert Ledger.from_dict(json.loads(json.dumps(ledger.to_dict()))) == ledger


def test_rollback_picks_the_previous_body_or_the_named_revision() -> None:
    history = [Entry.deployed(space(body=f'{{"n": {n}}}'), f"{n}" * 40, NOW) for n in (1, 2, 3)]
    assert promotion.rollback_entry(history, None).revision == "2" * 40
    assert promotion.rollback_entry(history, "1111").revision == "1" * 40
    with pytest.raises(UsageError, match="no earlier recorded body was deployed at revision '3333'"):
        promotion.rollback_entry(history, "3333")
    with pytest.raises(UsageError, match="only one deployed body"):
        promotion.rollback_entry(history[:1], None)
    with pytest.raises(UsageError, match="nothing to roll back to"):
        promotion.rollback_entry([], None)
    assert history[0].resource().serialized_space == '{"n": 1}'


class Workspace:
    """A fake Databricks CLI holding workspace files by path."""

    def __init__(self, files: dict[str, str] | None = None, fail: str = "") -> None:
        self.files = dict(files or {})
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        if self.fail and args[1] == self.fail:
            return deploy.CliResult(1, "", "PERMISSION_DENIED: no")
        if args[:2] == ["workspace", "export"]:
            if args[2] not in self.files:
                return deploy.CliResult(1, "", "Error: RESOURCE_DOES_NOT_EXIST")
            return deploy.CliResult(0, self.files[args[2]], "")
        if args[:2] == ["workspace", "import"]:
            with open(args[args.index("--file") + 1], encoding="utf-8") as handle:  # noqa: PTH123
                self.files[args[2]] = handle.read()
        return deploy.CliResult(0, "", "")


def test_the_ledger_path_sits_beside_the_marker(tmp_path: Path) -> None:
    assert promotion.ledger_path(tmp_path / "proj", DECLARED) == "/Shared/.bricksmith/deployed/proj-prod.genie.json"
    marked = TargetNames(name="prod", protected=True, origins=("svc",), marker="/Shared/m.json")
    assert promotion.ledger_path(tmp_path, marked) == "/Shared/m.genie.json"


def test_the_ledger_round_trips_through_the_workspace(tmp_path: Path) -> None:
    workspace = Workspace()
    assert promotion.read_ledger(tmp_path, CONTEXT, DECLARED, workspace) == Ledger()
    ledger = Ledger().record([Entry.deployed(space(), REVISION, NOW)])
    promotion.write_ledger(tmp_path, CONTEXT, DECLARED, ledger, workspace)
    assert promotion.read_ledger(tmp_path, CONTEXT, DECLARED, workspace) == ledger
    assert workspace.calls[-1][-2:] == ["-p", "p"]


def test_an_unreadable_or_foreign_ledger_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read the Genie ledger"):
        promotion.read_ledger(tmp_path, CONTEXT, DECLARED, Workspace(fail="export"))
    path = promotion.ledger_path(tmp_path, DECLARED)
    with pytest.raises(ConfigError, match="is not a bricksmith ledger"):
        promotion.read_ledger(tmp_path, CONTEXT, DECLARED, Workspace({path: '{"revision": "x"}'}))


def test_a_failed_ledger_write_says_the_change_is_live(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="the Genie change is live but the ledger"):
        promotion.write_ledger(tmp_path, CONTEXT, DECLARED, Ledger(), Workspace(fail="import"))


def test_an_absent_ledger_is_empty_with_the_live_cli_message(tmp_path: Path) -> None:
    # The Databricks CLI reports a missing workspace file this way, with no error code.
    def absent(args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG001
        return deploy.CliResult(1, "", "Error: Path (/Shared/m.genie.json) doesn't exist.")

    assert promotion.read_ledger(tmp_path, CONTEXT, DECLARED, absent) == Ledger()
