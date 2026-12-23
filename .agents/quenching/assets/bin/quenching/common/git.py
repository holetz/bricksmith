"""The two ways this tool asks git a question — one that reads absence as a fact,
and one that reads git's own message and exit code.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import os

from quenching.common.remote import without_credentials

COMMAND_TIMEOUT_S = 60
TIMEOUT_ENV = "QUENCHING_GIT_TIMEOUT_S"


def git_timeout_s() -> float:
    """Seconds one git command may run: `$QUENCHING_GIT_TIMEOUT_S` when it is a positive number,
    else `COMMAND_TIMEOUT_S`. Read on every call, so a slow network is answered per process."""
    raw = os.environ.get(TIMEOUT_ENV, "").strip()
    try:
        value = float(raw)
    except ValueError:
        return COMMAND_TIMEOUT_S
    return value if value > 0 and value != float("inf") else COMMAND_TIMEOUT_S


def timeout_message(argv: list[str] | tuple[str, ...], seconds: float) -> str:
    """What a timed-out command says: the limit in force and how to raise it."""
    verb, rest = "command", iter(argv)
    for arg in rest:
        if arg in ("-c", "-C"):
            next(rest, None)
        elif not arg.startswith("-"):
            verb = arg
            break
    return (f"git {verb} timed out after {seconds:g}s; "
            f"set {TIMEOUT_ENV}=<seconds> to raise the limit")


def _git(cwd: str, *argv: str) -> str:
    """Stdout of one git command, or "" for every way it can fail — no git on PATH, not a
    repo, a nonzero exit. Every caller treats absence as "this repo has no git facts",
    which is a real state and never an error."""
    import subprocess
    try:
        out = subprocess.run(["git", *argv], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=git_timeout_s(),
                             cwd=cwd if os.path.isdir(cwd) else ".")
        return out.stdout if out.returncode == 0 else ""
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


_REMOTE_URLS: dict[tuple[str, str], str] = {}


def remember_remote_url(repo: str, name: str, url: str) -> None:
    """Keep a remote's URL already read in this process, so the next reader spawns no git.
    An empty URL is not kept: absence is asked again, never assumed."""
    if url:
        _REMOTE_URLS[(os.path.abspath(repo), name)] = url


def remembered_remote_url(repo: str, name: str) -> str | None:
    """The URL `remember_remote_url` kept for this repository and remote, or None."""
    return _REMOTE_URLS.get((os.path.abspath(repo), name))


_NO_REMOTE: dict[tuple[str, str], tuple[int, int]] = {}


def _config_stamp(repo: str) -> tuple[int, int] | None:
    """`(mtime_ns, size)` of the repository's own `.git/config`; None when it has none there
    (a linked worktree, a bare repository), so nothing is remembered for it."""
    try:
        st = os.stat(os.path.join(repo, ".git", "config"))
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def inside_git(path: str) -> bool:
    """Whether `path` can be a repository at all: `.git` at or above it, or a bare layout."""
    if os.environ.get("GIT_DIR"):
        return True
    walk = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(walk, ".git")):
            return True
        up = os.path.dirname(walk)
        if up == walk:
            break
        walk = up
    return os.path.isdir(os.path.join(path, "objects")) and os.path.isfile(os.path.join(path, "HEAD"))


def remote_known_absent(repo: str, name: str) -> bool:
    """True when this process already found `name` missing in `repo` and its `.git/config` has
    not changed since, or when `repo` is no repository at all: no git needs to be asked."""
    if not inside_git(repo):
        return True
    stamp = _config_stamp(repo)
    return stamp is not None and _NO_REMOTE.get((os.path.abspath(repo), name)) == stamp


def remember_remote_absent(repo: str, name: str) -> None:
    stamp = _config_stamp(repo)
    if stamp is not None:
        _NO_REMOTE[(os.path.abspath(repo), name)] = stamp


_ORIGIN_PREFIX = "refs/remotes/origin/"
_HEADS_PREFIX = "refs/heads/"


def origin_head_branch(cwd: str) -> str | None:
    """The branch `origin/HEAD` points at, whole — `refs/remotes/origin/team/main` is
    `team/main`. The prefix is stripped, never cut at the last `/`: a branch name may carry
    slashes. None when `origin/HEAD` is absent or points outside `origin`."""
    ref = _git(cwd, "symbolic-ref", "refs/remotes/origin/HEAD").strip()
    if not ref.startswith(_ORIGIN_PREFIX):
        return None
    return ref[len(_ORIGIN_PREFIX):] or None


def short_branch(name: str) -> str:
    """`refs/heads/<name>` as `<name>`, whole; a name without that prefix is returned as is."""
    return name[len(_HEADS_PREFIX):] if name.startswith(_HEADS_PREFIX) else name


def _text(data: bytes | str | None) -> str:
    """Captured output read as text mode would: UTF-8, `errors="replace"`, universal newlines."""
    if not data:
        return ""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return data.replace("\r\n", "\n").replace("\r", "\n")


def _git_run(cwd: str, *argv: str, stdin: str | None = None,
             env: dict[str, str] | None = None, raw: bool = False) -> tuple[int, str, str]:
    """Exit code, stdout AND stderr of one git command — the two halves `_git` throws away.

    A SIBLING of `_git`, never a change to it: every existing caller reads `""` as "this repo
    has no git facts", which is a real state and never an error. Creating a worktree needs the
    opposite reading — the difference between "the branch is not there" and "git could not
    answer" is what decides whether a branch gets created — and it needs git's own message to
    quote back in a refusal. That message names the remote's URL, so it comes back without the
    credential the URL may carry.

    A cwd that does not exist is `127` and no subprocess, where `_git` falls back to `"."`.
    That fallback is harmless when the answer is only ever read as a fact; here it would run
    `git worktree add` in whatever directory the process happens to sit in.

    `stdin` crosses the pipe as UTF-8 bytes: a text-mode pipe writes `\\n` as `os.linesep`, so on
    Windows `git mktree` would name the entry `lease.json\\r`. The output keeps the text-mode
    contract (UTF-8, `errors="replace"`, `\\r\\n` and `\\r` read as `\\n`), except the stdout of a
    `raw` read: every byte of a `-z` path survives, an invalid one as a surrogate for `path_text`."""
    import subprocess
    if not os.path.isdir(cwd):
        return 127, "", f"not a directory: {cwd}"
    seconds = git_timeout_s()
    try:
        out = subprocess.run(["git", *argv], capture_output=True, timeout=seconds, cwd=cwd,
                             input=None if stdin is None else stdin.encode("utf-8"), env=env)
        text = out.stdout.decode("utf-8", "surrogateescape") if raw else _text(out.stdout)
        return out.returncode, text, without_credentials(_text(out.stderr))
    except subprocess.TimeoutExpired:
        return 124, "", timeout_message(argv, seconds)
    except (OSError, ValueError, subprocess.SubprocessError) as e:   # noqa: BLE001
        return 127, "", without_credentials(str(e))


_ESCAPES = {7: "a", 8: "b", 9: "t", 10: "n", 11: "v", 12: "f", 13: "r", 34: '"', 92: "\\"}


def quote_path(path: str) -> str:
    """`path` in git's own quoted form (`"caf\\351.md"`): one line of ASCII, nothing lost."""
    return '"' + "".join(
        "\\" + _ESCAPES[b] if b in _ESCAPES else chr(b) if 32 <= b < 127 else f"\\{b:03o}"
        for b in path.encode("utf-8", "surrogateescape")) + '"'


SAFE = ("--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
        "-c", "log.showSignature=false")


def real_git_path(cwd: str, said: str) -> str:
    """The real absolute path of one line `git rev-parse` printed in `cwd`, where a relative path
    starts. `--path-format=absolute` is not used for it: a git older than 2.31 does not refuse the
    option, it prints it back as a first line and exits 0."""
    return os.path.realpath(os.path.join(cwd, said))


def path_text(path: str) -> str:
    """How a payload writes a path of a `raw` read: as it is on disk, or quoted when it is not
    UTF-8. A name that itself looks quoted is quoted too, so two files never share one text."""
    looks_quoted = len(path) > 1 and path[0] == path[-1] == '"' and "\\" in path
    if looks_quoted or any("\udc80" <= c <= "\udcff" for c in path):
        return quote_path(path)
    return path


def status_records(out: str) -> list[tuple[str, str, str | None]]:
    """`(XY, path, origin)` of each entry of a `raw` `status --porcelain -z`; `origin` only on a
    rename or a copy, whose old path is the next NUL field."""
    fields = iter(out.split("\0"))
    return [(f[:2], f[3:], next(fields, "") if set(f[:2]) & {"R", "C"} else None)
            for f in fields if f]


def status_lines(out: str) -> list[str]:
    """The same entries as porcelain lines (`XY path`, `R  old -> new`), each path by `path_text`.
    A side of a rename that carries the arrow itself is quoted, so the line splits one way only."""
    def side(path: str) -> str:
        return quote_path(path) if " -> " in path else path_text(path)
    return [f"{xy} {path_text(path)}" if old is None else f"{xy} {side(old)} -> {side(path)}"
            for xy, path, old in status_records(out)]
