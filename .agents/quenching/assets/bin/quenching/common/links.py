"""The shared-path link helpers: the sibling store's name, the link (a symlink, a junction on
Windows), its materialisation and the ignore check. Kept outside the `git` package so a reader of
the work area (`quenching.common.workarea`, and the handoff's local fallback through it) does not
pull the whole git pillar into its import graph; `quenching.git.worktree` and `quenching.git.ignored`
re-export these names for their existing readers."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath

from quenching.common.git import _git, _git_run, real_git_path
from quenching.common.paths import native_path


def _is_link(path: str) -> bool:
    """A symlink, or on Windows a directory junction (a reparse point `islink` misses before 3.12)."""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        return isjunction(path)
    try:
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _linked_part(root: str, relative: str) -> str | None:
    """The first component of `relative` under `root` that is a link, the last one included, as
    a `/` path; None when no write along it can be redirected."""
    parts = relative.replace(os.sep, "/").split("/")
    for n in range(1, len(parts) + 1):
        if _is_link(os.path.join(root, *parts[:n])):
            return "/".join(parts[:n])
    return None


def _safe_relative(rel: str) -> bool:
    """A manifest key or generated path that cannot name anything outside the folder it is joined
    to, on any system, spelled the one way its writer spells it (`./x` is a second name of `x`)."""
    path = PurePosixPath(rel)
    return (path.as_posix() == rel != "." and not path.is_absolute() and ".." not in path.parts
            and not PureWindowsPath(rel).drive and "\\" not in rel and "\0" not in rel)


def _outside(target: Path, rel: str) -> str | None:
    """Why a generated file at `rel` is refused: a symlink, at the file or above it, takes the path
    out of the target. `realpath` follows a chain, and a dangling link to where a write would land."""
    root = os.path.realpath(target) + os.sep
    real = os.path.realpath(target / rel)
    if real.startswith(root):
        return None
    parts = rel.split("/")
    link = next(way for way in ("/".join(parts[:n + 1]) for n in range(len(parts)))
                if not os.path.realpath(target / way).startswith(root))
    return f"{link} is a symlink that resolves it outside the target, to {real}"


def _checkout_root(repo: str) -> str:
    """The real root of the checkout holding `repo`: the nearest folder, itself included, with a
    `.git` entry; the file system's own root when there is none."""
    folder = os.path.realpath(repo)
    while not os.path.lexists(os.path.join(folder, ".git")) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
    return folder


def _git_folders(repo: str) -> set[tuple[int, int]]:
    """The identity of git's own folder and of the common one of `repo`, for `_in_git_dir`: what git
    answers, in one call, and always what the checkout's own `.git` names too (a folder, a link to
    one, the file of a linked worktree or a submodule). Git may be absent, may not trust the
    checkout, or may answer for the repository `GIT_DIR` names."""
    code, out, _ = _git_run(repo, "rev-parse", "--git-dir", "--git-common-dir", raw=True)
    folders = [real_git_path(repo, line) for line in out.splitlines()] if code == 0 else []
    root = _checkout_root(repo)
    own = os.path.join(root, ".git")
    try:
        if not os.path.isdir(own):
            own = real_git_path(root, _git_pointer(own).removeprefix("gitdir: "))
        folders.append(own)
        folders.append(real_git_path(own, _git_pointer(os.path.join(own, "commondir"))))
    except (OSError, ValueError):
        pass  # no checkout, or a git folder that is its own common one
    return {found for folder in folders if (found := _identity(folder))}


def _git_pointer(path: str) -> str:
    """The one line of a file where git names a folder, as git reads it."""
    return os.fsdecode(Path(path).read_bytes()).rstrip("\r\n")


def _identity(path: str) -> tuple[int, int] | None:
    try:
        found = os.stat(path)
    except (OSError, ValueError):
        return None
    return found.st_dev, found.st_ino


def _in_git_dir(repo: str, path: str, folders: set[tuple[int, int]]) -> bool:
    """Whether the real `path` is git's own folder or inside it, where a file can run as a hook.
    The `folders` git names are compared by identity, so letter case and short names do not matter;
    a `.git` in the path counts whatever git answers, for a folder it does not own or that is not
    there yet. A checkout cut inside a git folder (a worktree of a bare repository) is not git's:
    there what is above its root does not count."""
    root = _checkout_root(repo)
    inside = path if path == root else path.removeprefix(os.path.join(root, ""))
    if ".git" in inside.casefold().split(os.sep):
        return True
    ways = [path, *map(str, Path(path).parents)]
    if path == root or inside != path:
        ways = ways[:ways.index(root) + 1]
    return any(_identity(way) in folders for way in ways)


def _store_names(repo: str, relative: str) -> tuple[str, str] | None:
    """`(store, legacy)`: the sibling store of `relative` and the name it had before the leading
    dots were dropped (`.tmp` was `<repo>..tmp`, is `<repo>.tmp`); equal when nothing changed."""
    common = _git(repo, "rev-parse", "--git-common-dir").strip()
    if not common:
        return None
    legacy = relative.replace(os.sep, ".")
    name = legacy.lstrip(".") or legacy
    base = os.path.dirname(real_git_path(repo, native_path(common)))
    return f"{base}.{name}", f"{base}.{legacy}"


def _link_path(repo: str, relative: str) -> str:
    return os.path.join(repo, relative)


def _make_link(store: str, link: str) -> None:
    """Point `link` at the directory `store`.

    Outside Windows: a symlink, and its error propagates. On Windows a junction comes first,
    since it needs no symlink privilege (WinError 1314): `_winapi.CreateJunction` with absolute
    native paths, then `cmd /c mklink /J`, then `os.symlink` last. When all three fail, the
    OSError raised names every cause, so the real one is never hidden behind the 1314."""
    if os.name != "nt":
        os.symlink(store, link, target_is_directory=True)
        return
    # `cmd` reads a `/` inside `C:/x` as a switch, and a junction needs an absolute target
    target, native_link = os.path.abspath(native_path(store)), native_path(link)
    causes = []
    try:
        import _winapi  # CPython stdlib, Windows only
        create = getattr(_winapi, "CreateJunction", None)
    except ImportError:
        create = None
    if create is None:
        causes.append("CreateJunction: unavailable")
    else:
        try:
            create(target, native_link)
            return
        except OSError as exc:
            causes.append(f"CreateJunction: {exc}")
    try:
        result = subprocess.run(["cmd", "/c", "mklink", "/J", native_link, target],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        causes.append(f"mklink /J: {exc}")
    else:
        if result.returncode == 0:
            return
        output = (result.stderr or "").strip() or (result.stdout or "").strip()
        causes.append(f"mklink /J exited {result.returncode}: {output or '(no output)'}")
    try:
        os.symlink(store, link, target_is_directory=True)
        return
    except OSError as exc:
        causes.append(f"symlink: {exc}")
    raise OSError("no junction nor symlink could be created: " + "; ".join(causes))


def _remove_link(link: str) -> None:
    if os.path.islink(link):
        os.unlink(link)
    else:
        os.rmdir(link)


def _materialise(repo: str, relative: str, store: str) -> dict:
    link = _link_path(repo, relative)
    if _is_link(link):
        if os.path.realpath(link) == os.path.realpath(store):
            return {"path": relative, "store": store, "state": "unchanged"}
        _remove_link(link)
        _make_link(store, link)
        return {"path": relative, "store": store, "state": "repointed"}

    empty_directory = False
    if os.path.lexists(link):
        if os.path.isdir(link) and not os.listdir(link):
            empty_directory = True
        else:
            raise FileExistsError(link)

    os.makedirs(store, exist_ok=True)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    if empty_directory:
        os.rmdir(link)
    _make_link(store, link)
    return {"path": relative, "store": store, "state": "created"}


def _ignore_warning(repo: str, relative: str) -> str | None:
    code, _stdout, _stderr = _git_run(repo, "check-ignore", "--quiet", "--", relative)
    if code == 0:
        return None
    return f"'{relative}' is not covered by git check-ignore"
