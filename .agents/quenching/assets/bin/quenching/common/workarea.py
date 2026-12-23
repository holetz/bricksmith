"""The work area: where an agent puts the temporary files it makes and exchanges.

A repository declares it in `shared.workArea` (a repo-relative path, `.tmp` in a target that keeps
one). Declared, the area lives in the PRIMARY checkout, so a session in a worktree and one in the
primary write to the same place, and it is shared by definition: `cq git worktree link` links it
into every checkout beside `shared.sharedPaths`. Undeclared, the area is the legacy `.quenching/`
of the current checkout and every subject keeps the name it had, so a target that declares nothing
sees no change.

One folder per subject at the area's root (`/docs/standards/agents/ephemeral-writes.md` §The work
area):

- `specs/<id>/` — what one spec keeps for a while (a preview, an extraction, an input exchanged
  between the worker, the conductor and the verifier);
- `handoffs/` — handoff drafts and local handoffs;
- `improve/<YYYY-MM-DD>/` — the improve map;
- `etc/<YYYYMMDD_HHMMSS>_<slug>/` — any other agent work, a spec running or not;
- any other kebab-case subject, as a plain folder.

`ensure` creates the subject's folder and, when `shared.workArea` is declared and the primary
checkout has no link for it yet, the link to the shared sibling store (the same `_materialise`
`cq git worktree link` runs), so the first write already lands where every worktree sees it. A
real directory where the link would be is used as it is, with a warning: it is never moved or
removed here. `cq git workarea` prints what `ensure` returns.
"""
from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from datetime import datetime

from quenching.common.config import load_config, namespace
from quenching.common.git import real_git_path
from quenching.common.links import _ignore_warning, _is_link, _materialise, _store_names
from quenching.common.paths import native_path

LEGACY = ".quenching"
# The legacy names an undeclared area keeps, so the default destinations do not move.
LEGACY_NAMES = {"handoffs": "handoff"}
SUBJECT_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SPEC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SLUG_MAX = 48
LAYOUT = {
    "specs": "specs/<id>/ — what one spec keeps for a while",
    "handoffs": "handoffs/ — handoff drafts and local handoffs",
    "improve": "improve/<YYYY-MM-DD>/ — the improve map",
    "etc": "etc/<YYYYMMDD_HHMMSS>_<slug>/ — any other agent work",
}


class WorkAreaRefusal(ValueError):
    """A subject or key the layout refuses; `err` is the refusal payload."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.err = {"code": code, "message": message}


def declared(shared: dict) -> str | None:
    """The declared `shared.workArea`, repo-relative and normalised; None when absent or invalid
    (absolute, `.`, or escaping the root)."""
    value = shared.get("workArea") if isinstance(shared, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    relative = os.path.normpath(value.strip().rstrip("/\\"))
    if os.path.isabs(relative) or relative in (".", "..") or relative.startswith(f"..{os.sep}"):
        return None
    return relative


def primary_checkout(repo: str) -> str:
    """The primary checkout of `repo` (the parent of git's common `.git`); `repo` itself when git
    cannot answer or the common directory is not named `.git`."""
    try:
        done = subprocess.run(["git", "-C", repo, "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return repo
    said = done.stdout.strip() if done.returncode == 0 else ""
    common = real_git_path(repo, said) if said else ""
    if not common or os.path.basename(common) != ".git":
        return repo
    return os.path.dirname(common)


def slug(text: str) -> str:
    """ASCII kebab-case, at most `SLUG_MAX` characters, cut on a word boundary."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[a-z0-9]+", folded.lower())
    out = ""
    for word in words:
        candidate = f"{out}-{word}" if out else word
        if len(candidate) > SLUG_MAX:
            break
        out = candidate
    return out or (words[0][:SLUG_MAX] if words else "")


def subject_parts(subject: str, *, spec: str | None = None, slug_text: str | None = None,
                  now: datetime | None = None, is_declared: bool = True) -> list[str]:
    """The path segments of one subject under the area's root; raises `WorkAreaRefusal`."""
    if not SUBJECT_RE.match(subject or ""):
        raise WorkAreaRefusal("git-workarea-subject",
                              f"'{subject}' is not a kebab-case subject (specs, handoffs, "
                              "improve, etc, or another kebab-case name)")
    name = subject if is_declared else LEGACY_NAMES.get(subject, subject)
    if subject == "specs":
        key = (spec or "").strip()
        if not SPEC_RE.match(key):
            raise WorkAreaRefusal("git-workarea-spec-required",
                                  "the specs subject needs --spec <id>: specs/<id>/")
        return [name, key]
    if subject == "etc":
        cut = slug(slug_text or "")
        if not cut:
            raise WorkAreaRefusal("git-workarea-slug-required",
                                  "the etc subject needs --slug <short description>: "
                                  "etc/<YYYYMMDD_HHMMSS>_<slug>/")
        stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
        return [name, f"{stamp}_{cut}"]
    if subject == "improve":
        return [name, (now or datetime.now()).strftime("%Y-%m-%d")]
    return [name]


def area_root(repo: str, shared: dict) -> tuple[str, str, bool]:
    """`(absolute root, relative name, declared)`: the declared area in the primary checkout, or
    the legacy `.quenching/` of `repo`."""
    relative = declared(shared)
    if relative is None:
        return os.path.join(repo, LEGACY), LEGACY, False
    return os.path.join(primary_checkout(repo), relative), relative, True


def _link_state(primary: str, relative: str) -> tuple[str, str | None]:
    """Materialise the declared area's link in the primary checkout; `(state, warning)`."""
    link = os.path.join(primary, relative)
    if _is_link(link):
        return "linked", _ignore_warning(primary, relative)
    if os.path.isdir(link) and os.listdir(link):
        return "real-directory", (f"'{relative}' is a real directory in the primary checkout, not "
                                  "linked to the shared store; worktrees reach it only once "
                                  "`cq git worktree link` can link it")
    names = _store_names(primary, relative)
    if names is None:
        os.makedirs(link, exist_ok=True)
        return "real-directory", "git could not resolve the common directory; the area is local"
    try:
        _materialise(primary, relative, names[0])
    except OSError as exc:
        os.makedirs(link, exist_ok=True)
        return "real-directory", f"could not link '{relative}' to '{names[0]}': {exc}"
    return "created", _ignore_warning(primary, relative)


def ensure(repo: str, subject: str | None = None, *, spec: str | None = None,
           slug_text: str | None = None) -> dict:
    """The subject's folder, created; the payload `cq git workarea` prints. Raises
    `WorkAreaRefusal` on a subject or key the layout refuses."""
    config = load_config(repo)
    if config.get("migrationRefusal"):
        refusal = config["migrationRefusal"]
        raise WorkAreaRefusal(refusal.get("code", "git-workarea-config"),
                              refusal.get("message", "the configuration cannot be read"))
    shared = namespace(config, "shared")
    root, relative, is_declared = area_root(repo, shared)
    parts = subject_parts(subject, spec=spec, slug_text=slug_text,
                          is_declared=is_declared) if subject else []
    payload = {"ok": True, "declared": is_declared, "area": relative.replace(os.sep, "/"),
               "root": native_path(root), "subject": subject, "link": None}
    if is_declared:
        state, warning = _link_state(primary_checkout(repo), relative)
        payload["link"] = state
        if warning:
            payload["warning"] = warning
    path = os.path.join(root, *parts)
    os.makedirs(path, exist_ok=True)
    payload["path"] = native_path(path)
    if not subject:
        payload["layout"] = LAYOUT
    return payload
