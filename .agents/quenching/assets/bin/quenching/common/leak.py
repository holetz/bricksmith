"""The leak gate: what must never reach a commit, a push or the specs store.

Three pattern sets, one scanner:

* the GENERIC patterns below, safe to publish (Brazilian tax ids, Azure Databricks workspace
  hosts, Databricks personal access tokens, classic cluster ids, private keys, provider tokens with
  a fixed prefix, and hidden Unicode — zero-width, bidi and tag characters);
* the PATH patterns, built at run time from `$HOME` — the home directory itself and the slug
  Claude Code derives from it for project and scratchpad directories. No user name is ever written
  into this file, and a machine with another `$HOME` finds nothing that only exists on this one;
* a private DENYLIST of organization-specific terms, one case-insensitive regex per line, read from
  `$QUENCHING_DENYLIST_FILE` or `~/.config/quenching/denylist.txt`. It lives outside the repository
  on purpose: committing it would leak the very terms it protects.

The hooks fail closed without the denylist (`DenylistMissing`), unless the caller asks for the
generic patterns only (CI, which never sees the denylist). The specs store guard uses the denylist
when it exists and the generic patterns always: it runs in every repository the plugin is installed
in, and requiring a private file there would refuse every write of every other user.

A path has a known relative form, so the store guard rewrites it before scanning (`normalize_paths`);
a generic or denylist hit has none, so it is refused. A finding is fixed by removing the content,
never by weakening a pattern.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from quenching.common.paths import claude_dashed, claude_legacy_name
from quenching.common.remote import without_credentials


def _load_patterns():
    """`leak_patterns`, loaded by path and registered under its package name. A plain import would
    add one module to the count every `cq` call pays (`test_cq_import_budget`), already at its
    ceiling; the module stays importable as `quenching.common.leak_patterns` afterwards."""
    name = "quenching.common.leak_patterns"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).with_name("leak_patterns.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


GENERIC_PATTERNS = _load_patterns().GENERIC_PATTERNS

DENYLIST_ENV = "QUENCHING_DENYLIST_FILE"
ZERO_SHA = "0" * 40
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
EXCERPT_CHARS = 160

# A Claude Code session scratchpad: `/tmp/claude-<uid>/<project slug>/<session>/scratchpad`.
_SCRATCHPAD = re.compile(
    r"(?:/private)?/tmp/claude-\d+/[^/\s`'\")\]]+(?:/[0-9a-fA-F-]{36})?(?:/scratchpad)?")


# A slug starts a path segment, so it never follows a word character, a dot or a dash: for a root
# home it would otherwise match a `--root` flag or the tail of `temp-root`.
_SLUG_LEFT = r"(?<![\w.-])"


# Secrets a tool may echo back with no URL around them. A message keeps every other word, shas and
# ids included, so these need a provider prefix or a word that names the value.
_BARE_TOKENS = {
    "github": re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}(?:\.[A-Za-z0-9_-]+)*"),
    # Each opens with its literal, which the engine skips to: a leading `\b` costs a scan apiece.
    **{f"live-key-{kind}": re.compile(rf"{kind}k_live_(?<=\b{kind}k_live_)[A-Za-z0-9]{{16,}}")
       for kind in "sr"},
    "google-api-key": re.compile(r"AIza(?<=\bAIza)[A-Za-z0-9_-]{35}"),
    "npm-token": re.compile(r"npm_(?<=\bnpm_)[A-Za-z0-9]{36}"),
    **{label: GENERIC_PATTERNS[label] for label in (
        "aws-access-key-id", "anthropic-api-key", "openai-project-key", "slack-token",
        "gitlab-token")},
    # Masked in a message, not refused by the gate. A `sk-proj-` slug stays unless a run of 16 has a
    # digit or both cases.
    "provider-key": re.compile(
        r"(?<![\w-])sk-(?:(?:proj|svcacct)-(?=(?:[A-Za-z0-9_-]*[_-])?(?=[A-Za-z0-9]*[0-9]|[a-z0-9]*[A-Z][A-Z0-9]*[a-z]|[A-Z0-9]*[a-z][a-z0-9]*[A-Z])[A-Za-z0-9]{16})[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{32,})"),
}
# No two neighbours of a pattern below may take the same blanks: that is quadratic on a run of them.
_NAMED_SECRETS = (
    # `Authorization: <scheme> <value>`: the scheme stays.
    re.compile(r"(?i)(\bauthorization[\"']?\s*:\s*[\"']?(?!see\b)[a-z][\w-]*[ \t]+)[A-Za-z0-9+/_=.~-]{16,}"),
    # With no scheme the value needs a digit, so a long error name after the colon stays.
    re.compile(r"(?i)(\bauthorization[\"']?\s*:\s*[\"']?)(?=[a-z+/_=.~-]*[0-9])[a-z0-9+/_=.~-]{16,}"),
    # `password=<value>` or `password:<value>`; a placeholder (`<...>`, `$VAR`, `{...}`, `***`) stays.
    re.compile(r"(?i)(password[=:][\"']?)(?![<$*{\"'])[^\s\"'&;]+"),
    # An Azure DevOps PAT (52 or 84 letters and digits) after `PAT` or `token`.
    re.compile(r"(?i)(\b(?:[a-z_]*_)?(?:pat|token)\b[\"']?(?:[ \t]+is\b)?(?:[ \t]*[:=])?[ \t]*[\"']?)"
               r"(?:[a-z0-9]{84}|[a-z0-9]{52})\b"),
)
# The whole of a password the patterns above cut at a blank or a quote. Read on the text as it
# came: run after them, or before them, one match would take the word another needs.
_QUOTED_PASSWORDS = (
    # Between quotes, to the closing one or the end of the line. One that opens with a blank and
    # never closes is the closing quote of `'password='`.
    re.compile(r"""(?i)(password[=:][ \t]*")(?![<$*{])(?![ \t][^"\n]*$)(?:\\.|[^"\\\n])+""", re.M),
    re.compile(r"""(?i)(password[=:][ \t]*')(?![<$*{])(?![ \t][^'\n]*$)(?:\\.|[^'\\\n])+""", re.M),
)
# After a blank with no quote, the value needs a digit or a symbol, so prose stays.
_SPACED_PASSWORD = re.compile(
    r"""(?i)(password[=:][ \t]+)(?![<$*{"'])"""
    r"""(?=(?:[^\W\d_]|[.,:!?()\[\]-])*(?![^\W\d_])[^.,:!?()\[\]\s"'&;-])[^\s"'&;]+""")


class DenylistMissing(Exception):
    """The denylist the caller requires is not on disk."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"denylist not found at {path}")
        self.path = path


@dataclass(frozen=True)
class Finding:
    """One pattern match, located well enough to fix it."""

    where: str
    line: int
    label: str
    excerpt: str

    def render(self) -> str:
        return f"{self.where}:{self.line}: [{self.label}] {self.excerpt}"

    def as_dict(self) -> dict:
        return {"where": self.where, "line": self.line, "label": self.label,
                "excerpt": self.excerpt}


def denylist_path() -> Path:
    raw = os.environ.get(DENYLIST_ENV, "")
    return Path(raw) if raw else Path.home() / ".config" / "quenching" / "denylist.txt"


def load_denylist(path: Path) -> dict[str, re.Pattern[str]]:
    """One regex per line; blank lines and `#` comments are ignored."""
    patterns: dict[str, re.Pattern[str]] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if line and not line.startswith("#"):
            patterns[f"denylist:{number}"] = re.compile(line, re.IGNORECASE)
    return patterns


def _home() -> str:
    home = os.environ.get("HOME", "").rstrip("/\\")
    return home if len(home) > 1 else ""


def _homes() -> list[str]:
    """`$HOME` as given and as the filesystem resolves it, longest first: git and the tools name
    the real path when the home is reached through a symlink."""
    home = _home()
    if not home:
        return []
    real = os.path.realpath(home).rstrip("/\\")
    return sorted({home, real} if len(real) > 1 else {home}, key=len, reverse=True)


def _home_slug(home: str) -> str:
    """A regex for the prefix Claude Code gives a project directory under `home`, in the current
    spelling or the older one (`common.paths`): `/a/b_c` → `-a-b-c` or `-a-b_c`. Never cut at the
    client's length limit: the home is only the start of the name."""
    return "(?:" + "|".join(re.escape(name) for name in
                            dict.fromkeys((claude_dashed(home), claude_legacy_name(home)))) + ")"


def path_patterns() -> dict[str, re.Pattern[str]]:
    """The home directory and its slug, as this process sees them; empty without a `$HOME`."""
    home = _home()
    if not home:
        return {}
    return {
        "home-path": re.compile(re.escape(home) + r"(?![\w.-])"),
        "home-slug": re.compile(_SLUG_LEFT + _home_slug(home) + r"(?![\w.])"),
    }


def patterns(*, generic_only: bool = False, require_denylist: bool = True) -> dict[str, re.Pattern[str]]:
    """The patterns a scan applies. Raises `DenylistMissing` when the denylist is required and
    absent; `generic_only` skips it entirely."""
    found = dict(GENERIC_PATTERNS) | path_patterns()
    if generic_only:
        return found
    path = denylist_path()
    if path.is_file():
        return found | load_denylist(path)
    if require_denylist:
        raise DenylistMissing(path)
    return found


def scan_text(where: str, text: str, pats: dict[str, re.Pattern[str]]) -> list[Finding]:
    """Every pattern match in `text`, one finding per line and label."""
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        matched = [label for label, pattern in pats.items() if pattern.search(line)]
        if matched:
            excerpt = _masked(line, pats).strip()[:EXCERPT_CHARS]
            findings.extend(Finding(where, number, label, excerpt) for label in matched)
    return findings


def _masked(line: str, pats: dict[str, re.Pattern[str]]) -> str:
    """`line` with every non-empty span any pattern matches replaced by a mask."""
    spans = sorted((m.start(), m.end()) for pattern in pats.values()
                   for m in pattern.finditer(line) if m.end() > m.start())
    out, cursor = [], 0
    for start, end in spans:
        if end <= cursor:
            continue
        out.append(line[cursor:max(start, cursor)])
        out.append("***")
        cursor = end
    out.append(line[cursor:])
    return "".join(out)


def normalize_paths(text: str, root: str | None = None) -> str:
    """Rewrite the absolute paths that have a known relative form: the scratchpad to
    `<scratchpad>`, the repository root to a relative path, the home directory to `~`, and the
    home slug of a Claude Code project directory to `<project>`."""
    return _normalized(text, root)[0]


def _normalized(text: str, root: str | None) -> tuple[str, int]:
    """`normalize_paths` and how many excerpts it replaced."""
    count = 0

    def rewrite(pattern: str | re.Pattern[str], new: str) -> None:
        nonlocal text, count
        text, found = re.subn(pattern, new, text)
        count += found

    rewrite(_SCRATCHPAD, "<scratchpad>")
    if root:
        # The root as given and as `abspath` spells it (`/r` is `C:\r` on Windows), each with
        # either separator: a Windows path reaches a text as `C:\r\x` or as `C:/r/x`.
        tops = set()
        for top in (root, os.path.abspath(root)):
            top = top.rstrip("/\\")
            if len(top) > 1:
                tops |= {top, top.replace("\\", "/"), top.replace("/", "\\")}
        for top in sorted(tops, key=len, reverse=True):
            rewrite(re.escape(top) + r"[/\\]", "")
            rewrite(re.escape(top) + r"(?![\w./\\-])", ".")
    for home in _homes():
        rewrite(re.escape(home) + r"(?![\w.-])", "~")
        rewrite(_SLUG_LEFT + _home_slug(home) + r"(?:-[^/\s`'\")\]]*)?(?![\w.])", "<project>")
    return text, count


# Local paths the store guard replaced, since the last `take_masked`, in the documents as they were
# stored (text already there and its copies in the history included): excerpts per original line.
_MASKED: Counter[str] = Counter()


def take_masked() -> int:
    """How many excerpts the store guard replaced in what it stored since the last call, forgetting
    them."""
    count = sum(_MASKED.values())
    _MASKED.clear()
    return count


def secret_mask(text: str) -> tuple[str, bytearray]:
    """The secrets of `text` that stand outside a URL: `text` with each one filled with `*`, its
    length kept so a position in it is a position in `text`, and a 1 at each position to hide."""
    hidden = bytearray(len(text))

    def fill(match: re.Match[str]) -> str:
        start = match.end(1) if match.re.groups else match.start()
        hidden[start:match.end()] = b"\1" * (match.end() - start)
        return match.string[match.start():start] + "*" * (match.end() - start)

    # Every token is read on the text as it came: filling one first takes the start of the next
    # when the two are glued.
    chars = list(text)
    for pattern in _BARE_TOKENS.values():
        for match in pattern.finditer(text):
            start, end = match.span()
            hidden[start:end] = b"\1" * (end - start)
            chars[start:end] = "*" * (end - start)
    filled = "".join(chars)
    for pattern in _NAMED_SECRETS:
        filled = pattern.sub(fill, filled)
    for pattern in _QUOTED_PASSWORDS:
        _quoted(pattern, text, hidden)
    for match in _SPACED_PASSWORD.finditer(text):
        fill(match)     # only `hidden` is wanted
    return filled, hidden


def _quoted(pattern: re.Pattern[str], text: str, hidden: bytearray) -> None:
    """Hide the value of each match of `pattern` whose quote, the last of its first group, opens
    one. A quote that closes a name quoted before it, as in `'password=' is not set`, opens none."""
    position, read, inside = 0, 0, False
    while match := pattern.search(text, position):
        at = match.end(1) - 1
        quote = text[at]
        # Whether a `quote` is open on this line before `at`; an apostrophe after a letter opens none.
        for index in range(read, at):
            if text[index] == "\n":
                inside = False
            elif text[index] == quote:
                inside = not inside and (index == 0 or not text[index - 1].isalnum())
        read = at
        after = text[at + 1:at + 2]      # a closing quote is followed by a blank or punctuation
        if inside and (not after or after.isspace() or after in ".,;:!?)]}"):
            position = match.start() + 1    # what follows may hold a real one
        else:
            hidden[match.end(1):match.end()] = b"\1" * (match.end() - match.end(1))
            # Under a loose quote the next match is still looked for inside this one, as before.
            position = match.start() + 1 if inside else match.end()


def shown_error(text: str) -> str:
    """A tool's own words as a message may carry them: no credential and no whole home path."""
    return normalize_paths(without_credentials(text))


def guard_text(text: str, root: str | None = None,
               previous: str | None = None) -> tuple[str, list[Finding]]:
    """The specs store guard: normalize the paths, then scan what is left with the generic
    patterns, the path patterns and — when it exists — the denylist.

    With the `previous` document, only the lines it does not already hold are judged, the
    model `pre-push` follows: a legacy spec that predates the gate stays writable, and what a
    write adds is still refused."""
    clean = normalize_paths(text, root)
    findings = scan_text("spec", clean, patterns(require_denylist=False))
    if previous is not None and findings:
        held = set(normalize_paths(previous, root).splitlines())
        lines = clean.splitlines()
        findings = [f for f in findings if lines[f.line - 1] not in held]
    return clean, findings


def store_refusal(findings: list[Finding]) -> dict:
    """The ready-to-emit refusal a store write gets when `guard_text` found anything."""
    first = findings[0]
    return {
        "code": "sp-leak", "exit": 2,
        "findings": [f.as_dict() for f in findings],
        "message": f"the text matches the leak gate ([{first.label}] at line {first.line}"
                   f"{f' and {len(findings) - 1} more' if len(findings) > 1 else ''}); "
                   "remove the content and write again — nothing was written",
    }


def guard_store_write(text: str, root: str | None, previous: str | None,
                      refusal: type[Exception]) -> str:
    """The text a store write may land, or `refusal(store_refusal(...))` raised before anything
    is written — `refusal` is the caller's own exception type, so this module needs no backend."""
    clean, findings = guard_text(text, root, previous)
    if findings:
        raise refusal(store_refusal(findings))
    if clean != text:
        found = Counter()
        for line in text.split("\n"):
            found[line] += _normalized(line, root)[1]
        # The larger count of a line, never the sum: a write retried on a lost swap counts once.
        for line, count in found.items():
            _MASKED[line] = max(_MASKED[line], count)
    return clean


def _git(root: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def _is_binary(blob: bytes) -> bool:
    return b"\0" in blob[:8192]


def scan_staged(root: str, pats: dict[str, re.Pattern[str]]) -> list[Finding]:
    """The index version of every staged file and the email that will sign the commit."""
    email = subprocess.run(["git", "config", "user.email"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", errors="replace").stdout
    findings = scan_text("git config user.email", email, pats)
    for path in _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMRT", "-z").split("\0"):
        if not path:
            continue
        blob = subprocess.run(["git", "show", f":{path}"], cwd=root, check=True,
                              capture_output=True).stdout
        if not _is_binary(blob):
            findings.extend(scan_text(path, blob.decode("utf-8", errors="replace"), pats))
    return findings


def _known_commit(root: str, sha: str) -> bool:
    """Whether `sha` is a full object name this clone resolves to a commit."""
    if not _SHA.fullmatch(sha):
        return False
    return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=root,
                          capture_output=True).returncode == 0


class PushInputInvalid(subprocess.CalledProcessError):
    """A `pre-push` stdin field that is not a full object name. A `CalledProcessError`, so every
    verb that already refuses a failed git call refuses it too (exit 2), and the push is blocked
    rather than scanned over a set the field rewrote."""

    def __init__(self, field: str, value: str):
        super().__init__(2, ["pre-push"], stderr=f"pre-push stdin carries a {field} that is not "
                                                 f"a full object name: {value!r}")


def _is_zero(sha: str) -> bool:
    """git's null object name in either object format: 40 zeros (sha1) or 64 (sha256)."""
    return bool(_SHA.fullmatch(sha)) and not sha.strip("0")


def _commits_to_push(root: str, local_sha: str, remote_sha: str,
                     remote: str | None = None) -> list[str]:
    """The commits a push publishes: what the destination's remote-tracking refs and the ref's old
    tip do not have yet, so a merge of an already published base is not judged again. Without the
    destination's name only the old tip is excluded, and a new ref is judged whole: a commit
    already on another remote may still be new to this one. An old tip this clone does not have
    (the remote moved and nothing was fetched) is judged as a new ref, so the cut is never
    narrower than with no old tip at all. A local sha that is not a full object name refuses
    (`PushInputInvalid`): it never reaches `git rev-list` as an option or a revision."""
    if _is_zero(local_sha):
        return []
    if not _SHA.fullmatch(local_sha):
        raise PushInputInvalid("local sha", local_sha)
    if not _is_zero(remote_sha) and _known_commit(root, remote_sha):
        revs = [local_sha, "--not", remote_sha]
        if remote:
            revs.append(f"--remotes={remote}")
    elif remote:
        revs = [local_sha, "--not", f"--remotes={remote}"]
    else:
        revs = [local_sha]
    return _git(root, "rev-list", *revs).split()


def _added_lines(patch: str) -> list[str]:
    """The `+` rows of a patch, without its `+++ <path>` headers: a header follows `--- `, so an
    added line that itself starts with `++` is still judged."""
    added, previous = [], ""
    for row in patch.splitlines():
        if row.startswith("+") and not (row.startswith("+++ ") and previous.startswith("--- ")):
            added.append(row[1:])
        previous = row
    return added


def scan_push(root: str, hook_input: str, pats: dict[str, re.Pattern[str]],
              remote: str | None = None) -> list[Finding]:
    """Emails, messages and added lines of every commit named by `pre-push`'s stdin lines
    (`<local ref> <local sha> <remote ref> <remote sha>`); `remote` is the destination's name,
    the hook's first argument."""
    findings: list[Finding] = []
    seen: set[str] = set()
    for line in hook_input.splitlines():
        fields = line.split()
        if len(fields) != 4:
            continue
        for sha in _commits_to_push(root, fields[1], fields[3], remote):
            if sha in seen:
                continue
            seen.add(sha)
            header = _git(root, "show", "-s", "--format=%ae%n%ce%n%B", sha)
            findings.extend(scan_text(f"commit {sha[:12]} (header)", header, pats))
            added = _added_lines(
                _git(root, "show", "--format=", "--unified=0", "--no-color", sha))
            findings.extend(scan_text(f"commit {sha[:12]} (diff)", "\n".join(added), pats))
    return findings


def scan_all(root: str, pats: dict[str, re.Pattern[str]]) -> list[Finding]:
    """Every tracked file as it is in the working tree."""
    findings: list[Finding] = []
    for path in _git(root, "ls-files", "-z").split("\0"):
        file = Path(root, path)
        if not path or not file.is_file():
            continue
        blob = file.read_bytes()
        if not _is_binary(blob):
            findings.extend(scan_text(path, blob.decode("utf-8", errors="replace"), pats))
    return findings
