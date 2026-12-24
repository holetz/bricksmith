"""`rules.json`, the declarative rules every hook engine reads.

One generated file beside the dispatcher: the constants the Python hook bodies used to carry, the
`shared.git` keys they judge against (resolved from the repository's configuration), the
generated surface `guard-edits` protects and the content rules of `guard-edits` (`edits`). The Python bodies and the TypeScript plugin read the same
file, so the two engines cannot diverge; `quenching/tests/fixtures/hooks/cases.json` is the shared
conformance corpus.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from quenching.common import leak_patterns, workref

VERSION = 1
PATH = ".agents/quenching/assets/hooks/rules.json"
CONFIGS = (".claude/quenching.json", ".agents/quenching.json")
GIT_KEYS = ("subjectPatterns", "branchPattern", "protectBranches", "integrationBranch",
            "releaseBranch", "worktreeGuard", "testRequired", "promotion")

# What the hook bodies carried as module constants.
CONSTANTS = {
    # The coding agents whose co-authorship trailer, signature or noreply address is refused.
    "agents": "claude|anthropic|copilot|openai|codex|opencode",
    # The domains whose `noreply@` address is an agent's signature.
    "noreply": "anthropic|openai",
    "optOuts": ["QUENCHING_ALLOW_AGENT_COAUTHOR", "QUENCHING_ALLOW_CLAUDE_COAUTHOR"],
    # A branch whose commit subject must carry its own name as prefix.
    "planBranch": r"plan/\d+-.+",
    # A branch a spec's work may live on, the semantic commit types included.
    "workBranch": workref.BRANCH,
    "subjectLimit": 72,
    "storeBranch": "quenching",
    "releaseExempt": "QUENCHING_RELEASE",
}


_FLAGS = ((re.IGNORECASE, "i"), (re.MULTILINE, "m"), (re.DOTALL, "s"))


def _expression(pattern: re.Pattern, extra: str = "") -> dict:
    """A compiled pattern as `{source, flags}`, the flags in JavaScript's letters."""
    return {"source": pattern.pattern,
            "flags": "".join(letter for flag, letter in _FLAGS if pattern.flags & flag) + extra}


# What `guard-edits` refuses by content, for the TypeScript plugin; `guard-edits.py` carries the same
# values as its own constants (it judges without `rules.json`), and `test_deploy_hook_rules.py`
# holds the two equal. The leak patterns take the `u` flag: the Unicode tag block is astral.
_SKILLS = "quenching/skills/"
EDITS = {
    "specsDir": ".specs/",
    "configs": [".claude/quenching.json", ".agents/quenching.json"],
    "skillSources": _SKILLS,
    "importMemory": ["quenching/skills/quenching-knowledge/references/import-memory.md",
                     "quenching/skills/quenching-knowledge/references/knowledge-import-memory/"],
    # The minimal building cycle, the one command whose review lives in the PR.
    "forkAllowed": [_SKILLS + "quenching-specs-cycle/SKILL.md"],
    "fork": _expression(re.compile(r"""^[ \t]*context:[ \t]*["']?fork["']?[ \t\r]*(?:#.*)?$""", re.M)),
    "haiku": _expression(re.compile(r"""\bmodel["']?[ \t]*[:=][ \t]*["'`]?(?:claude-)?haiku""", re.I)),
    "leak": {"patterns": {label: _expression(pattern, "u")
                          for label, pattern in leak_patterns.GENERIC_PATTERNS.items()},
             "exempt": _expression(leak_patterns.EXEMPT_PATH),
             "sample": _expression(leak_patterns.SAMPLE_MARK),
             "note": _expression(leak_patterns.SAMPLE_NOTE),
             "edge": _expression(leak_patterns.VALUE_EDGE)},
}


def _git_block(document) -> dict:
    shared = document.get("shared") if isinstance(document, dict) else None
    git = shared.get("git") if isinstance(shared, dict) else None
    return git if isinstance(git, dict) else {}


def config_error(target: Path) -> tuple[str, str] | None:
    """`(file, why)` when the configuration the rules are built from exists and cannot be read,
    which would empty every rule built from it; None when it reads or there is none."""
    for name in CONFIGS:
        path = target / name
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            return name, f"not valid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        except (OSError, UnicodeError) as exc:
            return name, f"cannot be read: {exc}"
        return None if isinstance(document, dict) else (name, "the root must be an object")
    return None


def git_settings(target: Path, seed: str | None = None) -> dict:
    """The `shared.git` keys the bodies judge, from the first configuration file that exists (the
    legacy home wins); the seed this deploy writes stands for a file that is still absent. An
    unreadable file declares nothing."""
    text = None
    for name in CONFIGS:
        path = target / name
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8-sig")
            except OSError:
                return {}
            break
    if text is None:
        text = seed
    try:
        block = _git_block(json.loads(text)) if text else {}
    except ValueError:
        return {}
    return {key: block[key] for key in GIT_KEYS if key in block}


def document(target: Path, generated: dict, seed: str | None = None) -> str:
    """The text of `rules.json`; `generated` is the surface `guard-edits` refuses to edit."""
    return json.dumps({"version": VERSION, "constants": CONSTANTS, "edits": EDITS,
                       "git": git_settings(target, seed), "generated": generated},
                      indent=2, sort_keys=True) + "\n"
