"""The Genie rehearsal space: plan, adoption by title, benchmark and comparison with the published space (fake port)."""
# ruff: noqa: ARG002 - the fake keeps the real signatures

from __future__ import annotations

import json
import textwrap
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_rehearsal as rehearsal
from bricksmith.dab.genie import Benchmark, GenieSpaceSpec, benchmark_id_keys, benchmark_keys
from bricksmith.dab.genie_quality import Answer, EvalResult, EvalRun, RemoteSpace
from bricksmith.dab.genie_rehearsal import SdkRehearsal
from bricksmith.dab.model import GenieSpaceResource
from bricksmith.errors import ConfigError, UsageError

SPACE = GenieSpaceResource(key="sales", title="Sales", warehouse_id="w", serialized_space='{"version":2}')
NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakePort:
    """Spaces by id with scripted benchmark verdicts; records every write."""

    def __init__(self, verdicts: dict[str, list[tuple[str, str]]], remote: list[tuple[str, str]] | None = None) -> None:
        self.verdicts = verdicts
        self.remote = remote or []
        self.calls: list[tuple[str, str]] = []
        self.runs = 0
        self.run_space: dict[str, str] = {}
        self.ids: dict[str, dict[str, str]] | None = {}

    def current_user(self) -> str:
        return "me"

    def spaces(self) -> list[RemoteSpace]:
        return [RemoteSpace(*item) for item in self.remote]

    def ask(self, space_id: str, question: str) -> Answer:
        return Answer("COMPLETED")

    def executed_as(self, statement_id: str) -> str | None:
        return None

    def start_eval(self, space_id: str) -> str:
        self.runs += 1
        run = f"run{self.runs}"
        self.run_space[run] = space_id
        return run

    def eval_run(self, space_id: str, run_id: str) -> EvalRun:
        return EvalRun(run_id, "DONE")

    def eval_results(self, space_id: str, run_id: str) -> list[EvalResult]:
        return [EvalResult(*item) for item in self.verdicts[space_id]]

    def create(self, space: GenieSpaceResource, title: str, warehouse_id: str) -> str:
        self.calls.append(("create", title))
        return "r-new"

    def update(self, space_id: str, space: GenieSpaceResource, title: str, warehouse_id: str) -> None:
        self.calls.append(("update", space_id))

    def trash(self, space_id: str) -> None:
        self.calls.append(("trash", space_id))

    def benchmark_ids(self, space_id: str) -> dict[str, str]:
        if self.ids is None:
            msg = "needs CAN EDIT"
            raise PermissionError(msg)
        return self.ids.get(space_id, {})


def test_title_is_sanitized_and_empty_labels_are_refused() -> None:
    assert rehearsal.rehearsal_title("Sales", "feat/my branch") == "Sales [rehearsal: feat-my-branch]"
    assert len(rehearsal.sanitize_label("x" * 100)) == rehearsal.MAX_LABEL
    with pytest.raises(UsageError, match="no usable"):
        rehearsal.sanitize_label("///")


def test_plan_creates_adopts_and_flags_ambiguity() -> None:
    created = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales")])
    assert (created.action, created.rehearsal_id, created.published_id, created.ready) == ("create", "", "p", True)
    adopted = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales"), ("r", "Sales [rehearsal: dev]")])
    assert (adopted.action, adopted.rehearsal_id) == ("adopt", "r")
    assert "would adopt" in adopted.to_text()
    ambiguous = rehearsal.plan_rehearsal(SPACE, "dev", [("p1", "Sales"), ("p2", "Sales")])
    assert not ambiguous.ready
    assert "2 spaces are titled 'Sales'" in ambiguous.problems[0]
    assert rehearsal.plan_rehearsal(SPACE, "dev", []).published_id == ""


def test_candidate_that_regresses_is_reported_and_the_rehearsal_is_trashed(tmp_path: Path) -> None:
    port = FakePort({"p": [("a", "GOOD"), ("b", "GOOD")], "r-new": [("a", "GOOD"), ("b", "BAD")]})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales")])
    report = rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", now=lambda: NOW)
    assert not report.ok
    assert [(c.question, c.before, c.after) for c in report.comparison.regressions] == [("b", "pass", "fail")]
    assert port.calls == [("create", "Sales [rehearsal: dev]"), ("trash", "r-new")]
    assert report.trashed
    assert report.to_dict()["regressions"] == 1
    assert "FAIL regression 'b': published pass -> candidate fail" in report.to_text()
    assert (tmp_path / "candidate").is_dir()
    assert (tmp_path / "published").is_dir()
    assert all(space_id != "p" for _, space_id in port.calls)  # the published space is never written


def test_adopted_rehearsal_is_updated_and_kept_on_request(tmp_path: Path) -> None:
    port = FakePort({"p": [("a", "GOOD")], "r": [("a", "GOOD"), ("new", "BAD")]})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales"), ("r", "Sales [rehearsal: dev]")])
    report = rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", keep=True, now=lambda: NOW)
    assert report.ok  # a new failing question is not a regression of a published pass
    assert port.calls == [("update", "r")]
    assert not report.trashed
    assert "(kept)" in report.to_text()
    assert sorted(port.run_space.values()) == ["p", "r"]


def test_stable_keys_compare_a_reworded_question(tmp_path: Path) -> None:
    port = FakePort({"p": [("old wording", "GOOD")], "r-new": [("new wording", "BAD")]})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales")])
    keys = {"old wording": "orders", "new wording": "orders"}
    report = rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", keys=keys, now=lambda: NOW)
    assert [c.question for c in report.comparison.regressions] == ["orders"]


def test_published_run_is_keyed_by_its_own_benchmark_ids(tmp_path: Path) -> None:
    declared = GenieSpaceSpec(
        "sales", "Sales", "w", benchmarks=(Benchmark("Total revenue per month?", "SELECT 1", id="revenue"),)
    )
    rendered = next(iter(benchmark_id_keys(declared)))
    port = FakePort({"p": [("Total revenue per month?", "GOOD")], "r-new": [("revenue", "BAD")]})
    port.ids = {"p": {"Total revenue per month?": rendered}}
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales")])
    keys = benchmark_keys(declared)
    keys["revenue"] = "revenue"  # the candidate was reworded to "revenue"
    report = rehearsal.rehearse(
        port, SPACE, plan, tmp_path, warehouse_id="w", keys=keys, id_keys=benchmark_id_keys(declared), now=lambda: NOW
    )
    assert [(c.question, c.before, c.after) for c in report.comparison.regressions] == [("revenue", "pass", "fail")]
    assert report.comparison.unmatched == ()
    assert not report.ok


def test_unmatched_pair_is_a_finding_and_an_unreadable_body_falls_back_to_text(tmp_path: Path) -> None:
    port = FakePort({"p": [("old", "GOOD")], "r-new": [("new", "GOOD")]})
    port.ids = None
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales")])
    report = rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", id_keys={}, now=lambda: NOW)
    assert report.ok  # reported, not failed
    assert report.comparison.unmatched == ("new", "old")
    assert report.to_dict()["unmatched"] == ["new", "old"]
    assert "finding unmatched benchmark 'old'" in report.to_text()
    assert "could not be read" in report.notes[0]


def test_the_candidate_run_carries_the_fingerprint_of_the_rehearsed_body(tmp_path: Path) -> None:
    from bricksmith.dab.genie_promotion import fingerprint  # noqa: PLC0415 - the gate's own binding

    port = FakePort({"r-new": [("a", "GOOD")]})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [])
    rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", now=lambda: NOW)
    stored = json.loads(next((tmp_path / "candidate").glob("*.json")).read_text(encoding="utf-8"))
    assert stored["fingerprint"] == fingerprint(SPACE)


def test_both_runs_are_stamped_with_revision_and_target(tmp_path: Path) -> None:
    port = FakePort({"p": [("a", "GOOD")], "r-new": [("a", "GOOD")]})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p", "Sales")])
    rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", revision="abc", target="dev", now=lambda: NOW)
    for folder in ("candidate", "published"):
        stored = json.loads(next((tmp_path / folder).glob("*.json")).read_text(encoding="utf-8"))
        assert (stored["revision"], stored["target"], stored["mode"]) == ("abc", "dev", "chat")


def test_without_a_published_space_nothing_is_compared(tmp_path: Path) -> None:
    port = FakePort({"r-new": [("a", "BAD")]})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [])
    report = rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w", now=lambda: NOW)
    assert report.ok
    assert not report.comparison.baseline
    assert "nothing to compare with" in report.to_text()


def test_blocked_plan_calls_nothing(tmp_path: Path) -> None:
    port = FakePort({})
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [("p1", "Sales"), ("p2", "Sales")])
    report = rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w")
    assert not report.ok
    assert port.calls == []
    assert port.runs == 0


def test_rehearsal_is_trashed_even_when_the_benchmark_raises(tmp_path: Path) -> None:
    port = FakePort({})  # no verdicts for the rehearsal space: eval_results raises KeyError
    plan = rehearsal.plan_rehearsal(SPACE, "dev", [])
    with pytest.raises(KeyError):
        rehearsal.rehearse(port, SPACE, plan, tmp_path, warehouse_id="w")
    assert port.calls[-1] == ("trash", "r-new")


class Genie:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def create_space(self, *args: object, **kwargs: object) -> object:
        self.calls.append(("create", args, kwargs))
        return SimpleNamespace(space_id="new1")

    def update_space(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("update", args, kwargs))

    def trash_space(self, *args: object) -> None:
        self.calls.append(("trash", args, {}))


def test_sdk_adapter_reads_benchmark_ids_from_the_serialized_body() -> None:
    body = json.dumps(
        {"benchmarks": {"questions": [{"id": "i1", "question": ["a\n", "b"]}, {"id": "", "question": ["x"]}]}}
    )
    asked: list[object] = []

    def get_space(_space_id: str, **kwargs: object) -> object:
        asked.append(kwargs)
        return SimpleNamespace(serialized_space=body)

    adapter = SdkRehearsal(SimpleNamespace(genie=SimpleNamespace(get_space=get_space)))
    assert adapter.benchmark_ids("p") == {"a\nb": "i1"}
    assert asked == [{"include_serialized_space": True}]


def test_sdk_adapter_maps_the_three_writes() -> None:
    genie = Genie()
    port = SdkRehearsal(SimpleNamespace(genie=genie))
    full = GenieSpaceResource(
        key="k", title="T", warehouse_id="w", serialized_space="{}", description="d", parent_path="/Shared/x"
    )
    assert port.create(full, "T [rehearsal: a]", "wh") == "new1"
    port.update("s9", SPACE, "T [rehearsal: a]", "wh")
    port.trash("s9")
    assert genie.calls[0] == (
        "create",
        ("wh",),
        {"serialized_space": "{}", "title": "T [rehearsal: a]", "description": "d", "parent_path": "/Shared/x"},
    )
    assert genie.calls[1][1] == ("s9",)
    assert genie.calls[1][2]["warehouse_id"] == "wh"
    assert genie.calls[2] == ("trash", ("s9",), {})


def test_connect_needs_an_explicit_profile_or_host() -> None:
    with pytest.raises(ConfigError, match="explicit Databricks profile or workspace host"):
        rehearsal.connect(SimpleNamespace(profile=None, host=None))  # type: ignore[arg-type]


# -- the command -----------------------------------------------------------------------------------------------------

TASK = """
    from bricksmith.tasks import Task
    class Orders(Task):
        outputs = "orders"
        def run(self, ctx): ...
"""
DECLARATION = """
    from bricksmith.dab.genie import Benchmark, GenieSpaceSpec, TableSource

    SALES = GenieSpaceSpec(
        key="sales",
        title="Sales",
        warehouse_id=WAREHOUSE,
        sources=(TableSource(identifier="c.s.orders"),),
        benchmarks=(Benchmark("Order count", "SELECT COUNT(*) FROM c.s.orders", id="orders"),),
    )
"""


def project(root: Path, warehouse: str = '"w1"') -> Path:
    files = {"catalogs/main/sales/orders.py": TASK, "genie/sales.py": DECLARATION.replace("WAREHOUSE", warehouse)}
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/sales.py"]\n'
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return root


def command(*args: str) -> int:
    return main(["--env", "free", "--profile", "p", "bundle", "genie-rehearse", *args])


def test_cli_preview_calls_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(context: object) -> None:
        raise AssertionError(context)

    monkeypatch.setattr(rehearsal, "connect", refuse)
    assert command("--project", str(project(tmp_path)), "--space", "sales", "--label", "feat/x", "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "applied": False,
        "benchmarks": ["orders"],
        "space": "sales",
        "title": "Sales [rehearsal: feat-x]",
    }


def test_cli_apply_reports_a_regression_with_exit_4_and_trashes_the_rehearsal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = FakePort(
        {"p": [("Order count", "GOOD")], "r-new": [("Order count", "BAD")]},
        remote=[("p", "Sales")],
    )
    monkeypatch.setattr(rehearsal, "connect", lambda _context: port)
    args = ("--project", str(project(tmp_path)), "--space", "sales", "--apply", "--json")
    assert command(*args) == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["regressions"] == 1
    assert payload["changes"][0]["question"] == "orders"  # the stable id, not the wording
    assert port.calls == [("create", "Sales [rehearsal: local]"), ("trash", "r-new")]
    candidate = tmp_path / ".bricksmith" / "genie" / "sales" / "rehearsal" / "candidate"
    assert json.loads(next(candidate.glob("*.json")).read_text(encoding="utf-8"))["revision"] == ""
    assert command(*args, "--revision", "abc", "--target", "pr") == 4
    stamps = {(data["revision"], data["target"]) for data in map(json.loads, map(Path.read_text, candidate.glob("*")))}
    assert ("abc", "pr") in stamps


def test_cli_refuses_a_variable_warehouse_unless_one_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = project(tmp_path, warehouse='"${var.warehouse_id}"')
    port = FakePort({"r-new": [("Order count", "GOOD")]})
    monkeypatch.setattr(rehearsal, "connect", lambda _context: port)
    assert command("--project", str(root), "--space", "sales") == 2
    assert command("--project", str(root), "--space", "sales", "--warehouse-id", "w9", "--apply") == 0
    assert command("--project", str(root), "--space", "absent") == 2
