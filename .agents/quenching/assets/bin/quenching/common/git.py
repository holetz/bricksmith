"""The two ways this tool asks git a question — one that reads absence as a fact,
and one that reads git's own message and exit code.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import threading
import contextlib
import functools
import os
import signal
import time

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


_DEADLINE = threading.local()


@contextlib.contextmanager
def deadline(seconds: float):
    """One time limit for everything this thread does inside: a network command waits no longer
    than what is left of it (`time_left`). A limit already running that ends sooner stands."""
    held = getattr(_DEADLINE, "at", None)
    at = time.monotonic() + seconds
    _DEADLINE.at = at if held is None else min(at, held)
    try:
        yield
    finally:
        _DEADLINE.at = held


def time_left() -> float | None:
    """Seconds left of this thread's `deadline`, never below zero; None with none running."""
    at = getattr(_DEADLINE, "at", None)
    return None if at is None else max(0.0, at - time.monotonic())


def _children(pid: int) -> list[int]:
    """The processes whose parent is `pid`, from `/proc`, else from `ps`; [] when neither says."""
    import subprocess
    pairs = []
    try:
        if os.path.isdir("/proc/self"):
            for name in filter(str.isdigit, os.listdir("/proc")):
                try:
                    with open(f"/proc/{name}/stat", "rb") as handle:
                        # The command name is in parentheses and may hold spaces.
                        pairs.append((int(name), int(handle.read().rpartition(b")")[2].split()[1])))
                except (OSError, ValueError, IndexError):
                    continue
        else:
            listed = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, timeout=10)
            pairs = [tuple(map(int, line.split())) for line in listed.stdout.splitlines()]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [child for child, parent in pairs if parent == pid]


def _kill_tree(process) -> None:
    """Kill `process` and every process it started that still descends from it. One that detached
    itself (an ssh ControlMaster, a credential daemon) no longer does, and is left alone; no
    process group is made, so the terminal's Ctrl-C and ssh's prompt keep working."""
    import subprocess
    if process.poll() is not None:
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                           capture_output=True, timeout=10)
        process.kill()
        return
    found = [process.pid]
    with contextlib.suppress(OSError):
        os.kill(process.pid, signal.SIGSTOP)     # stopped first, so none forks during the walk
    for pid in found:
        for child in _children(pid):
            with contextlib.suppress(OSError):
                os.kill(child, signal.SIGSTOP)
                found.append(child)
    for pid in found:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def run_network(argv: list[str], *, timeout: float, input: bytes | None = None,
                cwd: str | None = None, env: dict | None = None):
    """`subprocess.run(capture_output=True)` for a git command that reaches a remote: a timeout or
    an interrupt also ends what git started (ssh, a remote helper, a hook), and nothing waits on a
    pipe a detached process still holds."""
    import subprocess
    process = subprocess.Popen(argv, stdin=None if input is None else subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env)
    try:
        out, err = process.communicate(input, timeout=timeout)
    except BaseException:
        _kill_tree(process)
        try:
            process.communicate(timeout=1)
        except (OSError, ValueError, subprocess.SubprocessError):
            if os.name != "nt":                  # closing under Windows' reader threads blocks
                for pipe in (process.stdin, process.stdout, process.stderr):
                    if pipe:
                        with contextlib.suppress(OSError):
                            pipe.close()
            with contextlib.suppress(subprocess.SubprocessError):
                process.wait(timeout=1)
        raise
    return subprocess.CompletedProcess(argv, process.returncode, out, err)


def network_command(argv: tuple) -> bool:
    """Whether this git command reaches a remote."""
    return not _NETWORK.isdisjoint(argv)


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


# The variables by which git takes a repository, index or work tree over the directory it runs in.
# A hook or a parent process leaks them: in the MCP server they would beat a call's `root`.
GIT_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                    "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE")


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


# `(repo, remote) -> URL` while one page is being read (`remotes_read_once`), else None.
_PAGE_REMOTES: dict[tuple[str, str], str] | None = None


@contextlib.contextmanager
def remotes_read_once():
    """Inside, a remote's URL is asked of git once: one page of the portal runs dozens of verbs,
    and each resolves the provider. The next page asks again, so a changed remote is seen."""
    global _PAGE_REMOTES
    outer, _PAGE_REMOTES = _PAGE_REMOTES, {} if _PAGE_REMOTES is None else _PAGE_REMOTES
    try:
        yield
    finally:
        _PAGE_REMOTES = outer


def read_remote_url(repo: str, name: str) -> str:
    """The remote's URL as git answers it, or an empty string."""
    held, key = _PAGE_REMOTES, (os.path.abspath(repo), name)
    if held is not None and key in held:
        return held[key]
    url = _git(repo, "remote", "get-url", name).strip()
    if held is not None and url:
        held[key] = url
    return url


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


_UNATTENDED = threading.local()
_NETWORK = frozenset({"fetch", "push", "ls-remote"})


@contextlib.contextmanager
def unattended():
    """git run by this thread inside here may ask nobody for anything: no terminal prompt, no askpass
    window, no interactive credential manager, ssh in batch mode. A credential helper or an ssh agent
    that answers alone keeps working. For a background thread, which has no person behind it."""
    held = getattr(_UNATTENDED, "on", False)
    _UNATTENDED.on = True
    try:
        yield
    finally:
        _UNATTENDED.on = held


def unattended_env(base: list[str], argv: tuple, env: dict | None, cwd: str | None = None) -> dict | None:
    """The environment of the git command `argv` run as `base`: `env` as it came, unless this thread is
    `unattended` and the command reaches a remote."""
    import subprocess
    if not getattr(_UNATTENDED, "on", False) or _NETWORK.isdisjoint(argv):
        return env
    env = dict(os.environ if env is None else env)
    ssh = env.get("GIT_SSH_COMMAND")
    if not ssh:
        try:
            found = subprocess.run([*base, "config", "--get", "core.sshCommand"], capture_output=True,
                                   timeout=git_timeout_s(), cwd=cwd, env=env)
            ssh = _text(found.stdout).strip()
        except (OSError, subprocess.SubprocessError):
            ssh = ""
    program = ssh or (f'"{env["GIT_SSH"]}"' if env.get("GIT_SSH") else "ssh")
    batch = "-batch" if "plink" in program.lower() else "-o BatchMode=yes"
    env.pop("SSH_ASKPASS", None)
    # An empty GIT_ASKPASS outranks `core.askPass` and `SSH_ASKPASS`. `LC_ALL` keeps git's own words
    # readable to whoever names the cause of a failure.
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", SSH_ASKPASS_REQUIRE="never",
               GCM_INTERACTIVE="never", GIT_SSH_COMMAND=f"{program} {batch}", LC_ALL="C")
    return env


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
        run = run_network if network_command(argv) else functools.partial(subprocess.run,
                                                                          capture_output=True)
        out = run(["git", *argv], timeout=seconds, cwd=cwd,
                  input=None if stdin is None else stdin.encode("utf-8"),
                  env=unattended_env(["git"], argv, env, cwd))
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
