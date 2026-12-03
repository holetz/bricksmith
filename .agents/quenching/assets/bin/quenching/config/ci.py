"""The `shared.ci` block: whether the quenching demands green CI before it merges.

`enforce` is `required` (the default: the merge needs every check green), `when-present` (a PR
with no check at all may merge, one with checks still needs them green) or `off` (a PR with no
check, or with checks still pending, may merge). A **red**, skipped-required or unreadable check
is refused under every value: the key only decides what to do when there is no check, or when a
check is still pending. Whatever relaxes the exigence puts the local gate in its place: the merge
then needs the gate record (`.quenching/gate/record.json`) that `scripts/verify_repo.sh` wrote for
the PR's head, with exit 0, scope `full` and a clean tree. A caller's own claim of a green gate proves nothing.

`integrationEnforce` takes the same values and applies only to a PR whose base is
`shared.git.integrationBranch`; unset, it inherits `enforce`. Only there may the gate record carry
the `affected` scope: a PR into any other base keeps `enforce` and a `full` record, so the
inheritance never relaxes the primary.

The keys live in the project layer only. It is read raw from the repository document, never from
the merged envelope, so a user or a local layer cannot widen what merges without proof. A value
the registry does not know falls back to `required` and is named in the warnings.
"""
from __future__ import annotations

import json
import os

ENFORCE = ("required", "when-present", "off")
DEFAULTS = {"enforce": "required"}
KEYS = ("enforce", "integrationEnforce")
FULL = ("full",)
INTEGRATION_SCOPES = ("full", "affected")
GATE_RECORD = os.path.join(".quenching", "gate", "record.json")
GATE_RECORD_SCHEMA = 1


def proven_exit(root: str, head: str | None, scopes: tuple[str, ...] = FULL) -> int | None:
    """The exit of the gate that ran on `head`, or `None` when no record proves it.

    The record is written only by `scripts/verify_repo.sh`: it must be readable, of the known
    schema, name exactly `head`, come from a clean tree, carry an integer exit and record one of
    `scopes`. By default only `full`: an `affected` run skips the coverage floor, the site and the
    integrations, so it stands in only for the integration branch's light CI (`exigence`);
    `unknown`, absent or any other scope proves nothing."""
    from quenching.common.config import find_repo_root

    if not head:
        return None
    try:
        with open(os.path.join(find_repo_root(root), GATE_RECORD), encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("schema") != GATE_RECORD_SCHEMA:
        return None
    exit_code = record.get("exit")
    if (record.get("head") != head or record.get("dirty") is not False
            or record.get("scope") not in scopes
            or not isinstance(exit_code, int) or isinstance(exit_code, bool)):
        return None
    return exit_code


def read(root: str) -> tuple[str, list[str]]:
    """`(enforce, warnings)` for the repository at `root`, from the project layer alone."""
    from quenching.common.config import find_repo_root, repository_document

    try:
        document = repository_document(find_repo_root(root))[0]
    except Exception as exc:  # an unreadable file fails closed: the default demands CI
        return DEFAULTS["enforce"], [f"shared.ci unreadable ({exc}); {DEFAULTS['enforce']} applies"]
    shared = document.get("shared") if isinstance(document, dict) else None
    block = shared.get("ci") if isinstance(shared, dict) else None
    if block is None:
        return DEFAULTS["enforce"], []
    if not isinstance(block, dict):
        return DEFAULTS["enforce"], ["shared.ci is not an object; required applies"]
    warnings = [f"shared.ci.{key} is not a known key; ignored" for key in block if key not in KEYS]
    value = block.get("enforce", DEFAULTS["enforce"])
    if value not in ENFORCE:
        warnings.append(f"shared.ci.enforce must be one of {', '.join(ENFORCE)}; required applies")
        value = DEFAULTS["enforce"]
    return value, warnings


def exigence(root: str, base: str | None) -> tuple[str, list[str], tuple[str, ...]]:
    """`(enforce, warnings, scopes)` for a PR into `base`, the base the provider reports.

    `base` equal to the project's `shared.git.integrationBranch` → `integrationEnforce` (else
    `enforce`) and a `full` or `affected` record; any other base, or one unreadable (`None`) →
    `enforce` and `full` alone."""
    from quenching.common.config import find_repo_root, repository_document

    mode, warnings = read(root)
    try:
        document = repository_document(find_repo_root(root))[0]
    except Exception:  # read() already failed closed and said why
        return mode, warnings, FULL
    shared = document.get("shared") if isinstance(document, dict) else None
    shared = shared if isinstance(shared, dict) else {}
    git = shared.get("git") if isinstance(shared.get("git"), dict) else {}
    integration = git.get("integrationBranch")
    if not base or not isinstance(integration, str) or base != integration.strip():
        return mode, warnings, FULL
    block = shared.get("ci") if isinstance(shared.get("ci"), dict) else {}
    value = block.get("integrationEnforce", mode)
    if value not in ENFORCE:
        warnings.append(f"shared.ci.integrationEnforce must be one of {', '.join(ENFORCE)}; "
                        f"shared.ci.enforce ({mode}) applies")
        value = mode
    return value, warnings, INTEGRATION_SCOPES


def judge(enforce: str, state: str, gate_exit: int | None) -> tuple[bool, str | None]:
    """`(accepted, reason)` for a PR whose checks read as `state`.

    `state` is `green`, `none` or `pending`; any other reading (red, skipped, unreadable) is the
    caller's own refusal and is never accepted here. `reason` is set only for the refusals this
    key owns: `no-checks`, `pending` and `gate-proof-required`."""
    if state == "green":
        return True, None
    if state not in ("none", "pending"):
        return False, None
    relaxed = enforce == "off" or (enforce == "when-present" and state == "none")
    if not relaxed:
        return False, "no-checks" if state == "none" else "pending"
    if gate_exit != 0:
        return False, "gate-proof-required"
    return True, None


def proof_message(enforce: str, state: str, scopes: tuple[str, ...] = FULL) -> str:
    if "affected" in scopes:
        return (f"CI is not required for this PR into the integration branch "
                f"(shared.ci.integrationEnforce={enforce}, checks {state}); the local gate "
                f"stands in for it: run scripts/verify_repo.sh on this PR's head, affected or "
                f"full; the merge reads its record ({GATE_RECORD}), never a declared --gate-exit")
    return (f"CI is not required for this PR (shared.ci.enforce={enforce}, checks {state}); "
            f"the full local gate stands in for it: run scripts/verify_repo.sh on this PR's head "
            f"with QUENCHING_TEST_SCOPE=full (an affected run proves nothing); the "
            f"merge reads its record ({GATE_RECORD}), never a declared --gate-exit")
