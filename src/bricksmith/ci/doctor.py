"""Ask the hosting provider whether the gate's checks are required on the protected branch.

GitHub is the only provider. Every question is a read-only GET sent through
:data:`bricksmith._http.OPENER`, which never follows a redirect, so the token reaches the configured API host only.
A baseline that cannot be read is ``not_verified`` with the reason, never ``enforced``.
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urlsplit

from bricksmith._http import OPENER
from bricksmith.errors import UsageError

if TYPE_CHECKING:
    from collections.abc import Sequence

ENFORCED = "enforced"
NOT_ENFORCED = "not_enforced"
NOT_VERIFIED = "not_verified"
DEFAULT_CHECKS = ("checks",)
DEFAULT_API_URL = "https://api.github.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_REMOTE = re.compile(
    r"^(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)(?P<repo>[^/]+/[^/]+?)(?:\.git)?/?$"
)
_OK = 200
_NOT_FOUND = 404
_DENIED = frozenset({401, 403})
_TIMEOUT = 20.0


class Provider(Protocol):
    """One read-only GET that returns the status and the decoded JSON body (``None`` when it has none)."""

    def get(self, path: str) -> tuple[int, Any]:
        """Return ``(status, body)``; an HTTP error status is returned, a network failure raises ``OSError``."""
        ...


@dataclass(frozen=True)
class GateReport:
    """The verdict, the contexts compared and, when it is not ``enforced``, why."""

    verdict: str
    repo: str
    branch: str
    expected: tuple[str, ...]
    required: tuple[str, ...]
    missing: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Return the report as a plain mapping."""
        return {
            "verdict": self.verdict,
            "repo": self.repo,
            "branch": self.branch,
            "expected": list(self.expected),
            "required": list(self.required),
            "missing": list(self.missing),
            "reason": self.reason,
        }

    def to_text(self) -> str:
        """Return the report as readable lines."""
        lines = [f"{self.verdict}: {self.repo}@{self.branch or '?'}"]
        lines.append(f"expected checks: {', '.join(self.expected) or '-'}")
        lines.append(f"required by the provider: {', '.join(self.required) or '-'}")
        if self.missing:
            lines.append(f"not required: {', '.join(self.missing)}")
        if self.reason:
            lines.append(self.reason)
        return "\n".join(lines)


class GitHubProvider:
    """The GitHub REST API over the shared non-following opener."""

    def __init__(self, api_url: str, token: str | None) -> None:
        """Keep the API base (https only, so the token never travels in clear) and the optional token."""
        parts = urlsplit(api_url)
        if parts.scheme != "https" or not parts.hostname:
            msg = "--api-url must be an https URL"
            raise UsageError(msg)
        self._base = api_url.rstrip("/")
        self._token = token

    def get(self, path: str) -> tuple[int, Any]:
        """Send one GET; an HTTP error status is returned with no body."""
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(self._base + path, headers=headers, method="GET")  # noqa: S310 - https is enforced above
        try:
            with OPENER.open(request, timeout=_TIMEOUT) as response:
                return int(response.status), json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return int(error.code), None
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ValueError) as error:
            msg = f"cannot read the provider answer: {type(error).__name__}"
            raise OSError(msg) from error


def repo_from_remote(project: str) -> str | None:
    """Return ``owner/name`` of the project's ``origin`` when it is a github.com remote, else ``None``."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", project, "remote", "get-url", "origin"],  # noqa: S607 - git on PATH
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    found = _REMOTE.match(done.stdout.strip())
    return found.group("repo") if found else None


def check_repo_name(repo: str) -> str:
    """Return ``repo`` when it is ``owner/name``; refuse anything else before it reaches a URL."""
    if not _REPO.match(repo) or any(set(part) == {"."} for part in repo.split("/")):
        msg = "--repo must look like owner/name"
        raise UsageError(msg)
    return repo


def _contexts_from_rules(body: object) -> set[str] | None:
    if not isinstance(body, list):
        return None
    found: set[str] = set()
    for rule in body:
        if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
            params = rule.get("parameters")
            checks = params.get("required_status_checks") if isinstance(params, dict) else None
            for check in checks if isinstance(checks, list) else []:
                if isinstance(check, dict) and isinstance(check.get("context"), str):
                    found.add(check["context"])
    return found


def _contexts_from_protection(body: object) -> set[str] | None:
    if not isinstance(body, dict):
        return None
    found = {c for c in body.get("contexts") or [] if isinstance(c, str)}
    for check in body.get("checks") or []:
        if isinstance(check, dict) and isinstance(check.get("context"), str):
            found.add(check["context"])
    return found


def _report(
    verdict: str, target: tuple[str, str], expected: Sequence[str], required: set[str], reason: str
) -> GateReport:
    wanted = tuple(dict.fromkeys(expected))
    missing = tuple(name for name in wanted if name not in required)
    return GateReport(verdict, target[0], target[1], wanted, tuple(sorted(required)), missing, reason)


def _default_branch(provider: Provider, repo_path: str, repo: str) -> tuple[str | None, str]:
    status, body = provider.get(repo_path)
    name = body.get("default_branch") if isinstance(body, dict) else None
    if status == _OK and isinstance(name, str) and name:
        return name, ""
    return None, f"cannot read the default branch of {repo} (HTTP {status}); set GITHUB_TOKEN or pass --branch"


def _classic(status: int, body: object, expected: Sequence[str], required: set[str]) -> tuple[set[str], str]:
    """Merge the classic protection answer into ``required``; the second item is a not-verified reason or empty."""
    if status == _OK:
        classic = _contexts_from_protection(body)
        if classic is None:
            return required, "the branch protection answer is not in the expected shape"
        return required | classic, ""
    if status in _DENIED and not set(expected) <= required:
        return required, (
            "the rules do not cover every check and the classic branch protection needs a token with repository "
            f"administration read access (HTTP {status})"
        )
    if status not in {_NOT_FOUND, *_DENIED}:
        return required, f"cannot read the branch protection (HTTP {status})"
    return required, ""


def check_gate(provider: Provider, repo: str, branch: str | None, expected: Sequence[str]) -> GateReport:
    """Return whether every expected check is required on ``branch`` (default: the repository's default branch)."""
    repo_path = "/repos/" + "/".join(quote(part, safe="") for part in repo.split("/"))
    try:
        if branch is None:
            branch, reason = _default_branch(provider, repo_path, repo)
            if branch is None:
                return _report(NOT_VERIFIED, (repo, ""), expected, set(), reason)
        target = (repo, branch)
        branch_path = quote(branch, safe="")
        status, body = provider.get(f"{repo_path}/rules/branches/{branch_path}")
        rules = _contexts_from_rules(body) if status == _OK else None
        if rules is None:
            reason = (
                f"cannot read the branch rules of {repo}@{branch} (HTTP {status}); set GITHUB_TOKEN with read access"
            )
            return _report(NOT_VERIFIED, target, expected, set(), reason)
        status, body = provider.get(f"{repo_path}/branches/{branch_path}/protection/required_status_checks")
    except OSError as error:
        return _report(NOT_VERIFIED, (repo, branch or ""), expected, set(), str(error))
    required, reason = _classic(status, body, expected, set(rules))
    if reason:
        return _report(NOT_VERIFIED, target, expected, required, reason)
    report = _report(ENFORCED, target, expected, required, "")
    if report.missing:
        reason = "the gate runs in CI but the provider does not require it to merge"
        return _report(NOT_ENFORCED, target, expected, required, reason)
    return report
