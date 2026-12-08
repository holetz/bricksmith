# ruff: noqa: PT018
"""The Genie agent lifecycle on the selected workspace: declare, check, deploy, rehearse, promote, roll back, sustain.

The shipped commands are the system under test: ``bundle validate``, ``genie-check``, ``genie-grants``,
``genie-preflight``, ``genie-import``, ``genie-test``, ``genie-rehearse``, ``genie-rollback``, ``genie-doctor``,
``genie-propose`` and ``genie-retire``, ``monitor genie`` and ``monitor genie-cost`` run in-process through
``bricksmith.cli.main`` on the explicit free context; the usage collectors and the chat and Agent mode client run
against the real workspace; the Databricks CLI runs as a subprocess with the selected profile passed explicitly.

The project is synthetic and written at test time (a git repository whose remote is a local bare repository), over the
built-in sample table. Every space title carries the run's unique label, so cleanup finds exactly what the run created:
spaces, bundle deployments, the target's marker and ledger files and the bundle's workspace folder. The module-scoped
fixture trashes and deletes them on every exit path and fails the run when anything is left. Preview comes first and
``--apply`` second for every command that changes the workspace. No host, profile, identity or id is written anywhere:
each scenario reports a redacted ``PROOF`` line on stderr (run with ``-s``).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.clients import Clients
from bricksmith.env import auth_settings
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from tests.fixtures.remote import dotenv_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from bricksmith.context import ExecutionContext

ROOT = Path(__file__).resolve().parents[2]
VENV = ROOT / ".venv"
TIMEOUT = 1500
SAMPLE = "samples.nyctaxi.trips"
MARKER_DIR = "/Shared/.bricksmith"
VISIBLE_SECONDS = 90

DECLARATION = """
from bricksmith.dab.genie import Benchmark, ExampleSql, GenieSpaceSpec, SampleQuestion, TableSource
from bricksmith.dab.model import GeniePermission

LIFE = GenieSpaceSpec(
    key="life",
    title="{title}",
    warehouse_id="{warehouse}",
    sources=(TableSource(identifier="{sample}", description="NYC taxi trips"),),
    instructions=("{instruction}",),
    examples=(ExampleSql("How many trips?", "SELECT COUNT(*) FROM {sample}"),),
    sample_questions=(SampleQuestion("How many trips are there?"),),
    benchmarks=(Benchmark("Trip count", "SELECT COUNT(*) FROM {sample}", id="trip-count"),),
    permissions=(GeniePermission("CAN_MANAGE", user="{user}"),),
)
"""

PROJECT_TOML = """[bundle]
genie_spaces = ["genie/lifecycle.py"]

[targets.ci]

[targets.prod]
protected = true
origins = ["{user}"]
branch = "main"
marker = "{marker}"
genie_min_pass_rate = 0.5
"""

DATABRICKS_YML = """bundle:
  name: {bundle}
python:
  venv_path: {venv}
  resources:
    - "bricksmith.dab:load_resources"
targets:
  ci: {{}}
  prod:
    workspace:
      root_path: ~/.bundle/{bundle}/prod
"""

_HEX = re.compile(r"[0-9a-fA-F]{32}")


def proof(name: str, state: str, note: str = "") -> None:
    """Report one scenario's redacted state on stderr; the evidence page is written from these lines."""
    sys.stderr.write(f"PROOF {name}: {state}{' - ' + note if note else ''}\n")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=proof", "-c", "user.email=proof@example.test", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return done.stdout.strip()


@dataclass
class Lab:
    """One run's project, identity, names and the lazily built lifecycle states, plus the cleanup bookkeeping."""

    context: ExecutionContext
    clients: Clients
    root: Path
    origin: Path
    uid: str
    user: str
    warehouse: str
    shared_existed: bool
    capsys: pytest.CaptureFixture[str] | None = None
    ci_deployed: bool = False
    prod_deployed: bool = False
    retired: bool = False
    instruction: str = "Answer concisely."
    space_ids: dict[str, str] = field(default_factory=dict)
    asked: tuple[str, str, str] | None = None

    # -- names ------------------------------------------------------------------------------------------------------
    @property
    def title(self) -> str:
        return f"bsgenie {self.uid}"

    @property
    def bundle(self) -> str:
        return f"bsgenie_{self.uid}"

    @property
    def marker_dir(self) -> str:
        return f"{MARKER_DIR}/bsgenie-{self.uid}"

    @property
    def marker(self) -> str:
        return f"{self.marker_dir}/marker.json"

    @property
    def ledger(self) -> str:
        return f"{self.marker_dir}/marker.genie.json"

    # -- the synthetic project --------------------------------------------------------------------------------------
    def write_project(self) -> None:
        (self.root / "genie").mkdir(parents=True, exist_ok=True)
        (self.root / "bricksmith.toml").write_text(
            PROJECT_TOML.format(user=self.user, marker=self.marker), encoding="utf-8"
        )
        (self.root / "databricks.yml").write_text(
            DATABRICKS_YML.format(bundle=self.bundle, venv=VENV), encoding="utf-8"
        )
        (self.root / ".gitignore").write_text(".bricksmith/\n__pycache__/\n*.plan.json\n", encoding="utf-8")
        self.write_declaration()
        _git(self.root, "init", "-q", "-b", "main")
        _git(self.origin, "init", "-q", "--bare")
        _git(self.root, "remote", "add", "origin", str(self.origin))
        self.commit("initial declaration")

    def write_declaration(self) -> None:
        (self.root / "genie" / "lifecycle.py").write_text(
            DECLARATION.format(
                title=self.title,
                warehouse=self.warehouse,
                sample=SAMPLE,
                instruction=self.instruction,
                user=self.user,
            ),
            encoding="utf-8",
        )

    def commit(self, message: str) -> str:
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", message)
        _git(self.root, "push", "-q", "origin", "main")
        return _git(self.root, "rev-parse", "HEAD")

    # -- running the shipped commands -------------------------------------------------------------------------------
    def cli(self, *args: str, target: str = "ci", global_options: Sequence[str] = ()) -> tuple[int, Any]:
        """Run ``bricksmith --json <args>`` on the explicit free context; return the exit code and the payload."""
        assert self.capsys is not None
        self.capsys.readouterr()
        env_file = dotenv_path()
        head = ["--json", "--env", "free", *(["--env-file", str(env_file)] if env_file else [])]
        head += ["--profile", self.context.profile or "", "--target", target, *global_options]
        code = main([*head, *args])
        captured = self.capsys.readouterr()
        out = captured.out.strip() or captured.err.strip()
        return code, json.loads(out) if out.startswith(("{", "[")) else out

    def run_bundle(self, command: str, *args: str, target: str = "ci") -> tuple[int, Any]:
        return self.cli("bundle", command, *args, "--project", str(self.root), target=target)

    def databricks(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        """Run the Databricks CLI with the selected profile only; inherited ``DATABRICKS_*`` settings never reach it.

        ``bundle`` commands run in the project; any other command runs beside it, because the CLI reads the project's
        ``databricks.yml`` from the working directory and asks for a target there.
        """
        base = {k: v for k, v in os.environ.items() if not k.startswith(("DATABRICKS_", "BUNDLE_VAR_"))}
        env = {**base, **auth_settings(self.context)}
        env.pop("DATABRICKS_SERVERLESS_COMPUTE_ID", None)
        return subprocess.run(
            ["databricks", *args],
            cwd=cwd or (self.root if args[0] == "bundle" else self.root.parent),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT,
        )

    # -- the workspace ----------------------------------------------------------------------------------------------
    def spaces(self) -> list[Any]:
        """Every space the caller sees whose title carries this run's label (the listing can lag a deploy)."""
        found: list[Any] = []
        token: str | None = None
        while True:
            page = self.clients.workspace().genie.list_spaces(page_token=token)
            found += [s for s in page.spaces or [] if (s.title or "").startswith(self.title)]
            token = page.next_page_token
            if not token:
                return found

    def wait_for_space(self, title: str | None = None) -> str:
        """The id of the one space titled ``title`` once the listing shows it; the platform's list lags a deploy."""
        wanted = title or self.title
        deadline = time.monotonic() + VISIBLE_SECONDS
        while True:
            matches = [s for s in self.spaces() if s.title == wanted]
            if len(matches) == 1:
                return str(matches[0].space_id)
            assert time.monotonic() < deadline, f"{len(matches)} space(s) titled like the run, expected one"
            time.sleep(5)

    def trash_all(self) -> list[str]:
        trashed: list[str] = []
        genie = self.clients.workspace().genie
        for space in self.spaces():
            with contextlib.suppress(Exception):  # the final listing verifies what is left
                genie.trash_space(str(space.space_id))
                trashed.append(str(space.title))
        return trashed

    def ask_once(self) -> tuple[str, str, str]:
        """Ask the deployed agent one chat question; return its space id, conversation id and message id."""
        if self.asked is None:
            from bricksmith.genie.client import CallerIdentity, connect  # noqa: PLC0415 - heavy, loaded where used

            space = self.ensure_prod()
            answer = connect(CallerIdentity("user", "bsgenie-proof"), profile=self.context.profile).chat(
                space, "How many trips are there?"
            )
            assert answer.status == "COMPLETED", answer.status
            self.asked = (space, answer.conversation_id, answer.message_id)
        return self.asked

    # -- lazily built states ----------------------------------------------------------------------------------------
    def ensure_ci(self) -> str:
        """Deploy the declaration to the non-production target once; return the space id."""
        if not self.ci_deployed:
            code, payload = self.run_bundle("genie-preflight", "--apply")
            assert code == EXIT_OK, payload
            self.ci_deployed = True
        return self.wait_for_space()

    def destroy_target(self, target: str) -> subprocess.CompletedProcess[str]:
        return self.databricks("bundle", "destroy", "-t", target, "--auto-approve")

    def rehearse_prod(self) -> dict[str, Any]:
        """Rehearse the revision at ``HEAD`` for the protected target and return the payload."""
        code, payload = self.run_bundle("genie-rehearse", "--space", "life", "--apply", target="prod")
        assert code == EXIT_OK, payload
        assert payload["trashed"] is True
        return payload

    def ensure_prod(self) -> str:
        """Promote the declaration to the protected target through the gate once; return the space id."""
        if not self.prod_deployed:
            if self.ci_deployed:
                self.destroy_target("ci")  # one agent per title: the rehearsal and the inventory need it unambiguous
                self.ci_deployed = False
            self.rehearse_prod()
            code, payload = self.run_bundle("genie-preflight", "--apply", target="prod")
            assert code == EXIT_OK, payload
            self.prod_deployed = True
        return self.wait_for_space()

    def cleanup(self) -> list[str]:
        """Trash, destroy and delete everything this run created; return what is still there."""
        self.trash_all()
        for target in ("ci", "prod"):
            with contextlib.suppress(Exception):
                self.destroy_target(target)
        problems: list[str] = []
        for path in (self.marker_dir, f"/Workspace/Users/{self.user}/.bundle/{self.bundle}"):
            done = self.databricks("workspace", "delete", path, "--recursive")
            if done.returncode != 0 and not _gone(done):
                problems.append(f"delete refused: {done.stderr.strip()[-120:]}")
        if not self.shared_existed:
            listing = self.databricks("workspace", "list", MARKER_DIR, "--output", "json")
            if listing.returncode == 0 and not json.loads(listing.stdout or "[]"):
                self.databricks("workspace", "delete", MARKER_DIR, "--recursive")
        return [*problems, *self.leftovers()]

    def leftovers(self) -> list[str]:
        """What is still there; a CLI failure other than "does not exist" counts as left (fail closed)."""
        left = [f"space {s.title}" for s in self.spaces()]
        for path in (self.marker_dir, f"/Workspace/Users/{self.user}/.bundle/{self.bundle}"):
            done = self.databricks("workspace", "get-status", path, "--output", "json")
            if done.returncode == 0 or not _gone(done):
                left.append(f"workspace path ({'present' if done.returncode == 0 else done.stderr.strip()[-120:]})")
        return left


def _gone(done: subprocess.CompletedProcess[str]) -> bool:
    """Whether a Databricks CLI failure says the workspace path does not exist."""
    text = (done.stderr + done.stdout).casefold()
    return any(word in text for word in ("does not exist", "doesn't exist", "resource_does_not_exist", "not found"))


@pytest.fixture(scope="module")
def lab(remote_context: ExecutionContext, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Lab]:
    """The run's synthetic project and identity; teardown removes everything created and fails on leftovers."""
    clients = Clients(remote_context)
    workspace = clients.workspace()
    warehouses = [w.id for w in workspace.warehouses.list() if w.id]
    assert warehouses, "the free workspace has no SQL warehouse"
    base = tmp_path_factory.mktemp("genie_lifecycle")
    probe = subprocess.run(
        ["databricks", "workspace", "get-status", MARKER_DIR, "--output", "json"],
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("DATABRICKS_")},
            **auth_settings(remote_context),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    made = Lab(
        context=remote_context,
        clients=clients,
        root=base / "project",
        origin=base / "origin.git",
        uid=uuid.uuid4().hex[:8],
        user=str(workspace.current_user.me().user_name),
        warehouse=str(warehouses[0]),
        shared_existed=probe.returncode == 0,
    )
    made.root.mkdir()
    made.origin.mkdir()
    made.write_project()
    try:
        yield made
    finally:
        left = made.cleanup()
        proof("cleanup", "passed" if not left else "failed", "nothing left" if not left else "; ".join(left))
        if left:
            pytest.fail("cleanup incomplete: " + "; ".join(left), pytrace=False)


@pytest.fixture(autouse=True)
def _capsys_for_lab(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:  # pyright: ignore[reportUnusedFunction]
    lab.capsys = capsys


# -- 1. declare and check --------------------------------------------------------------------------


def test_declare_validate_and_check_offline(lab: Lab) -> None:
    code, payload = lab.run_bundle("validate")
    assert code == EXIT_OK and payload["counts"]["genie_spaces"] == 1, payload
    code, payload = lab.run_bundle("genie-check")
    assert code == EXIT_OK and payload["spaces"][0]["key"] == "life", payload
    codes = {finding["code"] for finding in payload["spaces"][0]["findings"]}
    assert "genie_check_benchmark_few" in codes  # the check is live: one benchmark is fewer than the guidance
    proof("declare/validate/check offline", "passed", f"{len(codes)} warning code(s), no error")


def test_check_explains_every_statement_on_the_warehouse(lab: Lab) -> None:
    code, payload = lab.run_bundle("genie-check", "--explain", "--warehouse-id", lab.warehouse)
    assert code == EXIT_OK, payload
    assert payload["explained"] >= 2  # the example and the benchmark both reach EXPLAIN
    proof("check --explain on the warehouse", "passed", f"{payload['explained']} statement(s) planned")


def test_grants_are_checked_against_the_declared_consumer(lab: Lab) -> None:
    code, payload = lab.run_bundle("genie-grants")
    assert code in (EXIT_OK, EXIT_VALIDATION), payload
    space = payload["spaces"][0]
    assert [p["identity"] for p in space["principals"]] == ["user"], space
    missing = [f["code"] for f in space["findings"]]
    proof(
        "grants check",
        "passed",
        f"exit {code}; missing: {', '.join(missing) or 'none'}; unchecked {len(space['unchecked'])}",
    )


# -- 2. deploy to the non-production target --------------------------------------------------------


def test_preflight_previews_then_deploys_to_the_non_production_target(lab: Lab) -> None:
    code, preview = lab.run_bundle("genie-preflight")
    assert code == EXIT_OK and preview["applied"] is False, preview
    created = {r["key"] for r in preview["plan"]["resources"] if r["action"] == "create"}
    assert "resources.genie_spaces.life" in created, preview["plan"]  # the space and its permissions are created
    assert lab.spaces() == []  # the preview created nothing
    space = lab.ensure_ci()
    assert space
    code, inventory = lab.run_bundle("genie-preflight", "--inventory")
    assert code == EXIT_OK and inventory["inventory"]["matched"] == {"life": space}, inventory
    proof(
        "preflight preview then apply, deploy to ci",
        "passed",
        "preview created nothing; inventory matched the deployed space",
    )


def test_import_reads_the_deployed_body_back_into_a_declaration(lab: Lab) -> None:
    space = lab.ensure_ci()
    code, payload = lab.run_bundle("genie-import", space, "--key", "imported", "--output", "genie/imported.py")
    assert code == EXIT_OK and payload["applied"] is False, payload
    source = payload["source"]
    assert lab.title in source and SAMPLE in source and "SELECT COUNT(*)" in source and "Answer concisely." in source
    assert not (lab.root / "genie" / "imported.py").exists()  # the preview wrote nothing
    proof("import round trip", "passed", "title, source table, example, benchmark and instruction came back")


def test_deployed_space_answers_its_samples_and_passes_its_benchmark(lab: Lab) -> None:
    lab.ensure_ci()
    code, payload = lab.run_bundle("genie-test", "--space", "life", "--benchmark")
    assert code == EXIT_OK and payload["ok"] is True, payload
    assert payload["benchmark"]["verdicts"] == {"trip-count": "pass"}
    assert all(sample["ok"] for sample in payload["samples"])
    proof("deployed space benchmark", "passed", "sample answered as the caller; benchmark graded GOOD")


# -- 3. rehearse, promote, roll back ---------------------------------------------------------------


def test_rehearsal_previews_then_benchmarks_and_trashes_its_space(lab: Lab) -> None:
    lab.ensure_ci()
    code, preview = lab.run_bundle("genie-rehearse", "--space", "life", "--label", "r1")
    assert code == EXIT_OK and "rehearsal" in json.dumps(preview), preview
    assert [s.title for s in lab.spaces()] == [lab.title]  # the preview created no rehearsal space
    code, payload = lab.run_bundle("genie-rehearse", "--space", "life", "--label", "r1", "--apply")
    assert code == EXIT_OK and payload["ok"] is True and payload["baseline"] is True, payload
    assert payload["regressions"] == 0 and payload["trashed"] is True
    assert [s.title for s in lab.spaces()] == [lab.title]  # the rehearsal space is gone
    proof(
        "rehearsal against the published space",
        "passed",
        "candidate and published compared, 0 regressions, space trashed",
    )


def test_promotion_is_refused_without_a_rehearsal_then_passes_with_one(lab: Lab) -> None:
    if lab.ci_deployed:
        lab.destroy_target("ci")
        lab.ci_deployed = False
    code, payload = lab.run_bundle("genie-preflight", "--apply", target="prod")
    assert code == EXIT_VALIDATION and payload["error"]["code"] == "genie_gate_refused", payload
    assert lab.spaces() == []  # a refused promotion deploys nothing
    first = lab.rehearse_prod()
    assert first["baseline"] is False  # nothing published under the protected target yet
    code, promoted = lab.run_bundle("genie-preflight", "--apply", target="prod")
    assert code == EXIT_OK and promoted["genie_gate"][0]["ok"] is True, promoted
    lab.prod_deployed = True
    code, status = lab.run_bundle("status", target="prod")
    assert code == EXIT_OK and status["marker"]["branch"] == "main", status
    proof(
        "promotion to the protected target",
        "passed",
        "refused without evidence, deployed after the rehearsal, marker recorded",
    )


def test_a_second_revision_is_promoted_and_rolled_back_from_the_ledger(lab: Lab) -> None:
    lab.ensure_prod()
    lab.instruction = "Answer concisely and name the unit."
    lab.write_declaration()
    lab.commit("second revision")
    again = lab.rehearse_prod()
    assert again["baseline"] is True and again["regressions"] == 0
    code, payload = lab.run_bundle("genie-preflight", "--apply", target="prod")
    assert code == EXIT_OK and payload["plan"]["resources"][0]["action"] == "update", payload
    code, preview = lab.run_bundle("genie-rollback", "--space", "life", target="prod")
    assert code == EXIT_OK and preview["applied"] is False and len(preview["history"]) == 2, preview
    code, applied = lab.run_bundle("genie-rollback", "--space", "life", "--apply", target="prod")
    assert code == EXIT_OK and applied["applied"] is True and applied["restore"] == preview["restore"], applied
    proof(
        "second revision and rollback",
        "passed",
        "update gated by a rehearsal; rollback restored the previous ledger entry",
    )


# -- 4. sustain: usage, cost, quality, feedback, doctor --------------------------------------------


def _write_rows(path: Path, rows: list[dict[str, Any]]) -> str:
    path.write_text("".join(json.dumps(row, default=str) + "\n" for row in rows), encoding="utf-8")
    return str(path)


def _sql(lab: Lab) -> Callable[[str], list[dict[str, Any]]]:
    def run(text: str) -> list[dict[str, Any]]:
        done = lab.clients.workspace().statement_execution.execute_statement(
            statement=text, warehouse_id=lab.warehouse, wait_timeout="50s"
        )
        assert done.status and done.status.state and done.status.state.value == "SUCCEEDED", done.status
        names = [c.name for c in done.manifest.schema.columns] if done.manifest and done.manifest.schema else []
        return [dict(zip(names, row, strict=False)) for row in (done.result.data_array if done.result else None) or []]

    return run


def _usage(lab: Lab, kind: str) -> list[dict[str, Any]]:
    from bricksmith.dab import genie_usage as usage  # noqa: PLC0415 - heavy, loaded where used
    from bricksmith.portal.genie.api import SdkGenie  # noqa: PLC0415 - heavy, loaded where used

    space, _conversation, _message = lab.ask_once()
    options: dict[str, Any] = {
        "kind": kind, "spaces": [space], "conversations": 10, "warehouses": [lab.warehouse], "cost_days": 7,
        "sql_cost": "estimate", "by_identity": False, "latency_days": 1,
    }  # fmt: skip
    sources = usage.UsageSources(genie=lambda: SdkGenie(lab.clients.workspace()), sql=_sql(lab))
    return usage.collect(options, sources, "c.s.t")


def test_usage_and_cost_rows_are_read_from_the_platform(lab: Lab) -> None:
    messages = _usage(lab, "messages")
    assert messages and messages[0]["status"] == "COMPLETED" and messages[0]["question"] is None  # text off by default
    cost = _usage(lab, "agent_cost")
    assert all(row["method"] == "estimate" and row["warehouse_id"] == lab.warehouse for row in cost)
    model = _usage(lab, "model_cost")
    own = [row for row in cost if row["space_id"] == lab.ask_once()[0]]
    proof(
        "usage and cost rows",
        "passed",
        f"{len(messages)} message row(s); {len(cost)} agent cost row(s) of which {len(own)} for this run's agent "
        f"(system tables lag the day); {len(model)} model cost row(s)",
    )


def test_monitors_and_budgets_run_over_the_live_rows(lab: Lab, tmp_path: Path) -> None:
    space, _c, _m = lab.ask_once()
    messages = _write_rows(tmp_path / "messages.jsonl", _usage(lab, "messages"))
    cost = _write_rows(tmp_path / "agent_cost.jsonl", _usage(lab, "agent_cost"))
    budgets = tmp_path / "budgets.json"
    budgets.write_text(json.dumps([{"agent": space, "monthly": 1.0, "thresholds": [0.5, 1.0]}]), encoding="utf-8")
    month = datetime.now(UTC).strftime("%Y-%m")
    code, report = lab.cli(
        "monitor",
        "genie-cost",
        "--agent-cost",
        cost,
        "--messages",
        messages,
        "--budgets",
        str(budgets),
        "--month",
        month,
    )
    assert code == EXIT_OK and "alerts" in report and "daily" in report, report
    code, quality = lab.cli("monitor", "genie", "--messages", messages, "--project", str(lab.root))
    assert code == EXIT_OK and {e["state"] for e in quality["evaluations"]}, quality
    states = sorted({e["state"] for e in quality["evaluations"]})
    proof(
        "quality monitor and cost budget",
        "passed",
        f"quality states {states}; {len(report['daily'])} daily cost line(s)",
    )


def test_triaged_feedback_becomes_a_proposed_declaration_change(lab: Lab, tmp_path: Path) -> None:
    from databricks.sdk.service.dashboards import GenieFeedbackRating  # noqa: PLC0415 - heavy, loaded where used

    space, conversation, message = lab.ask_once()
    lab.clients.workspace().genie.send_message_feedback(space, conversation, message, GenieFeedbackRating.NEGATIVE)
    rated = [m for m in _usage(lab, "messages") if m["message_id"] == message]
    assert rated and rated[0]["rating"] == "negative", rated
    triage = tmp_path / "triage.jsonl"
    row = {
        "at": datetime.now(UTC).isoformat(), "space": space, "conversation": conversation, "message": message,
        "class": "join", "decision": "fix", "note": "", "spec": "", "by": "proof",
        "question": "Total fare by trip distance?",
        "sql": "SELECT SUM(fare_amount) FROM samples.nyctaxi.trips", "instruction": "",
    }  # fmt: skip
    _write_rows(triage, [row])
    before = (lab.root / "genie" / "lifecycle.py").read_text(encoding="utf-8")
    code, preview = lab.run_bundle("genie-propose", "life", "--space-id", space, "--triage", str(triage))
    assert code == EXIT_OK, preview
    assert "Total fare by trip distance?" in json.dumps(preview)
    assert (lab.root / "genie" / "lifecycle.py").read_text(encoding="utf-8") == before  # the preview wrote nothing
    code, applied = lab.run_bundle("genie-propose", "life", "--space-id", space, "--triage", str(triage), "--apply")
    assert code == EXIT_OK, applied
    assert "Total fare by trip distance?" in (lab.root / "genie" / "lifecycle.py").read_text(encoding="utf-8")
    (lab.root / "genie" / "lifecycle.py").write_text(before, encoding="utf-8")  # leave the declaration as deployed
    proof("feedback to proposal", "passed", "a real thumbs-down became a proposed benchmark; preview wrote nothing")


def test_doctor_reads_the_agent_health_in_one_pass(lab: Lab, tmp_path: Path) -> None:
    space, _c, _m = lab.ask_once()
    lab.run_bundle("genie-test", "--space", "life", "--benchmark", target="prod")
    messages = _write_rows(tmp_path / "messages.jsonl", _usage(lab, "messages"))
    cost = _write_rows(tmp_path / "agent_cost.jsonl", _usage(lab, "agent_cost"))
    budgets = tmp_path / "budgets.json"
    budgets.write_text(json.dumps([{"agent": space, "monthly": 1.0, "thresholds": [0.5, 1.0]}]), encoding="utf-8")
    code, payload = lab.run_bundle(
        "genie-doctor", "life", "--messages", messages, "--cost", cost, "--budgets", str(budgets), target="prod"
    )
    assert code == EXIT_OK and payload["ok"] is True, payload
    states = {c["code"]: c["status"] for c in payload["checks"]}
    assert states["GD001"] == "ok" and states["GD002"] == "ok" and states["GD004"] == "ok", states
    proof("doctor", "passed", ", ".join(f"{k}={v}" for k, v in sorted(states.items())))


# -- 5. the client ---------------------------------------------------------------------------------


def test_client_chat_mode_answers_with_sql(lab: Lab) -> None:
    from bricksmith.genie.client import CallerIdentity, connect  # noqa: PLC0415 - heavy, loaded where used

    space = lab.ensure_prod()
    genie = connect(CallerIdentity("service_principal", "bsgenie-proof"), profile=lab.context.profile)
    answer = genie.chat(space, "How many trips are there?")
    assert answer.status == "COMPLETED" and answer.queries and answer.queries[0].sql
    follow = genie.chat(space, "And the average fare?", conversation_id=answer.conversation_id)
    assert follow.status == "COMPLETED" and follow.conversation_id == answer.conversation_id
    proof("client chat mode", "passed", "answer with SQL; a follow-up kept the conversation")


def test_client_agent_mode_returns_a_report(lab: Lab) -> None:
    from bricksmith.genie.client import CallerIdentity, connect  # noqa: PLC0415 - heavy, loaded where used

    space = lab.ensure_prod()
    genie = connect(CallerIdentity("user", "bsgenie-proof"), profile=lab.context.profile)
    steps: list[str] = []
    report = genie.agent(
        space, "How many trips are there and what is the average fare?", on_event=lambda e: steps.append(e.type)
    )
    assert report.status == "completed", (report.status, report.error)
    assert report.text and steps
    proof("client Agent mode", "passed", f"report of {len(report.text)} characters, {len(steps)} streamed event(s)")


# -- 6. retire -------------------------------------------------------------------------------------


def test_retire_previews_then_exports_and_trashes_the_agent(lab: Lab, tmp_path: Path) -> None:
    space, _c, _m = lab.ask_once()
    messages = _write_rows(tmp_path / "messages.jsonl", _usage(lab, "messages"))
    code, preview = lab.run_bundle("genie-retire", "life", "--messages", messages, target="prod")
    assert code == EXIT_OK and preview["applied"] is False and preview["space_id"] == space, preview
    assert [s.title for s in lab.spaces()] == [lab.title]  # the preview trashed nothing
    code, applied = lab.run_bundle("genie-retire", "life", "--messages", messages, "--apply", target="prod")
    assert code == EXIT_OK and applied["applied"] is True, applied
    exported = lab.root / applied["directory"]
    assert {p.name for p in exported.iterdir()} >= {"agent.json", "declaration.py", "benchmarks", "usage.jsonl"}
    assert lab.spaces() == []
    lab.retired = True
    proof(
        "retire",
        "passed",
        "preview trashed nothing; apply exported the body, declaration, benchmarks and usage, then trashed",
    )
