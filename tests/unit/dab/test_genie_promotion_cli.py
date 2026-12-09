"""The Genie promotion gate through ``bundle apply`` and ``genie-preflight``, and ``bundle genie-rollback``."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith import protection
from bricksmith.cli.main import main
from bricksmith.dab import deploy
from bricksmith.dab import genie_preflight as preflight
from bricksmith.dab import genie_rehearsal as rehearsal
from bricksmith.dab.build import build_resources
from bricksmith.dab.genie_promotion import Entry, Ledger, fingerprint
from bricksmith.dab.genie_quality import RemoteSpace
from bricksmith.dab.model import GenieSpaceResource

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

PROD = (
    '[targets.dev]\n\n[targets.prod]\nprotected = true\norigins = ["svc"]\nbranch = "main"\nmarker = "/Shared/m.json"\n'
)
BUNDLE = '[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
LEDGER = "/Shared/m.genie.json"
SPACE = """
from bricksmith.dab.genie import GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="{title}",
    warehouse_id="w1",
    parent_path="/Workspace/Shared/genie",
    sources=(TableSource(identifier="ref.shared.calendar"),),
)
"""


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


class Workspace:
    """A fake Databricks CLI: a bundle plan, workspace files by path, and the deploys it was asked for."""

    def __init__(self, action: str = "update") -> None:
        self.document: dict[str, Any] = {
            "plan_version": 2,
            "plan": {"resources.genie_spaces.sales": {"action": action}},
        }
        self.files: dict[str, str] = {}
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        match list(args[:2]):
            case ["bundle", "plan"]:
                return deploy.CliResult(0, json.dumps(self.document), "")
            case ["workspace", "export"]:
                if args[2] not in self.files:
                    return deploy.CliResult(1, "", "RESOURCE_DOES_NOT_EXIST")
                return deploy.CliResult(0, self.files[args[2]], "")
            case ["workspace", "import"]:
                with open(args[args.index("--file") + 1], encoding="utf-8") as handle:  # noqa: PTH123
                    self.files[args[2]] = handle.read()
                return deploy.CliResult(0, "", "")
            case _:
                return deploy.CliResult(0, "ok", "")

    @property
    def deploys(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["bundle", "deploy"]]

    def ledger(self) -> dict[str, Any]:
        return json.loads(self.files[LEDGER])["agents"]


class EverythingExists:
    """A workspace where every table, function and folder exists."""

    def table_exists(self, name: str) -> bool:  # noqa: ARG002
        return True

    function_exists = folder_exists = table_exists

    def make_folder(self, path: str) -> None:
        raise AssertionError(path)

    def spaces(self) -> list[tuple[str, str]]:
        return []


@pytest.fixture(autouse=True)
def genie_promotion_cli_clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "svc")
    monkeypatch.setattr(preflight, "connect", lambda context: EverythingExists())  # noqa: ARG005


def commit(genie_promotion_cli_repo: Path, title: str, toml: str = PROD + BUNDLE) -> str:
    (genie_promotion_cli_repo / "genie").mkdir(exist_ok=True)
    (genie_promotion_cli_repo / "genie/spaces.py").write_text(SPACE.format(title=title), encoding="utf-8")
    (genie_promotion_cli_repo / "bricksmith.toml").write_text(toml, encoding="utf-8")
    git(genie_promotion_cli_repo, "add", ".")
    git(genie_promotion_cli_repo, "commit", "-m", title)
    git(genie_promotion_cli_repo, "push", "origin", "main")
    return git(genie_promotion_cli_repo, "rev-parse", "HEAD")


@pytest.fixture
def genie_promotion_cli_repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-b", "main", str(work))
    git(work, "remote", "add", "origin", str(origin))
    (work / ".gitignore").write_text("__pycache__/\n.bricksmith/\n", encoding="utf-8")
    commit(work, "Sales questions")
    return work


def body_fingerprint(genie_promotion_cli_repo: Path) -> str:
    """Return the fingerprint of the declared body the gate will judge, as the rehearsal stamps it."""
    spaces = build_resources(genie_promotion_cli_repo, target="prod").resources.genie_spaces
    return fingerprint(spaces[0])


def rehearsed(
    genie_promotion_cli_repo: Path, verdicts: dict[str, str], published: dict[str, str] | None = None
) -> None:
    head = git(genie_promotion_cli_repo, "rev-parse", "HEAD")
    history = genie_promotion_cli_repo / ".bricksmith/genie/sales/rehearsal"
    for folder, found in (("candidate", verdicts), ("published", published)):
        if found is None:
            continue
        (history / folder).mkdir(parents=True, exist_ok=True)
        run = {
            "revision": head,
            "target": "prod",
            "status": "DONE",
            "verdicts": found,
            "fingerprint": body_fingerprint(genie_promotion_cli_repo),
        }
        (history / folder / f"20261207T000000Z-{head[:7]}.json").write_text(json.dumps(run), encoding="utf-8")


SCOPE = ("--profile", "p", "--target", "prod", "bundle")


def save_plan(genie_promotion_cli_repo: Path, tmp_path: Path, *extra: str) -> Path:
    saved = tmp_path / "plan.json"
    assert main([*SCOPE, "plan", "--project", str(genie_promotion_cli_repo), "--save", str(saved), *extra]) == 0
    return saved


def apply(genie_promotion_cli_repo: Path, tmp_path: Path, *extra: str) -> int:
    saved = save_plan(
        genie_promotion_cli_repo, tmp_path, *(["--on-destroy", "allow"] if "--allow-destroy" in extra else [])
    )
    return main([*SCOPE, "apply", str(saved), "--apply", *extra])


def test_a_failing_rehearsal_blocks_the_protected_apply(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    rehearsed(genie_promotion_cli_repo, {"q1": "fail", "q2": "pass"}, published={"q1": "pass", "q2": "pass"})
    capsys.readouterr()
    assert apply(genie_promotion_cli_repo, tmp_path) == 4
    err = capsys.readouterr().err
    assert "genie_gate_refused" in err
    assert "regression 'q1'" in err
    assert not workspace.deploys
    assert LEDGER not in workspace.files


def test_no_rehearsal_blocks_and_a_passing_one_deploys_and_stamps_the_ledger(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    assert apply(genie_promotion_cli_repo, tmp_path) == 4
    assert "no finished rehearsal" in capsys.readouterr().err
    rehearsed(genie_promotion_cli_repo, {"q1": "pass"})
    saved = save_plan(genie_promotion_cli_repo, tmp_path)
    capsys.readouterr()
    assert main([*SCOPE, "apply", str(saved), "--apply", "--json"]) == 0
    assert len(workspace.deploys) == 1
    head = git(genie_promotion_cli_repo, "rev-parse", "HEAD")
    [entry] = workspace.ledger()["sales"]
    assert (entry["revision"], entry["title"], entry["action"]) == (head, "Sales questions", "deploy")
    assert json.loads(capsys.readouterr().out)["genie_gate"][0]["changed"] is True


def test_an_unchanged_agent_deploys_without_new_evidence(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    rehearsed(genie_promotion_cli_repo, {"q1": "pass"})
    assert apply(genie_promotion_cli_repo, tmp_path) == 0
    (genie_promotion_cli_repo / "notes.txt").write_text("x", encoding="utf-8")
    git(genie_promotion_cli_repo, "add", "notes.txt")
    git(genie_promotion_cli_repo, "commit", "-m", "notes")
    git(genie_promotion_cli_repo, "push", "origin", "main")
    assert apply(genie_promotion_cli_repo, tmp_path) == 0
    assert len(workspace.deploys) == 2
    assert len(workspace.ledger()["sales"]) == 1


def test_a_threshold_above_the_pass_rate_blocks(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(genie_promotion_cli_repo, "Sales questions", PROD + "genie_min_pass_rate = 0.9\n" + BUNDLE)
    monkeypatch.setattr(deploy, "run_cli", Workspace())
    rehearsed(genie_promotion_cli_repo, {"q1": "pass", "q2": "review"})
    capsys.readouterr()
    assert apply(genie_promotion_cli_repo, tmp_path) == 4
    assert "pass rate 50% is below" in capsys.readouterr().err


def test_a_recreation_is_refused_unless_declared(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace(action="recreate")
    monkeypatch.setattr(deploy, "run_cli", workspace)
    rehearsed(genie_promotion_cli_repo, {"q1": "pass"})
    capsys.readouterr()
    assert apply(genie_promotion_cli_repo, tmp_path, "--allow-destroy") == 4
    assert "declare the key in genie_recreate" in capsys.readouterr().err
    assert not workspace.deploys
    commit(genie_promotion_cli_repo, "Sales questions", PROD + 'genie_recreate = ["sales"]\n' + BUNDLE)
    rehearsed(genie_promotion_cli_repo, {"q1": "pass"})
    assert apply(genie_promotion_cli_repo, tmp_path, "--allow-destroy") == 0
    assert len(workspace.deploys) == 1


def test_the_genie_preflight_deploy_is_gated_too(
    genie_promotion_cli_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    args = [
        "--profile",
        "p",
        "--target",
        "prod",
        "bundle",
        "genie-preflight",
        "--project",
        str(genie_promotion_cli_repo),
        "--apply",
    ]
    assert main(args) == 4
    assert "genie_gate_refused" in capsys.readouterr().err
    assert not workspace.deploys
    rehearsed(genie_promotion_cli_repo, {"q1": "pass"})
    assert main(args) == 0
    assert len(workspace.deploys) == 1
    assert workspace.ledger()["sales"][0]["revision"] == git(genie_promotion_cli_repo, "rev-parse", "HEAD")


def test_an_unprotected_target_is_not_gated(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    saved = tmp_path / "plan.json"
    scope = ["--profile", "p", "--target", "dev", "bundle"]
    assert main([*scope, "plan", "--project", str(genie_promotion_cli_repo), "--save", str(saved)]) == 0
    assert main([*scope, "apply", str(saved), "--apply"]) == 0
    assert len(workspace.deploys) == 1
    assert not workspace.files


def test_a_project_without_genie_agents_is_not_gated(
    genie_promotion_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(genie_promotion_cli_repo, "Sales questions", PROD)
    workspace = Workspace()
    workspace.document = {"plan_version": 2, "plan": {"resources.jobs.a": {"action": "create"}}}
    monkeypatch.setattr(deploy, "run_cli", workspace)
    assert apply(genie_promotion_cli_repo, tmp_path) == 0
    assert LEDGER not in workspace.files


class Port:
    """A fake Genie port: the deployed spaces and the bodies written to them."""

    def __init__(self, *titles: str) -> None:
        self.titles = titles
        self.updates: list[tuple[str, str, str, str]] = []

    def spaces(self) -> list[RemoteSpace]:
        return [RemoteSpace(f"id-{number}", title) for number, title in enumerate(self.titles)]

    def update(self, space_id: str, space: GenieSpaceResource, title: str, warehouse_id: str) -> None:
        self.updates.append((space_id, space.serialized_space, title, warehouse_id))


def recorded(workspace: Workspace, *bodies: tuple[str, str], warehouse: str = "w1") -> list[Entry]:
    now = datetime(2026, 12, 7, tzinfo=UTC)
    entries = [
        Entry.deployed(GenieSpaceResource("sales", title, warehouse, f'{{"n": "{title}"}}'), revision, now)
        for revision, title in bodies
    ]
    workspace.files[LEDGER] = json.dumps(Ledger().record(entries).to_dict())
    return entries


ROLLBACK = (*SCOPE, "genie-rollback", "--space", "sales")


def test_the_rollback_preview_lists_the_history_and_restores_nothing(
    genie_promotion_cli_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    monkeypatch.setattr(rehearsal, "connect", lambda context: pytest.fail("the preview called the Genie API"))  # noqa: ARG005
    recorded(workspace, ("1" * 40, "Old"), ("2" * 40, "New"))
    assert main([*ROLLBACK, "--project", str(genie_promotion_cli_repo)]) == 0
    out = capsys.readouterr().out
    assert "restore 111111111111" in out
    assert "current 222222222222" in out
    assert "preview: nothing restored" in out
    assert [call[:2] for call in workspace.calls] == [["workspace", "export"]]


def test_the_rollback_restores_the_previous_body_and_records_it(
    genie_promotion_cli_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    port = Port("New", "Other")
    monkeypatch.setattr(deploy, "run_cli", workspace)
    monkeypatch.setattr(rehearsal, "connect", lambda context: port)  # noqa: ARG005
    recorded(workspace, ("1" * 40, "Old"), ("2" * 40, "New"))
    assert main([*ROLLBACK, "--project", str(genie_promotion_cli_repo), "--apply", "--json"]) == 0
    assert port.updates == [("id-0", '{"n": "Old"}', "Old", "w1")]
    history = workspace.ledger()["sales"]
    assert [(item["revision"][:1], item["action"]) for item in history] == [
        ("1", "deploy"),
        ("2", "deploy"),
        ("1", "rollback"),
    ]
    payload = json.loads(capsys.readouterr().out)
    assert (payload["applied"], payload["space_id"]) == (True, "id-0")


def test_the_rollback_to_a_named_revision_with_an_explicit_space(
    genie_promotion_cli_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace()
    port = Port()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    monkeypatch.setattr(rehearsal, "connect", lambda context: port)  # noqa: ARG005
    recorded(workspace, ("1" * 40, "A"), ("2" * 40, "B"), ("3" * 40, "C"), warehouse="${var.w}")
    args = [*ROLLBACK, "--project", str(genie_promotion_cli_repo), "--apply", "--to", "1111", "--space-id", "s9"]
    assert main([*args, "--warehouse-id", "w2"]) == 0
    assert port.updates == [("s9", '{"n": "A"}', "A", "w2")]


TWO = (("1" * 40, "Old"), ("2" * 40, "New"))
REFUSALS = {
    "no-history": ((), (), ("New",), "nothing to roll back to"),
    "unknown-revision": (TWO, ("--to", "9999"), ("New",), "no earlier recorded body"),
    "ambiguous-title": (TWO, (), ("New", "New"), "2 deployed spaces are titled 'New'"),
    "no-space": (TWO, (), (), "no deployed space is titled 'New'"),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_the_rollback_refuses_with_a_reason(
    genie_promotion_cli_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    bodies, extra, titles, message = REFUSALS[case]
    workspace = Workspace()
    port = Port(*titles)
    monkeypatch.setattr(deploy, "run_cli", workspace)
    monkeypatch.setattr(rehearsal, "connect", lambda context: port)  # noqa: ARG005
    if bodies:
        recorded(workspace, *bodies)
    assert main([*ROLLBACK, "--project", str(genie_promotion_cli_repo), "--apply", *extra]) != 0
    assert message in capsys.readouterr().err
    assert not port.updates


def test_the_rollback_needs_a_protected_target(
    genie_promotion_cli_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [
        "--profile",
        "p",
        "--target",
        "dev",
        "bundle",
        "genie-rollback",
        "--space",
        "sales",
        "--project",
        str(genie_promotion_cli_repo),
    ]
    assert main(args) != 0
    assert "needs a protected target" in capsys.readouterr().err
