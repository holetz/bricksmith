"""``ci doctor``: verdicts from a fake provider, the CLI exit codes and the token guard."""

from __future__ import annotations

import http.client
import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.ci import cli as ci_cli
from bricksmith.ci.doctor import ENFORCED, NOT_ENFORCED, NOT_VERIFIED, GitHubProvider, check_gate, repo_from_remote
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_USAGE, EXIT_VALIDATION, UsageError

if TYPE_CHECKING:
    from pathlib import Path

REPO = "acme/data"
RULES = f"/repos/{REPO}/rules/branches/main"
CLASSIC = f"/repos/{REPO}/branches/main/protection/required_status_checks"


class Fake:
    """Answers by path; an unlisted path is a 404."""

    def __init__(self, answers: dict[str, tuple[int, Any] | OSError]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def get(self, path: str) -> tuple[int, Any]:
        self.asked.append(path)
        answer = self.answers.get(path, (404, None))
        if isinstance(answer, OSError):
            raise answer
        return answer


def _rule(*contexts: str) -> list[dict[str, Any]]:
    return [
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {"required_status_checks": [{"context": c} for c in contexts]},
        },
    ]


def test_ruleset_requires_the_check() -> None:
    report = check_gate(Fake({RULES: (200, _rule("checks"))}), REPO, "main", ["checks"])
    assert report.verdict == ENFORCED
    assert report.missing == ()


def test_classic_protection_requires_the_check() -> None:
    fake = Fake({RULES: (200, []), CLASSIC: (200, {"contexts": ["checks"], "checks": []})})
    assert check_gate(fake, REPO, "main", ["checks"]).verdict == ENFORCED


def test_unrequired_gate_is_reported_with_the_missing_check() -> None:
    fake = Fake({RULES: (200, _rule("lint")), CLASSIC: (404, None)})
    report = check_gate(fake, REPO, "main", ["checks", "lint"])
    assert report.verdict == NOT_ENFORCED
    assert report.missing == ("checks",)
    assert report.required == ("lint",)


def test_unprotected_branch_is_not_enforced() -> None:
    report = check_gate(Fake({RULES: (200, [])}), REPO, "main", ["checks"])
    assert report.verdict == NOT_ENFORCED


def test_denied_classic_answer_never_counts_as_passed() -> None:
    fake = Fake({RULES: (200, []), CLASSIC: (403, None)})
    report = check_gate(fake, REPO, "main", ["checks"])
    assert report.verdict == NOT_VERIFIED
    assert "administration" in report.reason


def test_denied_classic_answer_is_fine_when_rules_cover_the_checks() -> None:
    fake = Fake({RULES: (200, _rule("checks")), CLASSIC: (403, None)})
    assert check_gate(fake, REPO, "main", ["checks"]).verdict == ENFORCED


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_unreadable_rules_are_not_verified(status: int) -> None:
    report = check_gate(Fake({RULES: (status, None)}), REPO, "main", ["checks"])
    assert report.verdict == NOT_VERIFIED
    assert f"HTTP {status}" in report.reason


def test_network_failure_is_not_verified() -> None:
    report = check_gate(Fake({RULES: OSError("cannot read the provider answer: URLError")}), REPO, "main", ["checks"])
    assert report.verdict == NOT_VERIFIED


class _TruncatedOpener:
    def open(self, *_args: object, **_kwargs: object) -> object:
        partial = b"partial"
        raise http.client.IncompleteRead(partial)


def test_truncated_http_answer_is_not_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bricksmith.ci.doctor.OPENER", _TruncatedOpener())
    provider = GitHubProvider("https://api.example.test", None)
    report = check_gate(provider, REPO, "main", ["checks"])
    assert report.verdict == NOT_VERIFIED
    assert "IncompleteRead" in report.reason


def test_default_branch_is_asked_when_not_given() -> None:
    fake = Fake({f"/repos/{REPO}": (200, {"default_branch": "main"}), RULES: (200, _rule("checks"))})
    report = check_gate(fake, REPO, None, ["checks"])
    assert (report.verdict, report.branch) == (ENFORCED, "main")


def test_unknown_default_branch_is_not_verified() -> None:
    assert check_gate(Fake({}), REPO, None, ["checks"]).verdict == NOT_VERIFIED


def test_malformed_answers_are_not_verified() -> None:
    assert check_gate(Fake({RULES: (200, {"oops": 1})}), REPO, "main", ["checks"]).verdict == NOT_VERIFIED
    fake = Fake({RULES: (200, []), CLASSIC: (200, ["x"])})
    assert check_gate(fake, REPO, "main", ["checks"]).verdict == NOT_VERIFIED


def test_branch_name_is_quoted_in_the_path() -> None:
    fake = Fake({})
    check_gate(fake, REPO, "release/1.0", ["checks"])
    assert fake.asked[0] == f"/repos/{REPO}/rules/branches/release%2F1.0"


def test_api_url_must_be_https() -> None:
    with pytest.raises(UsageError):
        GitHubProvider("http://api.example.test", "token")


def _git_project(tmp_path: Path, remote: str | None) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    if remote:
        subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", remote], check=True, capture_output=True)
    return tmp_path


@pytest.mark.parametrize(
    "remote",
    ["https://github.com/acme/data.git", "git@github.com:acme/data.git", "https://user@github.com/acme/data"],
)
def test_repo_is_parsed_from_a_github_remote(tmp_path: Path, remote: str) -> None:
    assert repo_from_remote(str(_git_project(tmp_path, remote))) == REPO


def test_other_remotes_are_not_github(tmp_path: Path) -> None:
    assert repo_from_remote(str(_git_project(tmp_path, "https://gitlab.example.test/acme/data.git"))) is None
    assert repo_from_remote(str(_git_project(tmp_path / "x", None))) is None


def _patch_provider(monkeypatch: pytest.MonkeyPatch, fake: Fake) -> None:
    monkeypatch.setattr(ci_cli, "GitHubProvider", lambda _url, _token: fake)


def test_cli_exit_codes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _patch_provider(monkeypatch, Fake({RULES: (200, _rule("checks"))}))
    assert main(["ci", "doctor", "--repo", REPO, "--branch", "main", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["verdict"] == ENFORCED
    _patch_provider(monkeypatch, Fake({RULES: (200, [])}))
    assert main(["ci", "doctor", "--repo", REPO, "--branch", "main"]) == EXIT_VALIDATION
    assert "not required: checks" in capsys.readouterr().out
    _patch_provider(monkeypatch, Fake({RULES: (403, None)}))
    assert main(["ci", "doctor", "--repo", REPO, "--branch", "main", "--json"]) == EXIT_CONFIG
    assert json.loads(capsys.readouterr().out)["verdict"] == NOT_VERIFIED


def test_cli_without_github_remote_is_not_verified(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _git_project(tmp_path, "https://gitlab.example.test/acme/data.git")
    assert main(["ci", "doctor", "--project", str(project), "--json"]) == EXIT_CONFIG
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == NOT_VERIFIED
    assert "--repo" in payload["reason"]


def test_cli_rejects_a_malformed_repo(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = Fake({})
    _patch_provider(monkeypatch, fake)
    for repo in ("../etc", "acme", "a/b/c"):
        assert main(["ci", "doctor", "--repo", repo]) == EXIT_USAGE
    assert fake.asked == []
    capsys.readouterr()
