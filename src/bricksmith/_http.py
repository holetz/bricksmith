"""The one HTTP opener every outbound call under ``bricksmith`` sends through: it never follows a redirect.

urllib's default opener re-issues a 3xx request to the ``Location`` target and copies every
non-content header, ``Authorization`` included, so a redirect would hand the credential to any host.
With this opener a 3xx surfaces as ``urllib.error.HTTPError`` and nothing is re-sent. Only the standard
library is imported, and the root package never imports this module.
"""

from __future__ import annotations

import urllib.request
from http.client import HTTPException
from urllib.parse import urlsplit

REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: re-issuing the request would carry the credential to the target."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:  # type: ignore[override]
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def redirect_note(code: int, location: str | None) -> str:
    """Describe a refused redirect: the status and the target host only, never its path, query or userinfo."""
    try:
        host = urlsplit(location or "").hostname
    except ValueError:
        host = None
    return f"HTTP {code} redirect to {host or 'an unknown host'} refused"


__all__ = ["OPENER", "REDIRECT_CODES", "HTTPException", "NoRedirect", "redirect_note"]
