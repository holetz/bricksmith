"""Version compatibility of a registered project against the app's `cq` (decision D14, epic 732).

A project is usable when the major part of its installed `.agents/quenching/VERSION` equals the
major part of this `cq`. Any other major is incompatible, older or newer, and every write to it is
refused by the central server except the confirmed deploy that updates it. A project with no
readable `X.Y.Z` there (never deployed) has nothing to compare: `compatible` is None, not False.
"""
from __future__ import annotations

import os

from quenching.common.version import VERSION

VERSION_FILE = os.path.join(".agents", "quenching", "VERSION")


def major_of(version) -> int | None:
    """The major part of `X.Y.Z`, or None when it is not one."""
    if not isinstance(version, str):
        return None
    head = version.strip().split(".", 1)[0]
    return int(head) if head.isdigit() else None


def installed_version(root: str) -> str | None:
    """The project's installed version, or None when the file is absent or not `X.Y.Z`."""
    try:
        with open(os.path.join(root, VERSION_FILE), encoding="utf-8") as stream:
            text = stream.read().strip()
    except OSError:
        return None
    return text if major_of(text) is not None else None


def check(root: str) -> dict:
    """`{compatible, installedVersion, version, offer}`; `offer` is empty unless incompatible."""
    installed = installed_version(root)
    mine, theirs = major_of(VERSION), major_of(installed)
    compatible = None if theirs is None else theirs == mine
    offer = ""
    if compatible is False:
        offer = ("update the project with the Módulos page (POST /api/deploy)" if theirs < mine
                 else "this project is newer than the app: update the app")
    return {"compatible": compatible, "installedVersion": installed, "version": VERSION,
            "offer": offer}
