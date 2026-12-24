"""The names a spec's work branch may carry, read in one place.

`plan/<id>-<handle>` is the default; a repository that declares `shared.git.branchNaming: semantic`,
or the same in `shared.gitConventions`, names it `<type>/<id>-<handle>` and writes
`<type>(<scope>): <text>`. A name led by a date (`docs/2026-12-17-note`) is no spec's. The
`spec-pointer` hook and the OpenCode guard, which import nothing of `cq`, repeat `BRANCH`'s prefix; a
test holds each equal."""
from __future__ import annotations

import re

TYPES = ("feat", "fix", "hotfix", "refactor", "perf", "docs", "test", "ci", "build", "chore",
         "style", "revert")
_TYPES = "|".join(TYPES)
_PREFIX = rf"(?:plan|{_TYPES})"
_NOT_DATE = r"(?!\d{4}-\d{2}-\d{2})"

# A whole branch name a spec's work may live on, as `rules.json` publishes it to the hooks.
BRANCH = rf"{_PREFIX}/{_NOT_DATE}\d+-.+"
_BRANCH_ID = re.compile(rf"({_PREFIX})/{_NOT_DATE}(\d+)-.+")
# `<type>(<scope>): `, the scope and the breaking mark optional.
SEMANTIC = rf"(?:{_TYPES})(?:\([^)]*\))?!?: "
_SEMANTIC_OWN = re.compile(SEMANTIC + r"(?:\d+(?:\.\d+)+ |conclude |record |merge \()")
# The merge subjects a provider or git writes, which name the branch merged.
PR_FROM_RE = re.compile(r"^Merge pull request #?(\d+) from (\S+?)(?: into \S+)?\s*$")
_MERGE_BRANCH_RE = re.compile(r"^Merge (?:remote-tracking )?branch '([^']+)'")


def branch_spec(branch: str | None) -> str | None:
    """The spec id a work branch carries, or None for any other name."""
    found = _BRANCH_ID.fullmatch(branch or "")
    return found[2] if found else None


def branch_type(branch: str | None) -> str | None:
    """The type a spec's work branch is named with (`plan`, `hotfix`, `feat`, …), or None for a
    branch that is no spec's. `hotfix` is the one cut from the primary under the integration flow."""
    found = _BRANCH_ID.fullmatch(branch or "")
    return found[1] if found else None


def _branch_of(subject: str) -> str:
    """The branch a merge's subject names; the text before `: ` for any other, which
    `branch_spec` reads as a spec's only when it is a work branch."""
    found = PR_FROM_RE.match(subject)
    if found:
        return found[2]
    found = _MERGE_BRANCH_RE.match(subject)
    return found[1] if found else subject.partition(": ")[0]


def merged_spec(subject: str) -> str | None:
    """The spec whose branch a merge's subject names: the inventory, the changelog draft and
    `cq specs find` read it here."""
    branch = _branch_of(subject)
    # GitHub writes `owner/branch`; a branch name may itself hold a slash.
    return branch_spec(branch) or branch_spec(branch.partition("/")[2])


def is_own_subject(subject: str, spec: str) -> bool:
    """Whether a commit subject may be the spec's own. The branch-prefixed one names the spec; the
    semantic one does not, so any that carries a task id or a cycle verb counts: the caller keeps
    what it cannot tell apart."""
    prefix = branch_spec(subject.partition(": ")[0])
    return prefix == str(spec) or bool(_SEMANTIC_OWN.match(subject))


def is_conclude(subject: str, branch: str) -> bool:
    """Whether a subject of `branch`'s own commits is the conclude's: `<branch>: conclude …`, the
    same over another branch of the same spec, or the semantic form on a type-prefixed branch."""
    if subject.startswith(f"{branch}: conclude "):
        return True
    spec = branch_spec(branch)
    if spec is None:
        return False
    prefix, _, text = subject.partition(": ")
    if text.startswith("conclude ") and branch_spec(prefix) == spec:
        return True
    return (not branch.startswith("plan/")
            and re.match(SEMANTIC + r"conclude [a-z]+: ", subject) is not None)
