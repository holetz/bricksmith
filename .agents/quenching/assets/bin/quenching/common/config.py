"""Read the repository-wide configuration envelope.

The file is shared by every front, while each namespace remains owned by its adapter. This
module only discovers the configuration home, parses the envelope and derives the provider; it
does not interpret a front's values.
"""
from __future__ import annotations

import json
import os
from typing import Protocol

from quenching.common.git import _git, read_remote_url, remember_remote_url, remembered_remote_url
from quenching.common.remote import (alias_provider, azure_undetected, declared_provider, host_provider,
                                     remote_host as _remote_host)
from quenching.common.output import shell_line
from quenching.common.io import duplicate_keys_message, loads_noting_duplicates, read_text, write_text
from quenching.common.paths import native_path


CONFIG_FILE = os.path.join(".agents", "quenching.json")
# The home before the generic `.agents/` layer: while it exists it is the file read, exactly as
# before the layer existed, so an upgrade never swaps a repository onto a stale `.agents/` copy;
# `migrate` is what moves it, and a home beside it is reported as shadowed.
CLAUDE_CONFIG_FILE = os.path.join(".claude", "quenching.json")
CONFIG_FILES = (CONFIG_FILE, CLAUDE_CONFIG_FILE)
LEGACY_CONFIG_FILE = "config.json"
USER_CONFIG_ENV = "QUENCHING_USER_CONFIG"
LOCAL_CONFIG_FILE = os.path.join(".agents", "quenching.local.json")
NAMESPACES = ("shared", "specs", "ops", "proof", "delivery")
PROVIDER_ENV = "QUENCHING_CONFIG_PROVIDER"
DEFAULT_PROVIDER = "file"

# `find_repo_root`'s git answer per directory: a repository's top does not move under a running
# process, and one `git rev-parse` per call is ~50 ms on Windows. Only a found top is kept.
_TOPLEVEL: dict[str, str] = {}

# Root-level keys accepted by the pre-envelope format. They are diagnostic-only now: a front
# adapter must refuse to interpret them because doing so makes a half-migrated repository look
# healthy while one namespace silently wins over another.
LEGACY_KEYS = frozenset({
    "worktreeSetup", "sharedPaths", "specsBranch", "azureStates", "hooks", "profiles",
    "azurePlacement", "azureColumns", "subjects", "tagCatalog", "workItemTypes",
    "fanoutMinComplexity", "opsRoot", "router", "registry", "proofRoot", "layers",
    "measuredRoots", "proofExclusions", "ratchetPath", "gitConventions",
})

LEGACY_DESTINATIONS = {
    "worktreeSetup": "shared",
    "sharedPaths": "shared",
    "hooks": "shared",
    "profiles": "shared",
    "gitConventions": "shared",
    "specsBranch": "specs",
    "azureStates": "specs",
    "azurePlacement": "specs",
    "azureColumns": "specs",
    "subjects": "specs",
    "tagCatalog": "specs",
    "workItemTypes": "specs",
    "fanoutMinComplexity": "specs",
    "opsRoot": "ops",
    "router": "ops",
    "registry": "ops",
    "proofRoot": "proof",
    "layers": "proof",
    "measuredRoots": "proof",
    "proofExclusions": "proof",
    "ratchetPath": "proof",
}


def posix_path(path):
    """A file path as a cq JSON payload carries it: POSIX separators on every platform."""
    return path.replace(os.sep, "/") if isinstance(path, str) else path


def config_path(repo_root: str) -> str:
    """The configuration file a repository is read from: the legacy file while it exists, else
    the home, which is also where a writer creates one."""
    legacy = os.path.join(repo_root, CLAUDE_CONFIG_FILE)
    return legacy if os.path.isfile(legacy) else os.path.join(repo_root, CONFIG_FILE)


def config_name(path: str | None) -> str:
    """The name a message gives the configuration file at `path`: the legacy one when it is that file.
    A provider other than `file` may answer with no path; the home is the name then."""
    legacy = (posix_path(path) or "").endswith(posix_path(CLAUDE_CONFIG_FILE))
    return CLAUDE_CONFIG_FILE if legacy else CONFIG_FILE


def config_name_for(root: str) -> str:
    """`config_name` of the file the repository holding `root` is read from."""
    return config_name(config_path(find_repo_root(root)))


def shadowed_config_path(repo_root: str) -> str | None:
    """The home nobody reads, when the legacy file still exists beside it."""
    home = os.path.join(repo_root, CONFIG_FILE)
    if os.path.isfile(home) and os.path.isfile(os.path.join(repo_root, CLAUDE_CONFIG_FILE)):
        return home
    return None


class ConfigProvider(Protocol):
    """Where the repository layer of the configuration comes from.

    `read` returns `(document, info)`: the parsed repository envelope, or `None` when there is
    none or it could not be parsed, and `{name, path, present, unparseable}` describing the read,
    plus `duplicateKeys` where the provider can tell a key was declared twice.
    A provider only changes the origin of the document; the merge with the user layer, the legacy
    refusal and the meaning of every namespace stay in `load_config` and in each front.
    """

    name: str

    def read(self, repo_root: str) -> tuple[dict | None, dict]: ...


class FileProvider:
    """The file read: the legacy `.claude/quenching.json` at the repository root while it
    exists, else `.agents/quenching.json`."""

    name = "file"

    def read(self, repo_root: str) -> tuple[dict | None, dict]:
        path = config_path(repo_root)
        info = {"name": self.name, "path": path, "present": os.path.isfile(path),
                "unparseable": None, "shadowedPath": shadowed_config_path(repo_root)}
        if not info["present"]:
            return None, info
        try:
            obj, info["duplicateKeys"] = loads_noting_duplicates(read_text(path) or "")
        except json.JSONDecodeError as exc:
            info["unparseable"] = str(exc)
            return None, info
        if not isinstance(obj, dict):
            info["unparseable"] = f"top level is {type(obj).__name__}, not an object"
            return None, info
        return obj, info


_PROVIDERS: dict[str, ConfigProvider] = {DEFAULT_PROVIDER: FileProvider()}


def register_provider(provider: ConfigProvider) -> None:
    """Make `provider` selectable by `QUENCHING_CONFIG_PROVIDER=<provider.name>`."""
    _PROVIDERS[provider.name] = provider


def unregister_provider(name: str) -> None:
    """Drop a registered provider; the `file` provider cannot be dropped."""
    if name != DEFAULT_PROVIDER:
        _PROVIDERS.pop(name, None)


def active_provider() -> tuple[ConfigProvider | None, dict | None]:
    """The provider `QUENCHING_CONFIG_PROVIDER` names (absent means `file`), or the exit-2
    refusal naming the registered ones. An unknown name never falls back to the file."""
    name = (os.environ.get(PROVIDER_ENV) or "").strip() or DEFAULT_PROVIDER
    provider = _PROVIDERS.get(name)
    if provider is not None:
        return provider, None
    return None, {
        "code": "cq-config-provider-unknown",
        "exit": 2,
        "provider": name,
        "registered": sorted(_PROVIDERS),
        "message": f"{PROVIDER_ENV}={name} names no configuration provider; "
                   f"registered: {', '.join(sorted(_PROVIDERS))}",
        "remedy": f"unset {PROVIDER_ENV} to read {CONFIG_FILE} (or {CLAUDE_CONFIG_FILE}, which wins "
                  "while it exists), or name a registered provider",
    }


def personal_layers(root: str) -> list[dict]:
    """The namespaces the user and the local layers declare, raw: one person's on one machine."""
    return [_load_user_layer()["namespaces"],
            _load_local_layer(find_repo_root(root))["namespaces"]]


def repository_document(root: str) -> tuple[dict | None, dict, dict | None]:
    """The repository layer raw, through the active provider: `(document, info, refusal)`.

    For the readers that need the repository's own declaration before any merge. An unknown
    provider yields no document and the refusal; it never reads the file instead.
    """
    provider, refusal = active_provider()
    if provider is None:
        return None, {"name": None, "path": None, "present": False, "unparseable": None}, refusal
    document, info = provider.read(find_repo_root(root))
    return document, info, None


# Embedded submodules git already named, `(top, config holder)`: `belongs_to` asks git for those.
_MEMBERS: set[tuple[str, str]] = set()


def _is_repository_top(path: str) -> bool:
    """Whether a git repository starts at `path`: a checkout, or a git directory itself."""
    return os.path.lexists(os.path.join(path, ".git")) or (
        os.path.isfile(os.path.join(path, "HEAD")) and os.path.isdir(os.path.join(path, "objects"))
        and os.path.isdir(os.path.join(path, "refs")))


def _config_home(start: str) -> tuple[str | None, str | None, str | None]:
    """`(home, top, outer)` walking up from `start`: the directory whose configuration governs it,
    the top of the first repository on the way, and the directory of a configuration found above
    that top when it governs another repository (`home` is None then)."""
    current, top = os.path.abspath(start), None
    while True:
        if any(os.path.isfile(os.path.join(current, name)) for name in CONFIG_FILES):
            if top is None or (top, current) in _MEMBERS:
                return current, top, None
            from quenching.common.checkouts import belongs_to   # only a crossed top pays for it
            if belongs_to(top, current):
                _MEMBERS.add((top, current))
                return current, top, None
            return None, top, current
        if top is None and _is_repository_top(current):
            top = current
        parent = os.path.dirname(current)
        if parent == current:
            return None, top, None
        current = parent


def enclosing_repository(root: str) -> tuple[str, str] | None:
    """`(repository, enclosing)` when the repository holding `root` declares no configuration and
    sits inside another one that does; None otherwise."""
    _, top, outer = _config_home(root)
    if not top or not outer:
        return None
    from quenching.common.checkouts import _checkout_root
    holder = _checkout_root(outer)
    return (top, holder) if holder else None


def find_repo_root(specs_root: str) -> str:
    """The directory whose configuration governs `specs_root`, else the top of its repository.

    A linked worktree inside the checkout, or a submodule, without a configuration of its own uses
    the repository it belongs to; a worktree beside the checkout reads only its own copy of the
    file. The search never leaves a repository nested inside an unrelated one."""
    home, nested, outer = _config_home(specs_root)
    if home:
        return home
    if nested and outer:
        return nested
    start = os.path.abspath(specs_root)
    top = _TOPLEVEL.get(start)
    if top is None and os.path.isdir(specs_root) and not os.environ.get("GIT_DIR") \
            and not os.environ.get("GIT_WORK_TREE"):
        # The nearest ancestor holding `.git` (a directory, or the file of a worktree) is the
        # work tree's top: no process needed to learn what the file system already says.
        walk = start
        while True:
            if os.path.exists(os.path.join(walk, ".git")):
                top = _TOPLEVEL[start] = walk
                break
            up = os.path.dirname(walk)
            if up == walk:
                break
            walk = up
        if top is None and not (os.path.isdir(os.path.join(start, "objects"))
                                and os.path.isfile(os.path.join(start, "HEAD"))):
            # No `.git` above and not a bare repository: git has no work tree to name here.
            return os.path.dirname(start)
    if top is None and os.path.isdir(specs_root):
        top = _git(specs_root, "rev-parse", "--show-toplevel").strip()
        if top:
            # git prints `C:/x` on Windows; the cache keeps the native form, so a hit is native too.
            top = _TOPLEVEL[start] = native_path(top)
    if top:
        return native_path(top)
    return os.path.dirname(start)


def detect_provider(root: str) -> tuple[str | None, str | None]:
    """Derive the provider from the repository's origin URL."""
    repo = find_repo_root(root)
    remote = read_remote_url(repo, "origin")
    if not remote:
        return None, None
    remember_remote_url(repo, "origin", remote)
    host = _remote_host(remote)
    return host_provider(host), host


def origin_remote(root: str) -> str:
    """The `origin` URL of the repository holding `root`, or an empty string."""
    repo = find_repo_root(root)
    return (remembered_remote_url(repo, "origin")
            or _git(repo, "remote", "get-url", "origin").strip())


def declared_backend(root: str) -> object:
    """The root `backend` as the repository declares it, or None."""
    return (repository_document(root)[0] or {}).get("backend")


def declared_alias_provider(root: str) -> str | None:
    """The provider `backend` declares for an `origin` whose host is an SSH alias, or None."""
    return declared_provider(origin_remote(root), declared_backend(root))


def alias_remedy(root: str, backend: object = None) -> str:
    """The key that resolves an unrecognized SSH host of `origin`; empty when it is not one."""
    shape = alias_provider(origin_remote(root))
    if shape is None:
        return ""
    name = config_name_for(root)
    if backend != "git":
        return f'if the host of origin is an SSH alias, declare `"backend": "{shape}"` in {name}'
    if shape == "github":
        return ("if the host of origin is an SSH alias, declare "
                f'`"specs": {{"card": {{"provider": "github"}}}}` in {name}')
    return "if the host of origin is an SSH alias, use `ssh.dev.azure.com` as its host"


def azure_detect(root: str) -> list[str]:
    """`--detect=true`, or the organization read from an `origin` whose host `az` does not
    recognize, where it would answer from the machine's default organization."""
    found = azure_undetected(origin_remote(root))
    return ["--detect=false", f"--organization={found[0]}"] if found else ["--detect=true"]


def azure_repository(root: str) -> list[str]:
    """`azure_detect` for the verbs that also take a project and a repository."""
    found = azure_undetected(origin_remote(root))
    return azure_detect(root) + ([f"--project={found[1]}", f"--repository={found[2]}"]
                                 if found else [])


class GitFlowRefusal(Exception):
    """A declared branch flow that cannot resolve, carried to the CLI boundary as an exit-2
    refusal already built (`err`), the shape `BackendRefusal` uses."""

    def __init__(self, err: dict) -> None:
        super().__init__(err["message"])
        self.err = err


def _declaring_file(cfg: dict) -> str:
    """The file that declares `shared.git`: the repository's, else the user layer's."""
    path = cfg.get("path") or CONFIG_FILE
    user = cfg.get("userConfig") or {}
    if "git" not in (user.get("keys") or {}).get("shared", ()):
        return path
    try:
        own = "git" in json.loads(read_text(path) or "")["shared"]
    except (ValueError, KeyError, TypeError):
        own = False
    return path if own else user["path"]


def _invalid_value(cfg: dict, key: str, expected: str, value) -> GitFlowRefusal:
    key, path = f"shared.git.{key}", _declaring_file(cfg)
    return GitFlowRefusal({
        "code": "git-config-value-invalid", "exit": 2, "key": key, "expected": expected,
        "config": path, "message": f"{path}: `{key}` must be {expected}, not {json.dumps(value)}",
        "remedy": f"fix `{key}` in {path}, or remove it for the default"})


def declared_flow(cfg: dict) -> tuple[str | None, str | None]:
    """`(integrationBranch, releaseBranch)` declared under `shared.git`, each `None` when absent."""
    shared = cfg.get("shared") if isinstance(cfg, dict) else None
    block = shared.get("git") if isinstance(shared, dict) else None
    if not isinstance(block, dict):
        return None, None

    def pick(key: str) -> str | None:
        value = block.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    return pick("integrationBranch"), pick("releaseBranch")


PROMOTIONS = ("merge", "selective")


def _git_block(cfg: dict) -> dict:
    shared = cfg.get("shared") if isinstance(cfg, dict) else None
    block = shared.get("git") if isinstance(shared, dict) else None
    return block if isinstance(block, dict) else {}


def declared_promotion(cfg: dict) -> str:
    """`shared.git.promotion`, `merge` when absent, null or blank; any other value outside
    `PROMOTIONS` raises `GitFlowRefusal` (`git-config-value-invalid`)."""
    value = _git_block(cfg).get("promotion")
    if value is None or (isinstance(value, str) and not value.strip()):
        return "merge"
    if not isinstance(value, str) or value.strip() not in PROMOTIONS:
        raise _invalid_value(cfg, "promotion", "the text `merge` or `selective`", value)
    return value.strip()


def check_flow_branches(cfg: dict) -> None:
    """Raise `GitFlowRefusal` (`git-config-value-invalid`) on a `shared.git.integrationBranch` or
    `releaseBranch` that is not text; `declared_flow` would read it as undeclared."""
    for key in ("integrationBranch", "releaseBranch"):
        value = _git_block(cfg).get(key)
        if value is not None and not isinstance(value, str):
            raise _invalid_value(cfg, key, "a branch name (text)", value)


def declared_generated(cfg: dict) -> tuple[list[str], str | None]:
    """`(shared.git.generated globs, shared.git.regenerate command or None)`."""
    block = _git_block(cfg)
    globs = block.get("generated")
    globs = [g.strip() for g in globs if isinstance(g, str) and g.strip()] \
        if isinstance(globs, list) else []
    command = block.get("regenerate")
    return globs, (command.strip() if isinstance(command, str) and command.strip() else None)


def declared_hotfix_preflight(cfg: dict) -> tuple[list[dict], list[str]]:
    """`shared.git.hotfix.preflight` as `([{paths, run}], malformed)`: an entry that cannot judge
    is named in `malformed`, never dropped in silence."""
    key = "shared.git.hotfix"
    block = _git_block(cfg).get("hotfix")
    if block is None:
        return [], []
    listed = block.get("preflight", []) if isinstance(block, dict) else None
    if not isinstance(listed, list):
        return [], [f"{key} is not an object with a `preflight` list"]
    entries, malformed = [], []
    for index, item in enumerate(listed):
        paths = item.get("paths") if isinstance(item, dict) else None
        run = item.get("run") if isinstance(item, dict) else None
        if (isinstance(paths, list) and paths and all(isinstance(g, str) and g.strip() for g in paths)
                and isinstance(run, str) and run.strip()):
            entries.append({"paths": [g.strip() for g in paths], "run": run.strip()})
        else:
            malformed.append(f"{key}.preflight[{index}] needs `paths` (globs) and `run` (a command)")
    return entries, malformed


def resolve_promotion(cfg: dict, flow: dict) -> str:
    """The promotion mode under the resolved `flow`; `selective` under trunk raises
    `GitFlowRefusal` (`git-promotion-needs-integration`)."""
    promotion = declared_promotion(cfg)
    if promotion == "selective" and flow.get("flow") != "integration":
        raise GitFlowRefusal({
            "code": "git-promotion-needs-integration", "exit": 2,
            "base": flow.get("base"), "releaseBranch": flow.get("releaseBranch"),
            "message": "shared.git.promotion is `selective`, which needs the integration flow; "
                       "shared.git.integrationBranch is not declared",
            "remedy": "declare shared.git.integrationBranch, or drop shared.git.promotion "
                      "(the trunk flow has nothing to promote)"})
    return promotion


def _branch_chain(origin_head: str | None, init_default: str | None) -> str:
    return origin_head or init_default or "main"


def resolve_flow(cfg: dict, origin_head: str | None, init_default: str | None,
                 integration_exists: bool | None = None) -> dict:
    """The base a spec is cut from and the primary a release lands on, from git facts already read.

    Trunk (no `shared.git.integrationBranch`): base and primary are one branch,
    `releaseBranch` when declared, else `origin/HEAD -> init.defaultBranch -> main`.
    Integration: the base is the declared integration branch and the primary is `releaseBranch`,
    else the same chain. A primary equal to the integration branch, or an integration branch
    `origin` does not carry (`integration_exists is False`), raises `GitFlowRefusal`;
    `None` means the caller could not tell and refuses nothing. A branch key that is not text
    raises it too.
    """
    check_flow_branches(cfg)
    integration, release = declared_flow(cfg)
    primary = release or _branch_chain(origin_head, init_default)
    if not integration:
        return {"flow": "trunk", "base": primary, "releaseBranch": primary}
    if primary == integration:
        raise GitFlowRefusal({
            "code": "git-flow-collision", "exit": 2, "base": integration, "releaseBranch": primary,
            "message": f"shared.git.integrationBranch and the primary branch are both "
                       f"`{integration}`; the integration flow needs two branches",
            "remedy": "declare shared.git.releaseBranch as the branch releases land on, "
                      "different from the integration branch"})
    if integration_exists is False:
        raise GitFlowRefusal({
            "code": "git-flow-branch-missing", "exit": 2, "base": integration,
            "releaseBranch": primary,
            "message": f"shared.git.integrationBranch is `{integration}`, which origin does not carry",
            "remedy": "create it from the primary (`"
                      + shell_line(["git", "push", "origin",
                                    f"origin/{primary}:refs/heads/{integration}"])
                      + "`) or `git fetch origin` "
                      "when it already exists"})
    return {"flow": "integration", "base": integration, "releaseBranch": primary}


def infer_base_branch(cfg: dict, origin_head: str | None, init_default: str | None) -> str:
    """The base branch of an unstamped spec: `resolve_flow`'s `base`, without the existence check."""
    return resolve_flow(cfg, origin_head, init_default)["base"]


def infer_release_branch(cfg: dict, origin_head: str | None, init_default: str | None) -> str:
    """The primary branch a release lands on: `resolve_flow`'s `releaseBranch`."""
    return resolve_flow(cfg, origin_head, init_default)["releaseBranch"]


def _migration_refusal(path: str, obj: dict, legacy_keys: list[str]) -> dict | None:
    """Describe the exit-2 refusal for a flat or mixed pre-envelope document."""
    if not legacy_keys:
        return None
    destinations = [
        {"key": key, "namespace": LEGACY_DESTINATIONS[key]}
        for key in legacy_keys
    ]
    shape = "mixed" if any(name in obj for name in NAMESPACES) else "flat"
    moved = ", ".join(f"`{row['key']}` → `{row['namespace']}`" for row in destinations)
    return {
        "code": "sp-config-unscoped",
        "exit": 2,
        "config": path,
        "shape": shape,
        "keys": legacy_keys,
        "destinations": destinations,
        "message": f"{config_name(path)} uses {shape} legacy configuration: {moved}; "
                   "the front refuses to read unscoped declarations",
        "remedy": f"move every listed key into its destination namespace in {config_name(path)}; "
                  "do not mix flat and namespaced declarations",
    }


def user_config_path() -> str:
    """The user layer's file: `$QUENCHING_USER_CONFIG`, else `~/.config/quenching/config.json`."""
    override = os.environ.get(USER_CONFIG_ENV)
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), ".config", "quenching", "config.json")


def _load_user_layer() -> dict:
    """Read the user layer: the same envelope, namespaces only.

    The root `backend` and the pre-envelope flat keys describe one repository, so they are
    ignored here and listed in `ignoredKeys`. An unreadable file is reported, never fatal.
    """
    path = user_config_path()
    out = {"path": path, "present": os.path.isfile(path), "unparseable": None,
           "namespaces": {}, "ignoredKeys": []}
    if not out["present"]:
        return out
    try:
        obj, out["duplicateKeys"] = loads_noting_duplicates(read_text(path) or "")
    except json.JSONDecodeError as exc:
        out["unparseable"] = str(exc)
        return out
    if not isinstance(obj, dict):
        out["unparseable"] = f"top level is {type(obj).__name__}, not an object"
        return out
    for key, value in obj.items():
        if key in NAMESPACES and isinstance(value, dict):
            out["namespaces"][key] = value
        else:
            out["ignoredKeys"].append(key)
    out["ignoredKeys"].sort()
    return out


def local_config_path(repo_root: str) -> str:
    """The local layer: this repository on this machine, kept out of git."""
    return os.path.join(repo_root, LOCAL_CONFIG_FILE)


def _load_local_layer(repo_root: str) -> dict:
    """Read `.agents/quenching.local.json`: namespaces only, an unreadable file reported."""
    path = local_config_path(repo_root)
    out = {"path": path, "present": os.path.isfile(path), "unparseable": None, "namespaces": {}}
    if not out["present"]:
        return out
    try:
        obj, out["duplicateKeys"] = loads_noting_duplicates(read_text(path) or "")
    except json.JSONDecodeError as exc:
        out["unparseable"] = str(exc)
        return out
    if not isinstance(obj, dict):
        out["unparseable"] = f"top level is {type(obj).__name__}, not an object"
        return out
    out["namespaces"] = {k: v for k, v in obj.items() if k in NAMESPACES and isinstance(v, dict)}
    out["ignoredKeys"] = sorted(k for k in obj if k not in out["namespaces"])
    return out


def layer_warnings(repo_root: str) -> list[str]:
    """One warning for each of the user and local layer files that cannot be read or declares a
    key twice, and one for a declared private denylist that store writes would refuse."""
    out = []
    for layer in (_load_user_layer(), _load_local_layer(repo_root)):
        if layer["unparseable"]:
            out.append(f"{layer['path']} cannot be read, so nothing in it applies: "
                       f"{layer['unparseable']}")
        elif layer.get("duplicateKeys"):
            out.append(duplicate_keys_message(layer["path"], layer["duplicateKeys"]))
    if denylist_declaration(repo_root):
        from quenching.common.leak import DenylistRefused, denylist_patterns   # it imports this module
        try:
            denylist_patterns(repo_root)
        except DenylistRefused as refused:
            out.append(str(refused))
    return out


# The one key of scope `private`: it names a file that must not be named in a commit.
DENYLIST_KEY = "shared.denylistFile"


def denylist_declaration(root: str) -> dict | None:
    """The layer that names this repository's private denylist, or None: `{layer, path, value}`.

    The versioned file is answered first and with no `value`, because its reader refuses it. Then
    the local layer, the primary checkout's (a linked worktree has no copy of it) and the user's.
    `unparseable` is a layer that cannot be read and cites the key."""
    space, name = DENYLIST_KEY.split(".")
    repo = find_repo_root(root)
    document, info, _refusal = repository_document(root)
    block = (document or {}).get(space)
    if isinstance(block, dict) and name in block:
        return {"layer": "repository", "path": info.get("path")}
    layers = [("local", _load_local_layer(repo))]
    from quenching.common.checkouts import primary_twin   # deferred: most commands need no list
    twin = primary_twin(repo)
    if twin:
        layers.append(("local", _load_local_layer(twin)))
    for layer, read in (*layers, ("user", _load_user_layer())):
        if name in (read["namespaces"].get(space) or {}):
            return {"layer": layer, "path": read["path"], "value": read["namespaces"][space][name]}
        if read["unparseable"] and name in (read_text(read["path"]) or name):
            return {"layer": layer, "path": read["path"], "unparseable": True}
    return None


def _has_path(document: dict, parts: list[str]) -> bool:
    node = document
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _apply_local_layer(out: dict, layer: dict, repo: dict) -> None:
    """Set each local leaf the key's scope lets through: `machine` over everything, `either` only
    where the repository is silent, `project` never (listed in `localConfig.ignored`)."""
    if not layer:      # the common case: skip the registry, whose import chain is the pillar's heaviest
        out["localConfig"].update(applied=[], ignored=[])
        return
    from quenching.config.schema import local_decision, registry_leaves   # registry imports this

    applied, ignored = [], []
    for name, values in layer.items():
        if name in out["invalidNamespaces"]:
            continue
        for key, value in registry_leaves({name: values}):
            parts = key.split(".")
            ok, why = local_decision(key, _has_path(repo, parts))
            if not ok:
                if why:
                    ignored.append({"key": key, "reason": why})
                continue
            merged = dict(out[name])
            node = merged
            for part in parts[1:-1]:
                node[part] = dict(node[part]) if isinstance(node.get(part), dict) else {}
                node = node[part]
            node[parts[-1]] = value
            out[name] = merged
            out["namespaces"][name] = merged
            if isinstance(out["data"], dict):
                out["data"] = {**out["data"], name: merged}
            applied.append(key)
    out["localConfig"].update(applied=sorted(applied), ignored=ignored)


def load_config(root: str, *, detect_provider_info: bool = True) -> dict:
    """Return the parsed envelope and metadata without interpreting any namespace."""
    repo = find_repo_root(root)
    path = config_path(repo)
    provider, provider_host = (detect_provider(root) if detect_provider_info
                               else (None, None))
    out = {
        "path": path,
        "present": os.path.isfile(path),
        "unparseable": None,
        "shadowedPath": None,
        "provider": provider,
        "providerHost": provider_host,
        "unknownProvider": provider_host if provider is None else None,
        "data": {},
        "namespaces": {name: {} for name in NAMESPACES},
        "shared": {},
        "specs": {},
        "ops": {},
        "proof": {},
        "delivery": {},
        "legacyKeys": [],
        "migrationRefusal": None,
        "unknownKeys": [],
        "unknownNamespaces": [],
        "invalidNamespaces": [],
        "legacyPath": os.path.join(root, LEGACY_CONFIG_FILE)
        if os.path.isfile(os.path.join(root, LEGACY_CONFIG_FILE)) else None,
        "userConfig": {"path": None, "present": False, "unparseable": None,
                       "ignoredKeys": [], "keys": {}},
        "localConfig": {"path": None, "present": False, "unparseable": None,
                        "applied": [], "ignored": []},
    }
    local = _load_local_layer(repo)
    out["localConfig"].update(path=local["path"], present=local["present"],
                              unparseable=local["unparseable"])
    user = _load_user_layer()
    out["userConfig"] = {"path": user["path"], "present": user["present"],
                         "unparseable": user["unparseable"],
                         "ignoredKeys": user["ignoredKeys"],
                         "keys": {name: sorted(value)
                                  for name, value in user["namespaces"].items()}}
    provider, refusal = active_provider()
    out["source"] = provider.name if provider else None
    out["providerRefusal"] = refusal
    obj, info = provider.read(repo) if provider else (None, {
        "name": None, "path": path, "present": False, "unparseable": None})
    out["path"] = info["path"]
    out["present"] = info["present"]
    out["unparseable"] = info["unparseable"]
    out["shadowedPath"] = info.get("shadowedPath")
    if obj is None:
        if not info["unparseable"]:
            _apply_user_layer(out, user["namespaces"], {})
            _apply_local_layer(out, local["namespaces"], {})
        return out

    out["data"] = obj
    if out["unknownProvider"]:
        out["provider"] = declared_provider(origin_remote(root), obj.get("backend"))
        if out["provider"]:
            out["unknownProvider"] = None
    for name in NAMESPACES:
        value = obj.get(name)
        if isinstance(value, dict):
            out[name] = value
            out["namespaces"][name] = value
        elif name in obj:
            out["invalidNamespaces"].append(name)
    _apply_user_layer(out, user["namespaces"], obj)
    _apply_local_layer(out, local["namespaces"], obj)
    out["legacyKeys"] = sorted(key for key in obj if key in LEGACY_KEYS)
    envelope_keys = {"backend", *NAMESPACES}
    out["unknownKeys"] = sorted(
        key for key in obj if key not in envelope_keys and key not in LEGACY_KEYS
    )
    out["unknownNamespaces"] = sorted(
        key for key, value in obj.items()
        if isinstance(value, dict) and key not in envelope_keys and key not in LEGACY_KEYS
    )
    out["migrationRefusal"] = _migration_refusal(path, obj, out["legacyKeys"])
    return out


def _apply_user_layer(out: dict, layer: dict, repo: dict) -> None:
    """Fill each namespace with the user's keys the repository does not declare.

    The repository wins key by key: a key present in the repository's namespace replaces the
    user's value whole, never merges into it. A namespace the repository declares as a
    non-object stays invalid and the user layer does not paper over it.
    """
    for name, values in layer.items():
        if name in out["invalidNamespaces"] or (name in repo and not isinstance(repo[name], dict)):
            continue
        merged = {**values, **(repo.get(name) or {})}
        out[name] = merged
        out["namespaces"][name] = merged
        if isinstance(out["data"], dict):
            out["data"] = {**out["data"], name: merged}


def namespace(config: dict, name: str) -> dict:
    """Return one parsed namespace without letting a caller fall back to another one.

    The envelope is the shared loader's boundary; this small accessor keeps adapters from
    reaching through it with a flat-key fallback.  A malformed or absent namespace is an empty
    declaration and remains the owning adapter's decision to accept or refuse.
    """
    namespaces = config.get("namespaces")
    if not isinstance(namespaces, dict):
        return {}
    value = namespaces.get(name)
    return value if isinstance(value, dict) else {}


def detect_profile(root: str, backend: str | None = None) -> list[str]:
    """Detect the fronts with a local signal for a first-use profile.

    This is deliberately a conservative signal inventory, not an align implementation. It
    only names a front when the same inexpensive filesystem evidence that `/align` documents is
    present. The provider-owned `specs` axis is included when a backend is known, because its
    external document store has no local directory to probe.
    """
    repo = os.path.abspath(root)

    def has_executable(directory: str) -> bool:
        path = os.path.join(repo, directory)
        if not os.path.isdir(path):
            return False
        try:
            with os.scandir(path) as entries:
                return any(entry.is_file() and os.access(entry.path, os.X_OK)
                           for entry in entries)
        except OSError:
            return False

    def has_file(directory: str) -> bool:
        path = os.path.join(repo, directory)
        if not os.path.isdir(path):
            return False
        try:
            with os.scandir(path) as entries:
                return any(entry.is_file() for entry in entries)
        except OSError:
            return False

    detected: list[str] = []
    if os.path.isdir(os.path.join(repo, "docs")):
        detected.append("knowledge")
    if any(os.path.exists(os.path.join(repo, name))
           for name in (".design", "PRODUCT.md", "DESIGN.md")):
        detected.append("design")
    if any(has_file(name) for name in (os.path.join(".claude", "commands"),
                                       os.path.join(".agents", "skills"), "commands")):
        detected.append("components")
    if any(has_executable(name) for name in ("scripts", "tools", "bin", "script")):
        detected.append("ops")
    if any(has_file(name) for name in ("tests", "test")):
        detected.append("proof")
    if any(os.path.isfile(os.path.join(repo, name)) for name in (
            "pyproject.toml", "setup.cfg", "package.json", "Cargo.toml", "uv.lock",
            "poetry.lock", "package-lock.json", "Cargo.lock", ".python-version", ".nvmrc")):
        detected.append("toolchain")
    if any(has_file(name) for name in (os.path.join(".github", "workflows"),
                                       ".azure-pipelines", ".gitlab")):
        detected.append("delivery")
    if backend:
        # `specs` is not part of LOCAL_FRONT_ORDER because it has no local align row. Keeping it
        # beside knowledge still makes the generated profile stable and human-readable.
        detected.insert(1 if detected and detected[0] == "knowledge" else 0, "specs")
    return detected


def prepare_minimal_config(root: str) -> tuple[dict | None, dict]:
    """Prepare the first-use envelope without writing it or clobbering an existing one."""
    repo = os.path.abspath(find_repo_root(root))
    path = config_path(repo)
    if os.path.isfile(path):
        name = config_name(path)
        return None, {
            "code": "cq-config-present",
            "exit": 2,
            "config": path,
            "message": f"{name} already exists; setup will not overwrite it",
            "remedy": f"use the existing {name}, or edit it explicitly before rerunning doctor",
        }
    backend, host = detect_provider(repo)
    if not backend:
        return None, {
            "code": "cq-setup-provider-missing",
            "exit": 2,
            "config": path,
            "provider": host,
            "message": "first-use setup could not detect a GitHub or Azure DevOps provider",
            "remedy": alias_remedy(repo) or "configure an origin remote for GitHub or Azure DevOps, "
                                            "then run the same command again",
        }
    profile = detect_profile(repo, backend)
    document = {
        "backend": backend,
        "shared": {"profiles": {"installed": profile}},
    }
    return {"path": path, "backend": backend, "profile": profile, "document": document}, {}


def write_minimal_config(root: str) -> tuple[dict | None, dict]:
    """Write the prepared first-use envelope after the caller's explicit confirmation."""
    plan, error = prepare_minimal_config(root)
    if error:
        return None, error
    assert plan is not None
    os.makedirs(os.path.dirname(plan["path"]), exist_ok=True)
    write_text(plan["path"], json.dumps(plan["document"], indent=2, ensure_ascii=False) + "\n")
    return {**plan, "written": True}, {}


def setting(root: str, ns: str, path: str, default, check) -> tuple[object, str | None]:
    """Read one optional leaf of a namespace: `(value, warning)`.

    `path` is dotted inside the namespace (`contextBudgets.worker`). An absent leaf, or a block
    along the way that is absent, returns `default` and no warning; a leaf `check` rejects returns
    `default` and a warning naming the ignored value, so a typo never changes a limit silently.
    """
    node: object = namespace(load_config(root, detect_provider_info=False), ns)
    for part in path.split("."):
        if not isinstance(node, dict):
            return default, f"{ns}.{path} is under a value that is not an object; {default!r} applies"
        if part not in node:
            return default, None
        node = node[part]
    if check(node):
        return node, None
    return default, f"{ns}.{path} has an invalid value {node!r}; {default!r} applies"
