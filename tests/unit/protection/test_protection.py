"""Protected targets: declaration, origin check and the no-default rule (synthetic principals, no workspace)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import AuthorizationError, ConfigError
from bricksmith.protection import OriginError, check_not_default, protected_target, require_origin
from bricksmith.sandbox import load_sandbox
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path

PROTECTED = '[targets.dev]\n\n[targets.prod]\nprotected = true\norigins = ["svc-pipeline", "Release-Bot"]\n'


def project(root: Path, text: str = PROTECTED) -> Path:
    (root / "bricksmith.toml").write_text(text, encoding="utf-8")
    return root


def context(target: str | None = "prod", source: str = "argument") -> ExecutionContext:
    return ExecutionContext(environment="free", bundle_target=target, sources={"bundle_target": source})


def calls(principal: str) -> tuple[list[str], object]:
    seen: list[str] = []

    def lookup(_: ExecutionContext) -> str:
        seen.append(principal)
        return principal

    return seen, lookup


def test_declaration_is_parsed(tmp_path: Path) -> None:
    targets = load_project(project(tmp_path)).targets
    assert targets["prod"].protected
    assert targets["prod"].origins == ("svc-pipeline", "Release-Bot")
    assert not targets["dev"].protected
    assert targets["dev"].origins == ()


@pytest.mark.parametrize(
    "table",
    [
        "protected = true\n",
        "protected = true\norigins = []\n",
        'origins = ["svc"]\n',
        'protected = "yes"\norigins = ["svc"]\n',
        "protected = true\norigins = [1]\n",
        'protected = true\norigins = "svc"\n',
    ],
)
def test_invalid_declarations_are_refused(tmp_path: Path, table: str) -> None:
    project(tmp_path, f"[targets.prod]\n{table}")
    with pytest.raises(ConfigError, match=r"\[targets\.prod\]"):
        load_project(tmp_path)


def test_declared_origin_passes_case_insensitively(tmp_path: Path) -> None:
    root = project(tmp_path)
    seen, lookup = calls("release-bot")
    require_origin(root, context(), "deploy", lookup=lookup)  # type: ignore[arg-type]
    assert seen == ["release-bot"]


def test_unauthorized_origin_is_refused_with_the_declared_origins(tmp_path: Path) -> None:
    root = project(tmp_path)
    _, lookup = calls("someone@example.test")
    with pytest.raises(OriginError) as raised:
        require_origin(root, context(), "write", lookup=lookup)  # type: ignore[arg-type]
    message = raised.value.message
    assert "write to protected target 'prod'" in message
    assert "someone@example.test" in message
    assert "svc-pipeline, Release-Bot" in message
    assert isinstance(raised.value, AuthorizationError)


@pytest.mark.parametrize("target", [None, "dev", "unlisted"])
def test_unprotected_targets_never_look_up_an_identity(tmp_path: Path, target: str | None) -> None:
    root = project(tmp_path)
    seen, lookup = calls("anyone")
    require_origin(root, context(target), "write", lookup=lookup)  # type: ignore[arg-type]
    assert seen == []
    assert protected_target(root, context(target)) is None


def test_a_project_without_a_file_has_no_protected_target(tmp_path: Path) -> None:
    require_origin(tmp_path, context(), "deploy", lookup=lambda _: "x")


@pytest.mark.parametrize("source", ["dotenv", "default"])
def test_a_protected_default_fails_validation(tmp_path: Path, source: str) -> None:
    root = project(tmp_path)
    with pytest.raises(ConfigError, match="cannot be a default"):
        check_not_default(root, context(source=source))
    seen, lookup = calls("svc-pipeline")
    with pytest.raises(ConfigError, match="cannot be a default"):
        require_origin(root, context(source=source), "deploy", lookup=lookup)  # type: ignore[arg-type]
    assert seen == []


@pytest.mark.parametrize("source", ["argument", "environment"])
def test_an_explicit_selection_is_allowed(tmp_path: Path, source: str) -> None:
    check_not_default(project(tmp_path), context(source=source))


def test_a_protected_target_cannot_be_the_sandbox(tmp_path: Path) -> None:
    root = project(tmp_path, PROTECTED + '\n[sandbox]\ntarget = "prod"\n')
    with pytest.raises(ConfigError, match="protected and cannot be the developer sandbox"):
        load_sandbox(root)
    ok = project(tmp_path, PROTECTED + '\n[sandbox]\ntarget = "dev"\n')
    assert load_sandbox(ok) is not None
