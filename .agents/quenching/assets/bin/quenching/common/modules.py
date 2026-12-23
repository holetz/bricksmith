"""The deploy manifest (`assets/modules.json`): installable modules, the plugins that are not
installed into a repository, and the release surfaces that carry the version."""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

MANIFEST = "quenching/assets/modules.json"


def safe_path(root: Path, value: str) -> Path:
    """Keep both lexical paths and existing symlink ancestors inside the repository."""
    if not isinstance(value, str) or not value:
        raise ValueError("a distribution path must be a nonempty string")
    rel = PurePosixPath(value)
    if rel.is_absolute() or ".." in rel.parts or "\\" in value or str(rel) != value:
        raise ValueError(f"unsafe distribution path: {value}")
    path = root / value
    for parent in (path, *path.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError(f"symlink distribution path: {value}")
        if parent != path and parent.exists() and not parent.is_dir():
            raise ValueError(f"non-directory distribution ancestor: {value}")
    return path


HOOK_FIELDS = {"name", "event", "matcher", "timeout"}
HOOK_OPTIONAL_FIELDS = {"if"}
# The events where the harness was measured skipping the process of a handler whose `if` does
# not match (docs/standards/automation/hooks.md); on any other the field is refused.
IF_EVENTS = ("PreToolUse", "PostToolUse")
# One permission rule, `Tool` or `Tool(pattern)`.
_RULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\(.+\))?")
_RULE_REFUSED = ("$", "`", "%", "!", '"', "\n", "\r")


def hook_rules_refusal(rules, event: str) -> str | None:
    """Why `rules`, a hook's `if` declaration on `event`, is refused; None when it is accepted.

    The characters refused are the ones a shell expands: nothing the deploy writes into a hook
    entry may stop the settings file from being read the same way by every harness."""
    if event not in IF_EVENTS:
        return f"`if` is only honored on {', '.join(IF_EVENTS)}, not on {event}"
    if not isinstance(rules, list) or not rules:
        return "`if` must be a nonempty list of permission rules"
    for rule in rules:
        if not isinstance(rule, str) or not _RULE.fullmatch(rule):
            return f"`if` rule {rule!r} must be `Tool` or `Tool(pattern)`"
        found = [char for char in _RULE_REFUSED if char in rule]
        if found:
            return f"`if` rule {rule!r} must not hold {found[0]!r}"
    return None


def load_manifest(root: Path) -> dict:
    """The deploy manifest: the modules `cq deploy` installs, and the few plugins that are not."""
    data = json.loads(safe_path(root, MANIFEST).read_text(encoding="utf-8"))
    if data.get("schemaVersion") != 3 or not isinstance(data.get("modules"), list):
        raise ValueError("unsupported module manifest schema")
    for field in ("source", "versionConstant", *(("marketplace",) if "marketplace" in data else ())):
        safe_path(root, data[field])
    names = set()
    planned_owners = set()
    planned_hooks = set()
    for module in data["modules"]:
        name = module["name"]
        if not isinstance(name, str) or not name or name in names:
            raise ValueError(f"duplicate or invalid module identity: {name}")
        names.add(name)
        if not isinstance(module["owned"].get("mcp", False), bool):
            raise ValueError(f"{name}: owned.mcp must be boolean")
        hook_names = set()
        hooks = module["owned"].get("hooks", [])
        if not isinstance(hooks, list):
            raise ValueError(f"{name}: owned.hooks must be a list")
        for hook in hooks:
            if not isinstance(hook, dict) or set(hook) - HOOK_OPTIONAL_FIELDS != HOOK_FIELDS:
                raise ValueError(f"{name}: a hook declares exactly {sorted(HOOK_FIELDS)}, "
                                 f"plus the optional {sorted(HOOK_OPTIONAL_FIELDS)}")
            hook_name = hook["name"]
            if not all(isinstance(hook[k], str) and hook[k] for k in ("name", "event", "matcher")):
                raise ValueError(f"{name}: invalid hook declaration: {hook_name}")
            if not isinstance(hook["timeout"], int) or isinstance(hook["timeout"], bool) or hook["timeout"] <= 0:
                raise ValueError(f"{name}: hook {hook_name} needs a positive integer timeout")
            if "if" in hook:
                refusal = hook_rules_refusal(hook["if"], hook["event"])
                if refusal:
                    raise ValueError(f"{name}: hook {hook_name}: {refusal}")
            if hook_name in hook_names or hook_name in planned_hooks:
                raise ValueError(f"duplicate hook owner: {hook_name}")
            hook_names.add(hook_name)
            if not safe_path(root / data["source"] / "assets/hooks", hook_name + ".py").is_file():
                raise ValueError(f"missing hook script: {hook_name}")
        planned_hooks |= hook_names
        for package in module["owned"]["packages"]:
            if package in planned_owners:
                raise ValueError(f"duplicate package owner: {package}")
            planned_owners.add(package)
        skills = module["owned"].get("skills", [])
        if not isinstance(skills, list):
            raise ValueError(f"{name}: owned.skills must be a list")
        for skill in skills:
            if not safe_path(root / data["source"] / "skills", skill + "/SKILL.md").is_file():
                raise ValueError(f"missing skill source: {skill}")
        support = module["generatedSupport"]
        for package in [*module["owned"]["packages"], *support["packages"]]:
            if not safe_path(root / data["source"] / "assets/bin/quenching", package).is_dir():
                raise ValueError(f"missing package source: {package}")
        for reference in support["references"]:
            if not safe_path(root / data["source"] / "references", reference).is_dir():
                raise ValueError(f"missing reference source: {reference}")
    plugins = data.get("plugins", [])
    if not isinstance(plugins, list):
        raise ValueError("plugins must be a list")
    paths = {data["source"]}
    for plugin in plugins:
        name, path = plugin.get("name"), plugin.get("path")
        if not isinstance(name, str) or not name or name in names or path in paths:
            raise ValueError(f"duplicate or invalid plugin identity: {name}")
        names.add(name)
        paths.add(path)
        safe_path(root, path)
        if not isinstance(plugin.get("marketplace"), bool):
            raise ValueError(f"{name}: marketplace must be boolean")
    return data


def release_artifacts(manifest: dict) -> tuple[tuple[str, str], ...]:
    """Every file that carries the release version: the source `VERSION`, the marketplace plugins, the
    marketplace catalog (only a manifest that declares one) and the `cq` version constant."""
    source = manifest["source"]
    artifacts = [(source + "/VERSION", "plain")]
    artifacts += [(plugin["path"] + "/.claude-plugin/plugin.json", "json")
                  for plugin in manifest.get("plugins", []) if plugin["marketplace"]]
    if "marketplace" in manifest:
        artifacts.append((manifest["marketplace"], "jsonall"))
    return tuple(artifacts + [(manifest["versionConstant"], "py")])


def distribution_findings(root: Path, manifest: dict) -> list[str]:
    """Prove the Claude marketplace lists exactly the marketplace plugins, at their paths.

    Shared by the repository gate and release preflight, before any version is written. A manifest
    that declares no catalog publishes nothing to prove."""
    if "marketplace" not in manifest:
        return []
    rel = manifest["marketplace"]
    expected = {p["name"]: p for p in manifest.get("plugins", []) if p["marketplace"]}
    findings = []
    try:
        catalog = json.loads(safe_path(root, rel).read_text(encoding="utf-8"))
        if not isinstance(catalog, dict) or not isinstance(catalog.get("plugins"), list):
            raise ValueError("catalog must contain a plugins list")
        entries = catalog["plugins"]
        if any(not isinstance(entry, dict) for entry in entries):
            raise ValueError("catalog entries must be objects")
        if len(entries) != len(expected) or {e.get("name") for e in entries} != set(expected):
            findings.append(f"{rel}: marketplace membership disagrees with the marketplace plugins")
        for entry in entries:
            plugin = expected.get(entry.get("name"))
            if plugin is not None and entry.get("source") != "./" + plugin["path"]:
                findings.append(f"{rel}: marketplace source disagrees: {plugin['name']}")
        for plugin in expected.values():
            path = safe_path(root, plugin["path"] + "/.claude-plugin/plugin.json")
            if json.loads(path.read_text(encoding="utf-8")).get("name") != plugin["name"]:
                findings.append(f"{path.relative_to(root)}: plugin identity disagrees")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        findings.append(f"{rel}: distribution refused: {exc}")
    return findings


def skill_heads(name: str) -> list[str]:
    """The `quenching:<head>` heads one skill answers to: its name without the `quenching-` prefix, and,
    for a front router (`quenching-design`), the front itself (`design`)."""
    head = name.removeprefix("quenching-")
    return [head] if "-" not in head else [head, head.split("-", 1)[0]]


def namespace_map(root: Path, manifest: dict) -> dict[str, str]:
    """Map each `quenching:<head>` id head (a skill, its front or an agent) to its module.

    A module's own name is a head too, so a front with no skill (`skills: []`, the front is an
    argument of `/quenching-align`) still answers to `quenching:<front>`."""
    source = root / manifest["source"]
    mapping = {}
    for module in manifest["modules"]:
        owned = module.get("owned")
        if not owned:
            continue
        heads = [module["name"].removeprefix("quenching-")]
        heads += [head for skill in owned.get("skills", []) for head in skill_heads(skill)]
        if owned["agents"]:
            heads += sorted(p.stem for p in (source / "agents").glob("*.md"))
        for head in heads:
            if mapping.get(head, module["name"]) != module["name"]:
                raise ValueError(f"duplicate namespace head: {head}")
            mapping[head] = module["name"]
    return mapping
