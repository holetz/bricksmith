"""The shared-path link helpers: the sibling store's name, the link (a symlink, a junction on
Windows), its materialisation and the ignore check. Kept outside the `git` package so a reader of
the work area (`quenching.common.workarea`, and the handoff's local fallback through it) does not
pull the whole git pillar into its import graph; `quenching.git.worktree` and `quenching.git.ignored`
re-export these names for their existing readers."""
from __future__ import annotations

import os
import stat
import subprocess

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
