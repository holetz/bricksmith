"""Which OpenCode permission rule answers: the order the config is read in, and wildcard overlap.

Standard library only and with no import from `quenching`: the deploy also embeds this source in the
per-user bootstrap, which runs alone.
"""
import json
import sys
from functools import lru_cache

# OpenCode (v2.4.5) reads `tools`, then `permission` in the order of its keys, then
# `permissions`, and the last rule whose action and resource match decides (`findLast`).
_ACTIONS = {"bash": "shell", "write": "edit", "patch": "edit", "apply_patch": "edit",
            "task": "subagent"}


def _forms(pattern: str) -> tuple[str, ...]:
    """The wildcard shapes `pattern` stands for: a final ` *` is optional."""
    pattern = pattern.replace("\\", "/").casefold()
    return (pattern, pattern[:-2]) if pattern.endswith(" *") else (pattern,)


def _meet(left: str, right: str) -> bool:
    """Some text matches both wildcard patterns (`*` any run, `?` one character)."""
    @lru_cache(maxsize=None)
    def at(i: int, j: int) -> bool:
        if i == len(left) and j == len(right):
            return True
        if i < len(left) and left[i] == "*":
            return at(i + 1, j) or (j < len(right) and at(i, j + 1))
        if j < len(right) and right[j] == "*":
            return at(i, j + 1) or (i < len(left) and at(i + 1, j))
        return (i < len(left) and j < len(right)
                and (left[i] == right[j] or "?" in (left[i], right[j])) and at(i + 1, j + 1))
    return at(0, 0)


def _overlap(left: str, right: str) -> bool:
    return any(_meet(one, other) for one in _forms(left) for other in _forms(right))


def _key_rules(key: str, value) -> list[tuple]:
    action = _ACTIONS.get(key, key)
    if isinstance(value, dict):
        return [(key, action, resource, effect) for resource, effect in value.items()]
    return [(key, action, "*", value)]


def _rules(document: dict, before: str | None = None) -> list[tuple]:
    """`(permission key, action, resource, effect)` in the order OpenCode reads them; with
    `before`, only what precedes that key of `permission` (an absent key will be put first)."""
    tools = document.get("tools")
    found = [(None, _ACTIONS.get(name, name), "*", "allow" if on else "deny")
             for name, on in (tools.items() if isinstance(tools, dict) else ())]
    permission = document.get("permission")
    if isinstance(permission, str):
        permission = {"*": permission}
    permission = permission if isinstance(permission, dict) else {}
    keys = list(permission)
    if before is not None:
        keys = keys[:keys.index(before)] if before in keys else []
    for key in keys:
        found += _key_rules(key, permission[key])
    if before is None and isinstance(document.get("permissions"), list):
        found += [(None, _ACTIONS.get(str(rule.get("action")), str(rule.get("action"))),
                   str(rule.get("resource", "*")), rule.get("effect"))
                  for rule in document["permissions"] if isinstance(rule, dict)]
    return found


def _refusals(rules: list[tuple], key: str, pattern: str) -> list[tuple]:
    """The `deny` and `ask` rules of `rules` that answer a command `pattern` also matches."""
    action = _ACTIONS.get(key, key)
    return [rule for rule in rules
            if rule[3] in ("deny", "ask") and _meet(rule[1], action) and _overlap(rule[2], pattern)]


def external_allowed(document: dict) -> list[str]:
    """The `external_directory` resources a config allows, V1 object and V2 rule list alike."""
    found = []
    permission = document.get("permission")
    directories = permission.get("external_directory") if isinstance(permission, dict) else None
    if isinstance(directories, dict):
        found += [key for key, value in directories.items() if value == "allow"]
    rules = document.get("permissions")
    if isinstance(rules, list):
        found += [rule.get("resource") for rule in rules if isinstance(rule, dict)
                  and rule.get("action") == "external_directory" and rule.get("effect") == "allow"]
    return found


def allow_directories(document: dict, patterns: list[str]) -> None:
    """Add the patterns in the form the file already uses: the V2 `permissions` rule list when it
    has one, else the V1 `permission.external_directory` object (OpenCode reads both). The last
    matching rule decides, so a new one goes before every rule of the user's."""
    if not patterns:
        return
    rules = document.get("permissions")
    if isinstance(rules, list):
        rules[0:0] = [{"action": "external_directory", "resource": pattern, "effect": "allow"}
                      for pattern in patterns]
        return
    # An explicit null reads as absent, at both levels.
    permission = document.get("permission")
    if permission is None:
        permission = document["permission"] = {}
    if permission.get("external_directory") is None:
        permission.pop("external_directory", None)
    held = permission.get("external_directory")
    added = {pattern: "allow" for pattern in patterns}
    if held is not None:
        permission["external_directory"] = {**added, **held}
        return
    rest = dict(permission)
    permission.clear()
    permission.update(external_directory=added, **rest)


def extendable(document: dict) -> bool:
    """`allow_directories` can extend this config without guessing at a shape it does not know."""
    if "permissions" in document:
        return isinstance(document["permissions"], list)
    permission = document.get("permission")
    if permission is None:
        return True
    return isinstance(permission, dict) and isinstance(permission.get("external_directory"),
                                                       (dict, type(None)))


def _absolute(resource: str, home: str) -> str:
    """`~/` and `$HOME/` as the home, so both spellings of a path compare."""
    for prefix in ("~", "$HOME"):
        if resource == prefix or resource.startswith(prefix + "/"):
            return home.replace("\\", "/") + resource[len(prefix):]
    return resource


def _external(document: dict, home: str, before: str | None = None) -> list[tuple]:
    return [(key, action, _absolute(resource, home), effect)
            for key, action, resource, effect in _rules(document, before=before)]


def _refusing(rules: list[tuple], pattern: str, home: str) -> list[str]:
    """The `deny` and `ask` rules among `rules` that answer a path `pattern` also matches."""
    return [f"`{rule[2]}`: {rule[3]}"
            for rule in _refusals(rules, "external_directory", _absolute(pattern, home))]


def _read_before(document: dict, home: str) -> list[tuple]:
    """The rules of the target read before the place a new allow takes: one of them that refuses
    would be overridden by it."""
    if isinstance(document.get("permissions"), list):
        return _external({key: value for key, value in document.items() if key != "permissions"},
                         home)
    permission = document.get("permission")
    if isinstance(permission, str):
        return _external(document, home)
    held = permission.get("external_directory") if isinstance(permission, dict) else None
    own = [("external_directory", "external_directory", "*", held)] if isinstance(held, str) else []
    return _external(document, home, before="external_directory") + own


def _named_by_the_user(documents: list[dict], pattern: str, home: str) -> list[str]:
    """The `deny` and `ask` the user set on this very pattern."""
    return [f"`{rule[2]}`: {rule[3]}" for document in documents for rule in _external(document, home)
            if rule[3] in ("deny", "ask") and rule[2] == _absolute(pattern, home)
            and rule[1] == "external_directory"]


def _overriding(document: dict, pattern: str, home: str) -> list[str]:
    """The refusals read after the last allow of `pattern` in `document`."""
    rules = _external(document, home)
    at = [index for index, rule in enumerate(rules)
          if rule[2] == _absolute(pattern, home) and rule[3] == "allow"]
    return _refusing(rules[at[-1] + 1:], pattern, home) if at else []


def _covers(resource: str, pattern: str) -> bool:
    """Every path `pattern` matches is matched by `resource`: a `*` of the pattern is taken only
    by a `*` of the resource. This proves a refusal, so case counts, except on macOS and Windows,
    where OpenCode matches without it (`_overlap` folds everywhere: there folding only doubts)."""
    resource, pattern = resource.replace("\\", "/"), pattern.replace("\\", "/")
    if sys.platform in ("darwin", "win32"):
        resource, pattern = resource.lower(), pattern.lower()

    @lru_cache(maxsize=None)
    def at(i: int, j: int) -> bool:
        if i == len(resource):
            return j == len(pattern)
        if resource[i] == "*":
            return at(i + 1, j) or (j < len(pattern) and at(i, j + 1))
        return (j < len(pattern) and pattern[j] != "*" and resource[i] in (pattern[j], "?")
                and at(i + 1, j + 1))
    return at(0, 0)


def refused_whole(documents: list[dict], pattern: str, home: str,
                  project: dict) -> list[str]:
    """The `deny` and `ask` of `documents` that refuse every path of `pattern`, with no `allow`
    that may give part of it back: none read later in the same file, none in another file or in the
    `project` config (their merge order is not relied on). Anything less is not whole."""
    wanted = _absolute(pattern, home)
    if any(rule[3] == "allow" and _meet(rule[1], "external_directory") and _overlap(rule[2], wanted)
           for rule in _external(project, home)):
        return []
    read = [[rule for rule in _external(document, home) if _meet(rule[1], "external_directory")]
            for document in documents]
    allows = [[rule for rule in rules if rule[3] == "allow" and _overlap(rule[2], wanted)]
              for rules in read]
    found = []
    for at, rules in enumerate(read):
        elsewhere = any(each for other, each in enumerate(allows) if other != at)
        for index, rule in enumerate(rules):
            if (rule[3] in ("deny", "ask") and _covers(rule[2], wanted) and not elsewhere
                    and not any(later in allows[at] for later in rules[index + 1:])):
                found.append(f"`{rule[2]}`: {rule[3]}")
    return list(dict.fromkeys(found))


def external_access(configs: list[tuple[bool, dict]], target: dict, wanted: list[str],
                    home: str) -> tuple[list[str], dict[str, list[str]]]:
    """`(missing, lost)` for the `external_directory` allows of `wanted` in the user's global
    config: the patterns that may be added, and the rules of the user's that leave one without
    effect. `configs` is `(is the file written, document)` for each global file; `target` is the
    document of that file.

    A `deny` or `ask` of the user's is never turned into `allow`: not on the pattern itself, not
    from an earlier rule of the target, and not from another file, whose merge order is unknown."""
    documents = [document for _mine, document in configs]
    held = [p for document in documents for p in external_allowed(document)]
    others = [rule for mine, document in configs if not mine for rule in _external(document, home)]
    missing, lost = [], {}
    for pattern in wanted:
        if pattern in held:
            refusals = (_named_by_the_user(documents, pattern, home)
                        + [rule for each in documents for rule in _overriding(each, pattern, home)])
        else:
            refusals = (_named_by_the_user(documents, pattern, home)
                        or _refusing(others + _read_before(target, home), pattern, home))
            if not refusals:
                missing.append(pattern)
                preview = json.loads(json.dumps(target))
                if extendable(preview):
                    allow_directories(preview, [pattern])
                    refusals = _overriding(preview, pattern, home)
        if refusals:
            lost[pattern] = list(dict.fromkeys(refusals))
    return missing, lost
