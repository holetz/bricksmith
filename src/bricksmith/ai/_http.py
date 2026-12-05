"""The one HTTP opener every module under ``bricksmith.ai`` sends through: it never follows a redirect.

urllib's default opener re-issues a 3xx request to the ``Location`` target and copies every
non-content header, ``Authorization`` included, so a redirect would hand the credential to any host.
With this opener a 3xx surfaces as ``urllib.error.HTTPError`` and nothing is re-sent.
"""

from __future__ import annotations

import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: re-issuing the request would carry the credential to the target."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:  # type: ignore[override]
        return None


OPENER = urllib.request.build_opener(NoRedirect)

__all__ = ["OPENER", "NoRedirect"]
