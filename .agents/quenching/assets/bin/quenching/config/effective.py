"""The effective configuration: every key with its value and the layer it came from.

Precedence, lowest to highest: `default` < `user` < `repository` < `branch`, with the `local`
layer (`.agents/quenching.local.json`) placed per key by its registry scope: a `machine` key's
local value wins over every file, an `either` key's only fills a key the repository leaves out,
and a `project` key's is ignored and named in `warnings`. The user and the
repository files are read raw, never through the merged envelope, because the merged result no
longer knows which file a key came from. The `branch` layer is the `quenching` branch's
`quenching.json`; it only counts when the repository declares `backend: git`, and only for
`BRANCH_CONFIG_KEYS`, exactly as `specs.config` reads it.
"""
from __future__ import annotations

from quenching.common.config import (DENYLIST_KEY, NAMESPACES, _load_local_layer,
                                     _load_user_layer, denylist_declaration, find_repo_root,
                                     repository_document)
from quenching.common.io import duplicate_keys_message
from quenching.config.autonomy import DEFAULTS as AUTONOMY_DEFAULTS, coerce as coerce_autonomy
from quenching.config.ci import DEFAULTS as CI_DEFAULTS, ENFORCE as CI_ENFORCE
from quenching.config.host import DEFAULTS as WORK_HOST_DEFAULTS
from quenching.config.schema import SLOTS, local_decision, registry_leaves, scope_of
from quenching.session.commands.context import BUDGETS
from quenching.session.cachebar import DEFAULTS as CACHE_BAR
from quenching.session.quotabar import DEFAULTS as QUOTA_BAR

# Namespace keys whose defaults live in code as data: the key is shown leaf by leaf, because the
# owning front completes a partial block leaf by leaf.
DEFAULT_BLOCKS = {("shared", "autonomy"): AUTONOMY_DEFAULTS,
                  ("shared", "worktreeSlots"): SLOTS, ("shared", "workHost"): WORK_HOST_DEFAULTS,
                  ("shared", "contextBudgets"): BUDGETS, ("shared", "cache"): CACHE_BAR,
                  ("shared", "quota"): QUOTA_BAR, ("shared", "ci"): CI_DEFAULTS,
                  ("shared", "portal"): {"brand": {"logo": None, "name": None, "accent": None}}}


def _read_repository(root: str) -> tuple[dict, dict]:
    document, found, refusal = repository_document(root)
    info = {"name": "repository", "path": found["path"], "present": found["present"],
            "unparseable": found["unparseable"], "provider": found["name"]}
    if found.get("duplicateKeys"):
        info["duplicateKeys"] = found["duplicateKeys"]
    if refusal:
        info["refusal"] = refusal["message"]
    return document or {}, info


def _branch_layer(root: str, repository: dict) -> tuple[dict, dict]:
    info = {"name": "branch", "path": "quenching:quenching.json", "present": False,
            "unparseable": None, "applies": repository.get("backend") == "git"}
    if not info["applies"]:
        return {}, info
    from quenching.specs.backends.git import branch_config, branch_elements  # deferred: git imports parse
    from quenching.specs.config import BRANCH_CONFIG_KEYS
    from quenching.specs.elements import unite
    values = branch_config(root)
    kept = {key: values[key] for key in BRANCH_CONFIG_KEYS if key in values}
    held = branch_elements(root, "milestone")[0]
    if held:                        # the milestone elements are part of the branch's list
        declared = (repository.get("specs") or {}).get("milestones")
        kept["milestones"] = unite(kept.get("milestones", declared), held)
    info["present"] = bool(values) or bool(held)
    return kept, info


def _leaves(prefix: str, value, defaults: dict):
    """Flatten a block onto the default tree's leaves."""
    for name, default in defaults.items():
        sub = value.get(name) if isinstance(value, dict) else None
        if isinstance(default, dict):
            yield from _leaves(f"{prefix}.{name}", sub, default)
        else:
            yield f"{prefix}.{name}", sub, default


def effective(root: str) -> dict:
    """The layers read and one row per effective key, sorted by key."""
    repository, repo_info = _read_repository(root)
    user = _load_user_layer()
    user_info = {"name": "user", "path": user["path"], "present": user["present"],
                 "unparseable": user["unparseable"]}
    branch, branch_info = _branch_layer(root, repository)

    declared: dict[str, tuple[object, str]] = {}   # "ns.key" -> (value, layer)
    for layer, source in (("user", user["namespaces"]), ("repository", repository)):
        for name in NAMESPACES:
            block = source.get(name)
            if isinstance(block, dict):
                for key, value in block.items():
                    if layer == "repository" and scope_of(f"{name}.{key}") == "private":
                        continue        # refused there, and its value never repeated: see below
                    declared[f"{name}.{key}"] = (value, layer)
    if "backend" in repository:
        declared["backend"] = (repository["backend"], "repository")
    for key, value in branch.items():
        declared[f"specs.{key}"] = (value, "branch")

    rows: dict[str, dict] = {}
    warnings: list[str] = []
    local = _load_local_layer(find_repo_root(root))
    for found in (user, repo_info, local):
        if found.get("duplicateKeys"):
            warnings.append(duplicate_keys_message(found["path"], found["duplicateKeys"]))
    if "shared.codex" in declared:
        # the Codex executor was removed: a leftover block is named, never refused, so the
        # doctor and the deploy of an already-installed target stay green for one version
        warnings.append("shared.codex is obsolete: the Codex executor was removed (ignored)")
        declared.pop("shared.codex")
    for (name, key), defaults in DEFAULT_BLOCKS.items():
        base = f"{name}.{key}"
        block, layer = declared.pop(base, (None, "default"))
        if (name, key) == ("shared", "autonomy"):
            checked, found = coerce_autonomy(block)
            warnings.extend(found)
            if isinstance(block, dict):
                block = {leaf: given for leaf, given in block.items() if checked.get(leaf) == given}
        if (name, key) == ("shared", "ci"):
            # a project key: only the repository file counts, and a bad value never relaxes
            if layer == "user":
                warnings.append("user layer: shared.ci is a project key (ignored)")
                block, layer = None, "default"
            elif isinstance(block, dict) and block.get("enforce", "required") not in CI_ENFORCE:
                warnings.append("shared.ci.enforce must be one of "
                                f"{', '.join(CI_ENFORCE)}; required applies")
                block = None
        for leaf, given, default in _leaves(base, block, defaults):
            rows[leaf] = ({"key": leaf, "value": given, "source": layer} if given is not None
                          else {"key": leaf, "value": default, "source": "default"})
    # every other block is cut at registry granularity, so a reader finds a nested key by its name
    for key, (value, layer) in declared.items():
        for leaf, given in registry_leaves({key: value}):
            rows[leaf] = {"key": leaf, "value": given, "source": layer}
    if branch_info["applies"]:
        from quenching.specs.backends.git import refused_read
        refused = refused_read(root)
        if refused:
            warnings.append(refused["message"])
    local_info = {"name": "local", "path": local["path"], "present": local["present"],
                  "unparseable": local["unparseable"]}
    for key, value in registry_leaves(local["namespaces"]):
        declared_here = rows.get(key, {}).get("source") in ("repository", "branch")
        ok, why = local_decision(key, declared_here)
        if ok:
            rows[key] = {"key": key, "value": value, "source": "local"}
        elif why:
            warnings.append(f"local layer: {why} (ignored)")
    denylist = denylist_declaration(root)
    if denylist and denylist["layer"] == "repository":
        warnings.append(f"{DENYLIST_KEY} is a private key and the versioned file declares it; every "
                        f"store write is refused until `cq config unset {DENYLIST_KEY} --layer project`")
    elif denylist and denylist["layer"] == "local" and "value" in denylist:
        # from a linked worktree the layer that answers may be the primary checkout's
        rows[DENYLIST_KEY] = {"key": DENYLIST_KEY, "value": denylist["value"], "source": "local",
                              "path": denylist["path"]}
    return {"layers": [{"name": "default", "path": None, "present": True, "unparseable": None},
                       user_info, repo_info, local_info, branch_info],
            "values": [rows[key] for key in sorted(rows)], "warnings": warnings}
