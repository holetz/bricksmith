"""``bricksmith bundle genie-preflight`` on synthetic projects with a fake workspace and a fake Databricks CLI."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import deploy
from bricksmith.dab import genie_preflight as preflight
from bricksmith.dab.model import GenieSpaceResource

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

TASK = """
    from bricksmith.tasks import Task
    class Orders(Task):
        outputs = "orders"
        def run(self, ctx): ...
"""

SPACES = """
    from bricksmith.dab.genie import GenieSpaceSpec, TableSource

    SALES = GenieSpaceSpec(
        key="sales",
        title="Sales questions",
        warehouse_id="${var.warehouse_id}",
        parent_path="/Workspace/Shared/genie",
        sources=(TableSource(task="main.sales.orders"), TableSource(identifier="ref.shared.calendar")),
        functions=("ref.shared.fiscal_quarter",),
    )
    STOCK = GenieSpaceSpec(
        key="stock",
        title="Stock questions",
        warehouse_id="w1",
        parent_path="/Workspace/Shared/genie",
        sources=(TableSource(identifier="ref.shared.calendar"),),
    )
"""

PLAN: dict[str, Any] = {"plan_version": 2, "plan": {"resources.genie_spaces.sales": {"action": "create"}}}
PLAN_NOOP: dict[str, Any] = {"plan_version": 2, "plan": {"resources.genie_spaces.sales": {"action": "skip"}}}
DESTROY: dict[str, Any] = {"plan_version": 2, "plan": {"resources.genie_spaces.old": {"action": "delete"}}}
EXISTING = {"dev_main.sales.orders", "ref.shared.calendar", "ref.shared.fiscal_quarter", "/Workspace/Shared/genie"}


class FakeWorkspace:
    """Answers existence from a set and records every call; ``make_folder`` is the only write."""

    def __init__(self, existing: set[str], remote: Sequence[tuple[str, str]] = ()) -> None:
        self.existing = set(existing)
        self.remote = list(remote)
        self.reads: list[str] = []
        self.writes: list[str] = []

    def table_exists(self, name: str) -> bool:
        self.reads.append(name)
        return name in self.existing

    def function_exists(self, name: str) -> bool:
        self.reads.append(name)
        return name in self.existing

    def folder_exists(self, path: str) -> bool:
        self.reads.append(path)
        return path in self.existing

    def make_folder(self, path: str) -> None:
        self.writes.append(path)
        self.existing.add(path)

    def spaces(self) -> list[tuple[str, str]]:
        return list(self.remote)


class FakeCli:
    """Answers ``bundle plan`` with ``document`` and records every Databricks CLI call."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        if args[:2] == ["bundle", "plan"]:
            return deploy.CliResult(0, json.dumps(self.document), "")
        return deploy.CliResult(0, "deployed", "")

    @property
    def deploys(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["bundle", "deploy"]]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def project(root: Path, spaces: str = SPACES) -> Path:
    files = {"catalogs/main/sales/orders.py": TASK, "genie/spaces.py": spaces}
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
    (root / "bricksmith.toml").write_text(toml + '[mappings.catalogs]\nmain = "dev_main"\n', encoding="utf-8")
    return root


def run(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workspace: FakeWorkspace,
    cli: FakeCli,
    *flags: str,
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(preflight, "connect", lambda context: workspace)  # noqa: ARG005
    monkeypatch.setattr(deploy, "run_cli", cli)
    code = main(["--profile", "p", "bundle", "genie-preflight", "--project", str(root), "--json", *flags])
    return code, json.loads(capsys.readouterr().out)


def space(key: str, title: str, parent: str = "", tables: Sequence[str] = ("a.b.c",)) -> GenieSpaceResource:
    body = {"data_sources": {"tables": [{"identifier": name} for name in tables]}, "version": 2}
    return GenieSpaceResource(key, title, "w", json.dumps(body), parent_path=parent)


def test_preview_is_a_dry_run_with_no_write_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING - {"/Workspace/Shared/genie"})
    cli = FakeCli(PLAN)
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, cli)
    assert code == 0
    assert workspace.writes == []
    assert cli.deploys == []
    assert [call[:2] for call in cli.calls] == [["bundle", "plan"]]
    assert payload["applied"] is False
    assert payload["plan"]["resources"][0]["key"] == "resources.genie_spaces.sales"
    assert {check["key"]: check["folder"] for check in payload["spaces"]} == {"sales": "missing", "stock": "missing"}
    assert workspace.reads.count("ref.shared.calendar") == 1  # a name shared by two spaces is asked once


def test_text_preview_names_the_folder_and_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preflight, "connect", lambda context: FakeWorkspace(EXISTING - {"/Workspace/Shared/genie"}))  # noqa: ARG005
    monkeypatch.setattr(deploy, "run_cli", FakeCli(PLAN))
    assert main(["--profile", "p", "bundle", "genie-preflight", "--project", str(project(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "folder /Workspace/Shared/genie: missing (would create with --apply)" in out
    assert "resources.genie_spaces.sales" in out
    assert "preview: nothing created or deployed" in out


def test_missing_table_or_function_blocks_before_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING - {"dev_main.sales.orders", "ref.shared.fiscal_quarter"})
    cli = FakeCli(PLAN)
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, cli, "--apply")
    assert code == 4
    assert cli.calls == []
    assert workspace.writes == []
    sales = next(check for check in payload["spaces"] if check["key"] == "sales")
    assert sales["missing_tables"] == ["dev_main.sales.orders"]  # the task source resolved to its physical table
    assert sales["missing_functions"] == ["ref.shared.fiscal_quarter"]
    assert payload["plan"] is None


def test_apply_creates_only_missing_folders_and_deploys_the_shown_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING - {"/Workspace/Shared/genie"})
    cli = FakeCli(PLAN)
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, cli, "--apply")
    assert code == 0
    assert workspace.writes == ["/Workspace/Shared/genie"]  # once, although two spaces share it
    assert len(cli.deploys) == 1
    assert "--auto-approve" not in cli.deploys[0]
    assert payload["applied"] is True
    assert payload["created_folders"] == ["/Workspace/Shared/genie"]
    assert {check["folder"] for check in payload["spaces"]} == {"created"}


def test_existing_folder_is_not_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING)
    cli = FakeCli(PLAN)
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, cli, "--apply")
    assert code == 0
    assert workspace.writes == []
    assert payload["created_folders"] == []
    assert len(cli.deploys) == 1


def test_destructive_plan_needs_allow_destroy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    workspace = FakeWorkspace(EXISTING - {"/Workspace/Shared/genie"})
    cli = FakeCli(DESTROY)
    code, _ = run(root, monkeypatch, capsys, workspace, cli, "--apply")
    assert code == 4
    assert workspace.writes == []
    assert cli.deploys == []
    code, payload = run(root, monkeypatch, capsys, workspace, cli, "--apply", "--allow-destroy")
    assert code == 0
    assert "--auto-approve" in cli.deploys[0]
    assert payload["applied"] is True


def test_inventory_matches_deployed_spaces_by_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = [("s1", "Sales questions"), ("x9", "Someone else's space")]
    workspace = FakeWorkspace(EXISTING, remote)
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, FakeCli(PLAN_NOOP), "--inventory")
    assert code == 0
    assert payload["inventory"] == {
        "ambiguous": {},
        "matched": {"sales": "s1"},
        "not_deployed": ["stock"],
        "undeclared": [{"id": "x9", "title": "Someone else's space"}],
    }


def test_inventory_reports_two_spaces_with_one_title_as_ambiguous() -> None:
    found = preflight.inventory([space("a", "T")], [("2", "T"), ("1", "T")])
    assert found.ambiguous == {"a": ("1", "2")}
    assert found.matched == {}
    assert found.undeclared == ()


def test_variable_or_empty_parent_path_is_never_checked_or_created() -> None:
    workspace = FakeWorkspace({"a.b.c"})
    checks = preflight.check_spaces([space("a", "A", "${workspace.root_path}/genie"), space("b", "B")], workspace)
    assert [check.folder for check in checks] == [preflight.Folder.UNCHECKED, preflight.Folder.DEFAULT]
    assert preflight.create_folders(checks, workspace)[1] == []
    assert workspace.reads == ["a.b.c"]


def test_no_declared_space_needs_no_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    (root / "bricksmith.toml").write_text('[tasks]\nroot = "catalogs"\n', encoding="utf-8")

    def refuse(context: object) -> None:
        raise AssertionError(context)

    monkeypatch.setattr(preflight, "connect", refuse)
    assert main(["bundle", "genie-preflight", "--project", str(root)]) == 0
    assert "nothing to check" in capsys.readouterr().out


def test_invalid_declarations_exit_before_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path, SPACES.replace('title="Stock questions"', 'title=" "'))
    workspace = FakeWorkspace(EXISTING)
    cli = FakeCli(PLAN)
    code, payload = run(root, monkeypatch, capsys, workspace, cli)
    assert code == 4
    assert workspace.reads == []
    assert cli.calls == []
    assert any(item["code"] == "genie_empty" for item in payload["diagnostics"])


class NotFoundError(Exception):
    """Stands in for the SDK's not-found error; matched by class name."""


NotFoundError.__name__ = "NotFound"


class _Api:
    def __init__(self, **answers: object) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, object]]] = []

    def __getattr__(self, name: str) -> Callable[..., object]:
        def call(**kwargs: object) -> object:
            self.calls.append((name, kwargs))
            answer = self.answers[name]
            result = answer(**kwargs) if callable(answer) else answer
            if isinstance(result, Exception):
                raise result
            return result

        return call


class _Client:
    def __init__(self) -> None:
        pages = {None: {"spaces": [{"space_id": "s1", "title": "A"}], "next_page_token": "t2"}, "t2": {"spaces": []}}
        self.tables = _Api(exists=lambda full_name: {"table_exists": full_name == "a.b.c"})
        self.functions = _Api(get=lambda name: {} if name == "a.b.f" else NotFoundError(name))
        self.workspace = _Api(
            get_status=lambda path: {"object_type": "DIRECTORY"} if path == "/d" else NotFoundError(path),
            mkdirs=None,
        )
        self.genie = _Api(list_spaces=lambda page_token: pages[page_token])


def test_sdk_adapter_maps_not_found_to_absent() -> None:
    client = _Client()
    port = preflight.SdkWorkspace(client)
    assert port.table_exists("a.b.c") is True
    assert port.table_exists("a.b.x") is False
    assert port.function_exists("a.b.f") is True
    assert port.function_exists("a.b.g") is False
    assert port.folder_exists("/d") is True
    assert port.folder_exists("/e") is False
    port.make_folder("/e")
    assert client.workspace.calls[-1] == ("mkdirs", {"path": "/e"})
    assert port.spaces() == [("s1", "A")]


def test_sdk_adapter_raises_other_errors() -> None:
    client = _Client()
    client.functions = _Api(get=PermissionError("denied"))
    with pytest.raises(PermissionError):
        preflight.SdkWorkspace(client).function_exists("a.b.f")


def test_plan_that_would_duplicate_a_deployed_space_is_blocked_with_the_bind_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING, [("s1", "Sales questions")])
    cli = FakeCli(PLAN)  # creates `sales`, which a deployed space already carries by title
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, cli, "--inventory", "--apply")
    assert code == 4
    assert cli.deploys == []
    assert workspace.writes == []
    assert payload["adoptions"] == [
        {
            "bind": "databricks bundle deployment bind sales s1",
            "key": "sales",
            "space_id": "s1",
            "title": "Sales questions",
        }
    ]


def test_creating_a_space_nobody_deployed_is_not_an_adoption() -> None:
    found = preflight.inventory([space("a", "A")], [("x", "Other")])
    assert preflight.adoptions(["a"], found, [space("a", "A")]) == []


def test_metric_views_are_checked_like_tables() -> None:
    body = {
        "version": 2,
        "data_sources": {"tables": [{"identifier": "a.b.t"}], "metric_views": [{"identifier": "a.b.kpis"}]},
    }
    space = GenieSpaceResource(key="k", title="K", warehouse_id="w", serialized_space=json.dumps(body))
    assert preflight.named_objects(space) == (("a.b.kpis", "a.b.t"), ())
    checks = preflight.check_spaces([space], FakeWorkspace({"a.b.t"}))
    assert checks[0].missing_tables == ("a.b.kpis",)
    assert checks[0].blocked


def test_plan_that_would_create_beside_two_spaces_with_the_title_is_blocked_naming_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING, [("s2", "Sales questions"), ("s1", "Sales questions")])
    cli = FakeCli(PLAN)
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, cli, "--inventory", "--apply")
    assert code == 4
    assert cli.deploys == []
    assert workspace.writes == []
    assert payload["adoptions"] == []
    assert payload["ambiguities"] == [{"key": "sales", "space_ids": ["s1", "s2"], "title": "Sales questions"}]


def test_ambiguous_title_for_a_space_the_plan_keeps_is_not_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = FakeWorkspace(EXISTING, [("s1", "Sales questions"), ("s2", "Sales questions")])
    code, payload = run(project(tmp_path), monkeypatch, capsys, workspace, FakeCli(PLAN_NOOP), "--inventory")
    assert code == 0
    assert payload["ambiguities"] == []


def test_ambiguities_name_only_created_keys() -> None:
    found = preflight.inventory([space("a", "T"), space("b", "U")], [("1", "T"), ("2", "T"), ("3", "U"), ("4", "U")])
    result = preflight.ambiguities(["a"], found, [space("a", "T"), space("b", "U")])
    assert [(item.key, item.space_ids) for item in result] == [("a", ("1", "2"))]
