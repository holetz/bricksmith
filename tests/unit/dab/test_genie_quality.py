"""The Genie quality gate: sample questions, caller identity and benchmark regressions, with a fake Genie client."""
# ruff: noqa: ARG002, S106 - fakes keep the real signatures; page tokens are not secrets

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_quality as quality
from bricksmith.dab.genie import GenieSpaceSpec
from bricksmith.dab.genie_quality import Answer, EvalResult, EvalRun, RemoteSpace, SdkGenieQuality
from bricksmith.errors import ConfigError, UsageError, ValidationError

if TYPE_CHECKING:
    from pathlib import Path

ME = "asker@example.test"


class FakePort:
    """A scripted Genie: answers per question, identities per statement and a queue of eval-run states."""

    def __init__(
        self,
        answers: dict[str, Answer] | None = None,
        identities: dict[str, list[str | None]] | None = None,
        runs: list[str] | None = None,
        results: list[tuple[str, str]] | list[EvalResult] | None = None,
    ) -> None:
        self.answers = answers or {}
        self.identities = identities or {}
        self.runs = runs or ["DONE"]
        self.results = results or []
        self.listed = [RemoteSpace("s1", "Sales"), RemoteSpace("s2", "Other")]
        self.asked: list[tuple[str, str]] = []
        self.started = 0

    def current_user(self) -> str:
        return ME

    def spaces(self) -> list[RemoteSpace]:
        return self.listed

    def ask(self, space_id: str, question: str) -> Answer:
        self.asked.append((space_id, question))
        answer = self.answers[question]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def executed_as(self, statement_id: str) -> str | None:
        queue = self.identities.get(statement_id, [None])
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def start_eval(self, space_id: str) -> str:
        self.started += 1
        return f"run{self.started}"

    def eval_run(self, space_id: str, run_id: str) -> EvalRun:
        return EvalRun(run_id, self.runs.pop(0) if len(self.runs) > 1 else self.runs[0])

    def eval_results(self, space_id: str, run_id: str) -> list[EvalResult]:
        return [item if isinstance(item, EvalResult) else EvalResult(*item) for item in self.results]


def ok(statement: str) -> Answer:
    return Answer("COMPLETED", statement, "SUCCEEDED")


def no_sleep(_seconds: float) -> None:
    return None


# -- sample questions ------------------------------------------------------------------------------------------------


def test_samples_pass_only_when_sql_ran_as_the_caller() -> None:
    port = FakePort(
        answers={
            "good": ok("st1"),
            "failed message": Answer("FAILED", error="warehouse stopped"),
            "text only": Answer("COMPLETED"),
            "bad statement": Answer("COMPLETED", "st2", "FAILED"),
            "other user": ok("st3"),
            "lagging": ok("st4"),
            "missing": ok("st5"),
            "boom": RuntimeError("network"),  # type: ignore[dict-item]
        },
        identities={"st1": [ME.upper()], "st3": ["service@example.test"], "st4": [None, None, ME], "st5": [None]},
    )
    results = {r.question: r for r in quality.check_samples(port, "s1", list(port.answers), sleep=no_sleep)}
    assert results["good"].ok
    assert results["lagging"].ok
    assert results["lagging"].executed_as == ME
    assert "FAILED: warehouse stopped" in results["failed message"].reason
    assert "no SQL was executed" in results["text only"].reason
    assert results["bad statement"].reason == "statement FAILED"
    assert "ran as service@example.test" in results["other user"].reason
    assert results["missing"].reason.startswith("identity-unverified")
    assert "RuntimeError: network" in results["boom"].reason
    assert [r.question for r in results.values() if r.ok] == ["good", "lagging"]


def test_identity_lookup_is_bounded() -> None:
    port = FakePort(answers={"q": ok("st")}, identities={"st": [None]})
    slept: list[float] = []
    result = quality.check_sample(port, "s1", "q", ME, attempts=3, sleep=slept.append)
    assert not result.ok
    assert slept == [quality.IDENTITY_PAUSE] * 2


# -- space resolution ------------------------------------------------------------------------------------------------


def spec(**overrides: Any) -> GenieSpaceSpec:  # noqa: ANN401
    values: dict[str, Any] = {"key": "sales", "title": "Sales", "warehouse_id": "w", "sample_questions": ("q",)}
    return GenieSpaceSpec(**(values | overrides))


def test_resolve_space_by_id_or_unique_title() -> None:
    port = FakePort()
    assert quality.resolve_space(port, spec(), "given") == "given"
    assert quality.resolve_space(port, spec(), None) == "s1"
    with pytest.raises(UsageError, match="no deployed space"):
        quality.resolve_space(port, spec(title="Absent"), None)
    port.listed.append(RemoteSpace("s3", "Sales"))
    with pytest.raises(UsageError, match="2 deployed spaces"):
        quality.resolve_space(port, spec(), None)


def test_find_spec_names_the_declared_keys() -> None:
    assert quality.find_spec([spec()], "sales").key == "sales"
    with pytest.raises(UsageError, match=r"declared: sales"):
        quality.find_spec([spec()], "other")


# -- benchmarks ------------------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def bench(port: FakePort, history: Path, when: datetime, timeout: float = 60.0) -> quality.BenchmarkResult:
    clock = Clock()
    return quality.run_benchmark(
        port, ("sales", "s1"), history, timeout=timeout, clock=clock, sleep=clock.sleep, now=lambda: when
    )


def test_benchmark_stores_runs_and_fails_only_on_pass_to_fail(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    first = bench(
        FakePort(
            runs=["RUNNING", "DONE"],
            results=[("a", "GOOD"), ("b", "GOOD"), ("c", "BAD"), ("d", "GOOD"), ("gone", "GOOD")],
        ),
        tmp_path,
        start,
    )
    assert first.ok
    assert first.previous == ""
    assert first.changes == ()
    stored = json.loads((tmp_path / "20260101T000000Z-run1.json").read_text(encoding="utf-8"))
    assert stored["verdicts"] == {"a": "pass", "b": "pass", "c": "fail", "d": "pass", "gone": "pass"}

    second = bench(
        FakePort(results=[("a", "GOOD"), ("b", "BAD"), ("c", "GOOD"), ("d", "NEEDS_REVIEW"), ("new", "BAD")]),
        tmp_path,
        start + timedelta(hours=1),
    )
    assert not second.ok
    assert second.previous.endswith("20260101T000000Z-run1.json")
    changes = {c.question: (c.before, c.after, c.regression) for c in second.changes}
    assert changes == {
        "b": ("pass", "fail", True),
        "c": ("fail", "pass", False),
        "d": ("pass", "review", False),
        "gone": ("pass", "", False),
        "new": ("", "fail", False),
    }
    assert second.to_dict()["regressions"] == 1
    assert second.to_dict()["counts"] == {"fail": 2, "pass": 2, "review": 1}


def test_benchmark_verdicts_are_keyed_by_the_stable_id(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    clock = Clock()

    def run(results: list[tuple[str, str]], keys: dict[str, str], when: datetime) -> quality.BenchmarkResult:
        return quality.run_benchmark(
            FakePort(results=results), ("sales", "s1"), tmp_path,
            keys=keys, clock=clock, sleep=clock.sleep, now=lambda: when,
        )  # fmt: skip

    run([("old wording", "GOOD"), ("plain", "GOOD")], {"old wording": "orders"}, start)
    second = run([("new wording", "BAD"), ("plain", "GOOD")], {"new wording": "orders"}, start + timedelta(hours=1))
    assert [(c.question, c.before, c.after) for c in second.changes] == [("orders", "pass", "fail")]
    assert len(second.regressions) == 1


def test_benchmark_compares_with_the_latest_run(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    bench(FakePort(results=[("a", "GOOD")]), tmp_path, start)
    bench(FakePort(results=[("a", "BAD")]), tmp_path, start + timedelta(days=1))
    third = bench(FakePort(results=[("a", "BAD")]), tmp_path, start + timedelta(days=2))
    assert third.ok
    assert third.previous.endswith("20260102T000000Z-run1.json")


def test_benchmark_that_does_not_finish_fails_and_is_not_compared(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    bench(FakePort(results=[("a", "GOOD")]), tmp_path, start)
    timed_out = bench(FakePort(runs=["RUNNING"]), tmp_path, start + timedelta(days=1), timeout=25)
    assert not timed_out.ok
    assert "still RUNNING after 25 s" in timed_out.error
    assert timed_out.changes == ()
    failed = bench(FakePort(runs=["EVALUATION_FAILED"]), tmp_path, start + timedelta(days=2))
    assert failed.error == "the evaluation ended EVALUATION_FAILED"
    assert len(list(tmp_path.glob("*.json"))) == 3
    after = bench(FakePort(results=[("a", "BAD")]), tmp_path, start + timedelta(days=3))
    assert after.previous.endswith("20260101T000000Z-run1.json")
    assert [c.question for c in after.regressions] == ["a"]


def test_benchmark_stores_details_revision_target_and_mode(tmp_path: Path) -> None:
    results = [
        EvalResult("a", "GOOD", sql="SELECT 1"),
        EvalResult("b", "BAD", reasons=("RESULT_MISSING_ROWS",), sql="SELECT 2", manual=True),
        EvalResult("c", "NEEDS_REVIEW"),
        EvalResult("d", "", status="EVALUATION_FAILED"),
    ]
    clock = Clock()
    result = quality.run_benchmark(
        FakePort(results=results), ("sales", "s1"), tmp_path, revision="abc123", target="prod",
        clock=clock, sleep=clock.sleep, now=lambda: datetime(2026, 1, 1, tzinfo=UTC),
    )  # fmt: skip
    stored = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert (stored["revision"], stored["target"], stored["mode"]) == ("abc123", "prod", "chat")
    assert stored["verdicts"] == {"a": "pass", "b": "fail", "c": "review", "d": "fail"}
    assert stored["results"]["b"] == {
        "assessment": "BAD", "manual": True, "question": "b", "reasons": ["RESULT_MISSING_ROWS"], "sql": "SELECT 2",
        "status": "DONE", "verdict": "fail",
    }  # fmt: skip
    assert stored["results"]["d"]["status"] == "EVALUATION_FAILED"
    assert result.needs_review == ("c",)
    assert result.to_dict()["counts"] == {"fail": 2, "pass": 1, "review": 1}
    assert result.to_dict()["needs_review"] == ["c"]
    report = quality.Report("sales", "s1", benchmark=result)
    assert "review 'c': NEEDS_REVIEW, not counted as a pass" in report.to_text()


def test_review_is_never_a_pass_and_a_failed_question_regresses(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    bench(FakePort(results=[("a", "GOOD"), ("b", "GOOD")]), tmp_path, start)
    second = bench(
        FakePort(results=[EvalResult("a", "NEEDS_REVIEW"), EvalResult("b", "GOOD", status="EVALUATION_FAILED")]),
        tmp_path,
        start + timedelta(hours=1),
    )
    assert [c.question for c in second.regressions] == ["b"]
    assert second.to_dict()["counts"]["pass"] == 0
    assert not second.ok


def test_report_text_and_json() -> None:
    report = quality.Report("sales", "s1", samples=[quality.SampleResult("q", ok=False, reason="statement FAILED")])
    assert not report.ok
    assert "FAIL sample 'q': statement FAILED" in report.to_text()
    assert report.to_dict()["benchmark"] is None
    passing = quality.Report("sales", "s1", samples=[quality.SampleResult("q", ok=True, reason="executed as caller")])
    assert passing.ok
    assert passing.to_text().endswith("ok")


# -- the SDK adapter -------------------------------------------------------------------------------------------------


class FakeGenie:
    def __init__(self) -> None:
        self.message = SimpleNamespace(
            status=SimpleNamespace(value="COMPLETED"),
            conversation_id="c1",
            message_id="m1",
            error=None,
            attachments=[
                SimpleNamespace(attachment_id="t0", query=None),
                SimpleNamespace(attachment_id="t1", query=SimpleNamespace(statement_id="st1")),
            ],
        )
        self.calls: list[tuple[Any, ...]] = []

    def list_spaces(self, page_token: str | None = None) -> Any:  # noqa: ANN401
        if page_token is None:
            return SimpleNamespace(spaces=[SimpleNamespace(space_id="s1", title="Sales")], next_page_token="p2")
        return SimpleNamespace(spaces=[SimpleNamespace(space_id="s2", title="Other")], next_page_token=None)

    def start_conversation_and_wait(self, space_id: str, content: str) -> Any:  # noqa: ANN401
        self.calls.append(("ask", space_id, content))
        return self.message

    def get_message_attachment_query_result(self, *args: str) -> Any:  # noqa: ANN401
        self.calls.append(("result", *args))
        return SimpleNamespace(
            statement_response=SimpleNamespace(status=SimpleNamespace(state=SimpleNamespace(value="SUCCEEDED")))
        )

    def genie_create_eval_run(self, space_id: str) -> Any:  # noqa: ANN401
        return SimpleNamespace(eval_run_id="e1")

    def genie_get_eval_run(self, space_id: str, run_id: str) -> Any:  # noqa: ANN401
        return SimpleNamespace(eval_run_status=SimpleNamespace(value="DONE"))

    def genie_list_eval_results(self, space_id: str, run_id: str, page_token: str | None = None) -> Any:  # noqa: ANN401
        if page_token is None:
            return SimpleNamespace(
                eval_results=[
                    SimpleNamespace(result_id="r1", question="a"),
                    SimpleNamespace(result_id="r2", question="b"),
                ],
                next_page_token="n",
            )
        return SimpleNamespace(eval_results=[SimpleNamespace(result_id="r3", question="c")], next_page_token=None)

    def genie_get_eval_result_details(self, space_id: str, run_id: str, result_id: str) -> Any:  # noqa: ANN401
        sql = SimpleNamespace(response="SELECT 1", response_type=SimpleNamespace(value="SQL"))
        text = SimpleNamespace(response="One.", response_type=SimpleNamespace(value="TEXT"))
        return {
            "r1": SimpleNamespace(
                assessment=SimpleNamespace(value="GOOD"), manual_assessment=False, actual_response=[text, sql]
            ),
            "r2": SimpleNamespace(
                assessment=SimpleNamespace(value="BAD"),
                manual_assessment=True,
                assessment_reasons=[SimpleNamespace(value="EMPTY_RESULT"), SimpleNamespace(value="LLM_JUDGE_OTHER")],
            ),
            "r3": SimpleNamespace(
                assessment=None, manual_assessment=None, eval_run_status=SimpleNamespace(value="EVALUATION_FAILED")
            ),
        }[result_id]


class FakeHistory:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows
        self.filters: list[Any] = []

    def list(self, filter_by: Any) -> Any:  # noqa: ANN401
        self.filters.append(filter_by)
        return SimpleNamespace(res=self.rows)


def adapter(rows: list[Any]) -> tuple[SdkGenieQuality, FakeGenie, FakeHistory]:
    genie, history = FakeGenie(), FakeHistory(rows)
    client = SimpleNamespace(
        genie=genie, query_history=history, current_user=SimpleNamespace(me=lambda: SimpleNamespace(user_name=ME))
    )
    return SdkGenieQuality(client, query_filter=lambda statement: {"statement_ids": [statement]}), genie, history


def test_sdk_adapter_maps_the_workspace_client() -> None:
    rows = [
        SimpleNamespace(query_id="other", executed_as_user_name="x"),
        SimpleNamespace(query_id="st1", executed_as_user_name=None, user_name=ME),
    ]
    port, genie, history = adapter(rows)
    assert port.current_user() == ME
    assert [s.id for s in port.spaces()] == ["s1", "s2"]
    assert port.ask("s1", "how many?") == Answer("COMPLETED", "st1", "SUCCEEDED")
    assert ("result", "s1", "c1", "m1", "t1") in genie.calls
    assert port.executed_as("st1") == ME
    assert history.filters == [{"statement_ids": ["st1"]}]
    assert port.executed_as("absent") is None
    assert port.start_eval("s1") == "e1"
    assert port.eval_run("s1", "e1") == EvalRun("e1", "DONE")
    assert port.eval_results("s1", "e1") == [
        EvalResult("a", "GOOD", sql="SELECT 1"),
        EvalResult("b", "BAD", reasons=("EMPTY_RESULT", "LLM_JUDGE_OTHER"), manual=True),
        EvalResult("c", "", status="EVALUATION_FAILED"),
    ]


def test_sdk_adapter_reports_a_failed_message_without_a_query() -> None:
    port, genie, _ = adapter([])
    genie.message = SimpleNamespace(
        status=SimpleNamespace(value="FAILED"), error=SimpleNamespace(error="no warehouse"), attachments=None
    )
    assert port.ask("s1", "q") == Answer("FAILED", error="no warehouse")


def test_connect_needs_an_explicit_profile_or_host(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigError, match="explicit Databricks profile or workspace host"):
        quality.connect(SimpleNamespace(profile=None, host=None))  # type: ignore[arg-type]

    class FakeClients:
        def __init__(self, context: object) -> None:
            self.context = context

        def workspace(self) -> object:
            return "client"

    monkeypatch.setattr("bricksmith.clients.Clients", FakeClients)
    port = quality.connect(SimpleNamespace(profile=None, host="https://ci.example.test"))  # type: ignore[arg-type]
    assert isinstance(port, SdkGenieQuality)
    assert port.client == "client"


# -- the command -----------------------------------------------------------------------------------------------------

DECLARATION = """
from bricksmith.dab.genie import Benchmark, GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales",
    warehouse_id="w",
    sources=(TableSource(identifier="c.s.orders"),),
    sample_questions=("How many orders?",),
    benchmarks=(Benchmark("Order count", "SELECT COUNT(*) FROM c.s.orders"),),
)
EMPTY = GenieSpaceSpec(key="empty", title="Empty", warehouse_id="w", sources=(TableSource(identifier="c.s.t"),))
"""


def project(tmp_path: Path, declaration: str = DECLARATION) -> Path:
    (tmp_path / "genie").mkdir()
    (tmp_path / "genie" / "spaces.py").write_text(declaration, encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text('[bundle]\ngenie_spaces = ["genie/spaces.py"]\n', encoding="utf-8")
    return tmp_path


def run(monkeypatch: pytest.MonkeyPatch, port: FakePort, *args: str) -> int:
    monkeypatch.setattr(quality, "connect", lambda _context: port)
    monkeypatch.setattr(quality.time, "sleep", no_sleep)
    return main(["--env", "free", "--profile", "p", "bundle", "genie-test", *args])


def test_cli_runs_samples_and_benchmark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    port = FakePort(
        answers={"How many orders?": ok("st1")}, identities={"st1": [ME]}, results=[("Order count", "GOOD")]
    )
    assert run(monkeypatch, port, "--project", str(root), "--space", "sales", "--benchmark") == 0
    out = capsys.readouterr().out
    assert "genie space sales (s1)" in out
    assert "no previous run to compare with" in out
    assert len(list((root / ".bricksmith" / "genie" / "sales").glob("*.json"))) == 1

    port = FakePort(answers={"How many orders?": ok("st1")}, identities={"st1": [ME]}, results=[("Order count", "BAD")])
    history = tmp_path / "hist"
    history.mkdir()
    (history / "20000101T000000Z-old.json").write_text(json.dumps({"verdicts": {"Order count": "pass"}}), "utf-8")
    args = ["--project", str(root), "--space", "sales", "--space-id", "x", "--benchmark", "--history", str(history)]
    assert run(monkeypatch, port, "--json", *args) == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["space_id"] == "x"
    assert payload["samples"][0]["ok"] is True
    assert payload["benchmark"]["regressions"] == 1
    assert port.asked == [("x", "How many orders?")]


def test_cli_stamps_the_stored_run_with_revision_and_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = project(tmp_path)
    port = FakePort(
        answers={"How many orders?": ok("st1")}, identities={"st1": [ME]}, results=[("Order count", "GOOD")]
    )
    args = ["--project", str(root), "--space", "sales", "--benchmark", "--revision", "r1", "--target", "prod"]
    assert run(monkeypatch, port, *args) == 0
    stored = json.loads(next((root / ".bricksmith" / "genie" / "sales").glob("*.json")).read_text(encoding="utf-8"))
    assert (stored["revision"], stored["target"]) == ("r1", "prod")
    assert (
        run(
            monkeypatch,
            port,
            "--project",
            str(root),
            "--space",
            "sales",
            "--benchmark",
            "--history",
            str(tmp_path / "h2"),
        )
        == 0
    )
    stored = json.loads(next((tmp_path / "h2").glob("*.json")).read_text(encoding="utf-8"))
    assert stored["revision"] == ""  # the project is not a git checkout


def test_cli_fails_a_sample_and_refuses_bad_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    port = FakePort(answers={"How many orders?": Answer("COMPLETED")})
    assert run(monkeypatch, port, "--json", "--project", str(root), "--space", "sales") == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["samples"][0]["reason"].startswith("no SQL was executed")
    assert run(monkeypatch, port, "--project", str(root), "--space", "empty") == 2
    assert run(monkeypatch, port, "--project", str(root), "--space", "absent") == 2


def test_load_space_reports_declaration_errors(tmp_path: Path) -> None:
    root = project(tmp_path, "raise RuntimeError('broken')\n")
    with pytest.raises(ValidationError, match="broken"):
        quality.load_space(root, "sales")
