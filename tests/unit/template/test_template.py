"""Static safety of ``template/`` and, where copier is installed, real render and update proof."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from bricksmith.doctor import RETIRED_KEYS
from bricksmith.routines.config import load_routines

TEMPLATE = Path(__file__).resolve().parents[3] / "template"
PROJECT = TEMPLATE / "project"
COPIER = shutil.which("copier")

QUESTIONS = ("project_name", "logical_catalog", "logical_schema", "scope_layout", "agent_integration")
FORBIDDEN_KEYS = ("_tasks", "_migrations", "_jinja_extensions")
RECIPES = {
    "pull-request.yml": (
        "ruff check",
        "ruff format --check",
        "pyright",
        "tasks affected",
        "run plan",
        "bundle validate",
    ),
    "nightly.yml": ("schedule:", "SUITE_BUDGET_SECONDS", "--cov", "fail_under"),
    "catalog.yml": ("catalog render", "--pages", "--revision", "registry/columns.toml", "upload-artifact"),
    "routines.yml": (
        "schedule:",
        "workflow_dispatch",
        "platform sync",
        "routine run --due",
        "routine status --fail-on-overdue",
        "actions/cache/restore",
        "actions/cache/save",
    ),
    "deploy.yml": ("schema guard", "bundle plan", "bundle apply", "environment:", "--apply"),
    "genie-benchmarks.yml": (
        "pull_request:",
        "tasks affected",
        "--only genie_spaces",
        "bundle genie-rehearse",
        "--apply",
        "--revision",
        "environment:",
        "upload-artifact",
    ),
}
FORBIDDEN_PARTS = (
    ".githooks",
    ".claude",
    ".codex",
    ".opencode",
    ".mcp.json",
    "scripts",
    "Makefile",
    "justfile",
)


def _files() -> list[Path]:
    return sorted(path for path in TEMPLATE.rglob("*") if path.is_file())


def _top_level_keys(text: str) -> list[str]:
    return re.findall(r"^([A-Za-z_][A-Za-z0-9_]*):", text, flags=re.MULTILINE)


def test_questions_are_the_neutral_set() -> None:
    keys = _top_level_keys((TEMPLATE / "copier.yml").read_text(encoding="utf-8"))
    assert [key for key in keys if not key.startswith("_")][: len(QUESTIONS)] == list(QUESTIONS)
    asked = {key for key in keys if not key.startswith("_")} - {"source_schema", "downstream_schema"}
    assert asked == set(QUESTIONS)


def test_nothing_asks_for_hosts_profiles_or_secrets() -> None:
    text = (TEMPLATE / "copier.yml").read_text(encoding="utf-8").lower()
    for word in ("host", "profile", "token", "password", "secret", "credential"):
        assert not re.search(rf"^{word}\w*:", text, flags=re.MULTILINE), word


def test_copier_configuration_declares_no_executable_surface() -> None:
    keys = _top_level_keys((TEMPLATE / "copier.yml").read_text(encoding="utf-8"))
    assert not set(FORBIDDEN_KEYS) & set(keys)
    assert "_subdirectory" in keys
    assert "_answers_file" in keys


def test_template_ships_no_hooks_or_scripts_and_only_the_declared_recipes_as_ci() -> None:
    for path in _files():
        parts = set(path.relative_to(TEMPLATE).parts)
        assert not parts & set(FORBIDDEN_PARTS), path
        assert path.suffix not in {".sh", ".ps1", ".bat"}, path
    github = sorted(path.relative_to(PROJECT / ".github") for path in _files() if ".github" in path.parts)
    assert [str(path) for path in github] == sorted(f"workflows/{name}" for name in RECIPES)


@pytest.mark.parametrize("name", sorted(RECIPES))
def test_each_recipe_parses_names_its_commands_and_pins_its_actions(name: str) -> None:
    text = (PROJECT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow["jobs"]
    for command in RECIPES[name]:
        assert command in text, command
    for action in re.findall(r"uses: (\S+)", text):
        assert re.fullmatch(r"[\w./-]+@v\d+(\.\d+)*", action), action
    assert "DATABRICKS_HOST: ${{ vars." in text or name != "deploy.yml"
    assert "WORKSPACE_HOST: ${{ vars." in text or name != "genie-benchmarks.yml"
    assert "dapi" not in text
    assert not set(RETIRED_KEYS) & set(re.findall(r"[A-Z][A-Z0-9_]+", text)), name


def test_deploy_recipe_previews_unless_asked_and_runs_the_guard_before_the_plan() -> None:
    text = (PROJECT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert text.index("schema guard") < text.index("bundle plan") < text.index("bundle apply")
    assert "workflow_dispatch" in text
    assert "--allow-destroy" in text
    assert re.search(r'inputs\.apply \}\}" = "true"', text)


def _deploy_steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load((PROJECT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8"))
    return workflow["jobs"]["deploy"]["steps"]


def test_deploy_recipe_keeps_the_saved_plan_outside_the_checkout() -> None:
    runs = {str(step.get("name")): str(step.get("run", "")) for step in _deploy_steps()}
    for name, command in (("Plan", "bundle plan"), ("Apply", "bundle apply")):
        line = next(line for line in runs[name].splitlines() if command in line)
        plans = re.findall(r'"?(\S*deploy-plan\.json)"?', line)
        assert plans == ["$RUNNER_TEMP/deploy-plan.json"], (name, line)


def test_the_template_ignores_a_plan_saved_at_the_project_root(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(PROJECT / ".gitignore", project / ".gitignore")
    _run(["git", "init", "-q"], project)
    (project / "deploy-plan.json").write_text("{}", encoding="utf-8")
    assert _run(["git", "check-ignore", "deploy-plan.json"], project).stdout.strip() == "deploy-plan.json"


def test_the_template_ignores_the_proof_ledger_and_the_local_run_history(tmp_path: Path) -> None:
    # Spec 441 ignores all of `.bricksmith/` (the deploy guard refuses untracked files, and rehearsal
    # evidence must stay untracked); the proof ledger of spec 457 is covered by it, and so is the run log.
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(PROJECT / ".gitignore", project / ".gitignore")
    _run(["git", "init", "-q"], project)
    ledger = project / ".bricksmith" / "proofs" / "ledger.json"
    runlog = project / ".bricksmith" / "runlog" / "events.jsonl"
    tracked = project / "src" / "module.py"
    for path in (ledger, runlog, tracked):
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
    ignored = subprocess.run(
        ["git", "check-ignore", ".bricksmith/proofs/ledger.json", ".bricksmith/runlog/events.jsonl", "src/module.py"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ignored.stdout.splitlines() == [".bricksmith/proofs/ledger.json", ".bricksmith/runlog/events.jsonl"]


def test_the_deploy_checkout_resolves_a_marker_older_than_the_previous_commit(tmp_path: Path) -> None:
    checkout = next(step for step in _deploy_steps() if str(step.get("uses", "")).startswith("actions/checkout@"))
    depth = int(checkout.get("with", {}).get("fetch-depth", 1))
    origin = tmp_path / "origin"
    origin.mkdir()
    _run(["git", "init", "-q"], origin)
    for name in ("deployed", "second", "head"):
        (origin / name).write_text(name, encoding="utf-8")
        _git(origin, "add", name)
        _git(origin, "commit", "-qm", name)
    deployed = _run(["git", "rev-list", "--max-parents=0", "HEAD"], origin).stdout.strip()
    shallow = ["--depth", str(depth)] if depth else []
    _run(["git", "clone", "-q", *shallow, origin.as_uri(), str(tmp_path / "ci")], tmp_path)
    ancestry = subprocess.run(
        ["git", "merge-base", "--is-ancestor", deployed, "HEAD"],  # the deploy guard's backward-move check
        cwd=tmp_path / "ci",
        capture_output=True,
        check=False,
    )
    assert ancestry.returncode == 0, f"fetch-depth {depth} cannot resolve a marker two commits back"


def test_genie_recipe_rehearses_only_the_affected_agents_with_read_only_permissions() -> None:
    text = (PROJECT / ".github" / "workflows" / "genie-benchmarks.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert list(workflow[True]) == ["pull_request"]  # YAML reads the bare key `on` as True
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["rehearse"]["steps"]
    rehearse = next(step for step in steps if step.get("name") == "Rehearse and benchmark")
    assert rehearse["if"] == "steps.affected.outputs.spaces != ''"
    assert "secrets." not in rehearse["run"]
    assert workflow["jobs"]["rehearse"]["env"]["DATABRICKS_TOKEN"].startswith("${{ secrets.")  # never a value


def test_routines_recipe_runs_the_due_routines_and_keeps_the_ledger_between_runs() -> None:
    text = (PROJECT / ".github" / "workflows" / "routines.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert list(workflow[True]) == ["schedule", "workflow_dispatch"]  # YAML reads the bare key `on` as True
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["routines"]["steps"]
    names = [str(step.get("name")) for step in steps]
    assert names.index("Restore the ledger") < names.index("Run the due routines")
    assert names.index("Run the due routines") < names.index("Fail on an overdue routine")
    assert names.index("Fail on an overdue routine") < names.index("Save the ledger")
    assert steps[names.index("Save the ledger")]["if"] == "always()"  # a failed run still saves its ledger line
    assert workflow["jobs"]["routines"]["env"]["DATABRICKS_TOKEN"].startswith("${{ secrets.")  # never a value
    assert "--apply" not in text


def test_the_rendered_toml_declares_the_default_routines_the_library_accepts(tmp_path: Path) -> None:
    text = (PROJECT / "bricksmith.toml.jinja").read_text(encoding="utf-8")
    plain = "\n".join(line for line in text.splitlines() if "{" not in line.split("#")[0] or "=" not in line)
    plain = "\n".join(line for line in plain.splitlines() if not line.lstrip().startswith(("{%", "{{")))
    (tmp_path / "bricksmith.toml").write_text(plain, encoding="utf-8")
    declared = load_routines(tmp_path)
    assert {name: spec.enabled for name, spec in declared.items()} == {
        "finops": False,
        "governance-drift": False,
        "platform-impact": True,
    }


def test_catalog_recipe_publishes_the_offline_catalog_of_every_merge_without_a_workspace() -> None:
    text = (PROJECT / ".github" / "workflows" / "catalog.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow[True]["push"]["branches"] == ["main"]  # YAML reads the bare key `on` as True
    assert "--live" not in text.replace("(`--live`)", "")
    assert "DATABRICKS_" not in text
    assert "github.sha" in text
    assert text.index("catalog render") < text.index("upload-artifact")


def test_template_never_ships_a_local_env_file() -> None:
    names = {path.name for path in _files()}
    assert ".env" not in names
    assert ".env.example" in names
    ignore = (PROJECT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignore
    assert "!.env.example" in ignore
    assert ".env" in (TEMPLATE / "copier.yml").read_text(encoding="utf-8")


def test_one_runtime_dependency_pinned_to_the_library() -> None:
    text = (PROJECT / "pyproject.toml.jinja").read_text(encoding="utf-8")
    assert re.search(r'^dependencies = \["bricksmith\[bundle\]==\d+\.\d+\.\d+"\]$', text, flags=re.MULTILINE)
    assert text.count("bricksmith[bundle]==") == 1


def test_the_template_pin_equals_the_library_version() -> None:
    library = tomllib.loads((TEMPLATE.parent / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    pin = re.search(r'"bricksmith\[bundle\]==([^"]+)"', (PROJECT / "pyproject.toml.jinja").read_text(encoding="utf-8"))
    assert pin is not None
    assert pin.group(1) == library, "bump the template pin with the library version"


def test_the_rendered_bundle_declares_one_job_over_the_example_tasks() -> None:
    text = (PROJECT / "bricksmith.toml.jinja").read_text(encoding="utf-8")
    assert "[bundle]" in text
    assert text.count("[jobs.") == 1
    assert "customer_spend_band" in text.split("[jobs.example]")[1]
    assert "bricksmith.dab:load_resources" in (PROJECT / "databricks.yml.jinja").read_text(encoding="utf-8")


def test_template_text_is_neutral() -> None:
    pattern = re.compile(r"https?://|\.databricks\.com|dapi[0-9a-f]{8}|@[\w-]+\.[a-z]{2,}", flags=re.IGNORECASE)
    for path in _files():
        assert not pattern.search(path.read_text(encoding="utf-8")), path


def test_registry_tables_match_the_task_logical_names() -> None:
    registry = (PROJECT / "registry" / "columns.toml.jinja").read_text(encoding="utf-8")
    tasks = "".join(path.read_text(encoding="utf-8") for path in PROJECT.rglob("*.py.jinja"))
    for table in re.findall(r'^\[tables\."[^"]*\.(\w+)"\]$', registry, flags=re.MULTILINE):
        assert f'"{table}"' in tasks, table


def test_agent_guidance_is_thin_and_conditional() -> None:
    guidance = [path for path in PROJECT.iterdir() if "agent_integration" in path.name]
    assert len(guidance) == 1
    text = guidance[0].read_text(encoding="utf-8")
    assert len(text.splitlines()) < 30
    assert "SKILL" not in text


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True)


def _git(cwd: Path, *args: str) -> None:
    _run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args], cwd)


def _template_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "template"
    shutil.copytree(TEMPLATE, repo)
    _run(["git", "init", "-q"], repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "v1")
    _git(repo, "tag", "v1")
    return repo


@pytest.mark.skipif(COPIER is None, reason="copier is not installed; real render/update proof not run")
@pytest.mark.parametrize("layout", ["shared", "dedicated"])
@pytest.mark.parametrize("agent", ["none", "claude"])
def test_render_is_deterministic_and_the_project_checks_pass(tmp_path: Path, layout: str, agent: str) -> None:
    repo = _template_repo(tmp_path)
    answers = ["-d", f"scope_layout={layout}", "-d", f"agent_integration={agent}", "--defaults", "--vcs-ref", "v1"]
    first, second = tmp_path / "first", tmp_path / "second"
    for target in (first, second):
        _run([str(COPIER), "copy", *answers, str(repo), str(target)], tmp_path)
    left = sorted(path.relative_to(first) for path in first.rglob("*") if path.is_file())
    assert left == sorted(path.relative_to(second) for path in second.rglob("*") if path.is_file())
    assert not (first / ".env").exists()
    assert (first / "CLAUDE.md").exists() == (agent == "claude")
    for path in left:
        if path.name != ".copier-answers.yml":
            assert (first / path).read_bytes() == (second / path).read_bytes(), path
    _run(["git", "init", "-q"], first)
    _git(first, "add", "-A")
    _git(first, "commit", "-qm", "render")
    result = _run([sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "-p", "no:randomly"], first)
    assert "skipped" not in result.stdout, result.stdout
    # The commands of the pull-request recipe that need no workspace, run on the render.
    _run([sys.executable, "-m", "ruff", "check", "--no-cache"], first)
    _run([sys.executable, "-m", "ruff", "format", "--check", "--no-cache"], first)
    _run([sys.executable, "-m", "pyright", "--pythonpath", sys.executable], first)
    for command in (["bundle", "validate"], ["run", "plan"]):
        _run([sys.executable, "-m", "bricksmith.cli.main", *command], first)


@pytest.mark.skipif(COPIER is None, reason="copier is not installed; real render/update proof not run")
def test_update_keeps_edited_tasks_and_the_local_env(tmp_path: Path) -> None:
    repo = _template_repo(tmp_path)
    project = tmp_path / "project"
    _run([str(COPIER), "copy", "--defaults", "--vcs-ref", "v1", str(repo), str(project)], tmp_path)
    _run(["git", "init", "-q"], project)
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "render")
    task = project / "catalogs" / "main" / "demo" / "source.py"
    task.write_text(task.read_text(encoding="utf-8") + "\n# edited by the project\n", encoding="utf-8")
    (project / ".env").write_text("BRICKSMITH_TARGET=local\n", encoding="utf-8")
    _git(project, "commit", "-aqm", "edit")

    readme = repo / "project" / "README.md.jinja"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nUpdated by template v2.\n", encoding="utf-8")
    _git(repo, "commit", "-aqm", "v2")
    _git(repo, "tag", "v2")

    _run([str(COPIER), "update", "--defaults", "--vcs-ref", "v2"], project)
    assert "# edited by the project" in task.read_text(encoding="utf-8")
    assert (project / ".env").read_text(encoding="utf-8") == "BRICKSMITH_TARGET=local\n"
    assert "Updated by template v2." in (project / "README.md").read_text(encoding="utf-8")


def test_hygiene_folders_declare_the_platform_store_the_routines_commit() -> None:
    text = (PROJECT / "bricksmith.toml.jinja").read_text(encoding="utf-8")
    match = re.search(r"^folders = (\[.*\])$", text, re.MULTILINE)
    assert match
    assert "platform" in tomllib.loads(f"folders = {match.group(1)}")["folders"]
