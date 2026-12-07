"""Static safety of ``template/`` and, where copier is installed, real render and update proof."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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


def test_deploy_recipe_previews_unless_asked_and_runs_the_guard_before_the_plan() -> None:
    text = (PROJECT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert text.index("schema guard") < text.index("bundle plan") < text.index("bundle apply")
    assert "workflow_dispatch" in text
    assert "--allow-destroy" in text
    assert re.search(r'inputs\.apply \}\}" = "true"', text)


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
    assert re.search(r'^dependencies = \["bricksmith==\d+\.\d+\.\d+"\]$', text, flags=re.MULTILINE)
    assert text.count("bricksmith==") == 1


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
