"""The one parser for git remote URLs: host, provider, cache key, GitHub `owner/name`, and the form
a message may show."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


# What stands before the host's `@`: the whole authority up to its last `@`, or, when a password
# carries a raw `/`, everything up to the next one (a numeric port is no password).
_USERINFO_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9+.-]{0,30})://"
    r"([^\s/]*|[^\s/@:\[]*:(?!\d+(?:[/\s]|$))[^\s@]*)@")
# `user:password@host:`, the way ssh names the destination it was given in its own errors.
_SSH_LOGIN_RE = re.compile(r"(?<![^\s'\"(])([^\s/:@'\"(]+:[^\s/]+)@(?=[\w.-]+:)")
_SSH_SCHEMES = ("ssh", "git+ssh", "ssh+git")


def _shown_login(userinfo: str) -> str:
    """The part of an SSH `user:password` a message keeps: the `git` every forge shares, or nothing."""
    return "git@" if re.split(r":|%3a", userinfo, maxsplit=1, flags=re.I)[0] == "git" else ""


def without_credentials(text: str) -> str:
    """`text`, a remote URL or a message that quotes one, with no embedded credential. Host, port and
    path stay. An SSH user with no password stays too: it is the login the command needs.

    For what is shown or written to a file only: a command, a comparison or the choice of a provider
    reads the real URL."""
    if "@" not in text:
        return text

    def shown(match: re.Match) -> str:
        scheme, userinfo = match.groups()
        if scheme.lower() not in _SSH_SCHEMES:
            return f"{scheme}://"
        if ":" not in userinfo and "%3a" not in userinfo.lower():
            return match.group(0)
        return f"{scheme}://{_shown_login(userinfo)}"

    text = _USERINFO_RE.sub(shown, text)
    return _SSH_LOGIN_RE.sub(lambda match: _shown_login(match.group(1)), text)


# The hosts that are GitHub itself. Any other name, `work.github.com` included, may be an SSH alias.
_GITHUB_HOSTS = ("github.com", "ssh.github.com", "www.github.com")


def remote_host(remote: str) -> str:
    """Return the lower-cased host of an SSH/scp/HTTPS remote, without user or port."""
    host = remote.strip().split("#", 1)[0]
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.rsplit("@", 1)[-1]
    return host.split("/", 1)[0].split(":", 1)[0].lower()


def host_provider(host: str) -> str | None:
    """The provider a host names by itself: `github`, `azure-boards`, or None."""
    if host == "github.com" or host.endswith(".github.com"):
        return "github"
    if (host == "dev.azure.com" or host.endswith(".dev.azure.com")
            or host == "visualstudio.com" or host.endswith(".visualstudio.com")):
        return "azure-boards"
    return None


# Forges whose own host says the repository is on neither supported provider.
_OTHER_FORGES = ("gitlab.com", "bitbucket.org", "codeberg.org")
_AZURE_SSH_PATH_RE = re.compile(r"v3/([\w.-]+)/([^/]+)/([^/]+)")
_GITHUB_PATH_RE = re.compile(r"[\w.-]+/[\w.-]+")


def _alias_path(remote: str) -> str | None:
    """The path of an SSH remote whose host may be an alias of `~/.ssh/config`, or None."""
    value = remote.strip()
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.scheme not in ("ssh", "git+ssh"):
            return None
        path = parsed.path
    else:
        left, separator, path = value.partition(":")
        # A slash before the colon is a local path, and a one-letter host a Windows drive.
        if not separator or "/" in left or "\\" in left or len(left) < 2:
            return None
    host = remote_host(value)
    if not host or host_provider(host) or host in _OTHER_FORGES:
        return None
    return path.strip("/")


def alias_provider(remote: str) -> str | None:
    """The provider whose path shape an unrecognized SSH host carries: `v3/<org>/<project>/<repo>`
    is Azure, `<owner>/<repo>` fits GitHub. A shape is not proof: it only bounds a declaration."""
    path = _alias_path(remote)
    if path is None:
        return None
    if _AZURE_SSH_PATH_RE.fullmatch(path):
        return "azure-boards"
    return "github" if _GITHUB_PATH_RE.fullmatch(path) else None


def declared_provider(remote: str, declared: object) -> str | None:
    """`declared` when the host of `remote` may be an SSH alias and its path has that provider's
    shape. The alias is never resolved: `ssh -G` runs the `Match exec` of the person's config."""
    shape = alias_provider(remote) if declared else None
    return shape if shape == declared else None


def azure_target(remote: str) -> tuple[str, str, str] | None:
    """`(organization URL, project, repository)` an Azure remote names, in every URL form Azure
    hands out and behind an SSH alias, or None when `remote` is not Azure or names no repository."""
    value = remote.strip()
    host = remote_host(value)
    if host_provider(host) != "azure-boards" and alias_provider(value) != "azure-boards":
        return None
    path = urlsplit(value).path if "://" in value else value.partition(":")[2]
    parts = [unquote(part) for part in path.split("/") if part]
    if parts[:1] == ["v3"]:
        org, rest = (parts[1], parts[2:]) if len(parts) == 4 else ("", [])
    else:
        if host.endswith(".visualstudio.com"):
            user = value.split("://", 1)[-1].partition("@")[0]
            org = user if host == "vs-ssh.visualstudio.com" else host.split(".", 1)[0]
            if parts and parts[0].lower() == "defaultcollection":
                parts = parts[1:]
        else:
            org, parts = (parts[0], parts[1:]) if parts else ("", [])
        marker = next((i for i, part in enumerate(parts) if part in ("_git", "_ssh")), None)
        if marker is None:
            return None
        named = [part for part in parts[marker + 1:] if part not in ("_optimized", "_full")]
        # A repository named after its project is offered without the project segment.
        rest = (parts[:marker] or named) + named
    if not re.fullmatch(r"[\w.-]+", org) or len(rest) != 2:
        return None
    return f"https://dev.azure.com/{org}", rest[0], rest[1]


def azure_org(value: str) -> str:
    """The organization URL `value` names, as `azure_target` writes it: `dev.azure.com/<org>`,
    `<org>.visualstudio.com` and a bare name are one organization. Any other URL stays as given."""
    value = unquote(value.strip()).rstrip("/")
    bare = value.split("://", 1)[-1].rsplit("@", 1)[-1]
    host, _, path = bare.partition("/")
    if host.lower() == "dev.azure.com" and path:
        name = path.split("/", 1)[0]
    elif host.lower().endswith(".visualstudio.com"):
        name = host.split(".", 1)[0]
    elif value and re.fullmatch(r"[\w-]+", value):
        name = value
    else:
        return value
    return f"https://dev.azure.com/{name}"


def azure_undetected(remote: str) -> tuple[str, str, str] | None:
    """`azure_target` where `az --detect` does not recognize the host and would answer from the
    machine's default organization."""
    host = remote_host(remote)
    if host in ("dev.azure.com", "ssh.dev.azure.com") or host.endswith(".visualstudio.com"):
        return None
    return azure_target(remote)


def normalize_remote(remote: str) -> str:
    """Normalize SSH/scp and HTTPS remotes to one case-insensitive cache key."""
    value = remote.strip()
    if not value:
        return ""
    if "://" in value:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        path = parsed.path
    else:
        left, separator, path = value.partition(":")
        host = left.rsplit("@", 1)[-1] if separator else ""
    if not host or not path:
        return ""
    path = path.split("?", 1)[0].split("#", 1)[0].strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return f"https://{host.lower()}/{path.lower()}"


def is_github(remote: str) -> bool:
    """Whether the host of `remote`, compared whole, is GitHub itself and needs no proof."""
    return remote_host(remote) in _GITHUB_HOSTS


def github_slug(remote: str) -> str:
    """Return `owner/name` for a github.com remote, or an empty string."""
    match = _GITHUB_REMOTE_RE.search(remote) if is_github(remote) else None
    return f"{match.group(1)}/{match.group(2)}" if match else ""
