"""The Power BI REST implementation of :class:`SemanticModelRefresh`.

The service principal's secret is read through ``secret`` (a callable, so it comes from an environment variable or a
secret scope only when needed) and appears only in the token request body: no payload, error or log carries it. The
HTTP call is injectable (``http``) so tests run over fakes; the default uses :mod:`urllib` with a timeout.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any

from bricksmith._http import OPENER, REDIRECT_CODES, redirect_note
from bricksmith.portal.bi.semantic import AlreadyRunning, Model, Refresh, SemanticError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

type Http = Callable[[str, str, Mapping[str, str], bytes | None], tuple[int, Any]]

API = "https://api.powerbi.com/v1.0/myorg"
LOGIN = "https://login.microsoftonline.com"
SCOPE = "https://analysis.windows.net/powerbi/api/.default"
TIMEOUT_SECONDS = 30
_SCHEME = "https://"
_CONFLICT = 409
_ERROR = 400
_EXPIRY_MARGIN = 60


def urllib_http(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> tuple[int, Any]:
    """Send one request and return ``(status, parsed JSON or None)``; a transport failure is a SemanticError."""
    if not url.startswith(_SCHEME):
        msg = "the semantic model provider only talks https"
        raise SemanticError(msg)
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)  # noqa: S310 - https only
    try:
        with OPENER.open(request, timeout=TIMEOUT_SECONDS) as reply:
            status, raw = reply.status, reply.read()
    except urllib.error.HTTPError as error:
        if error.code in REDIRECT_CODES:
            raise SemanticError(redirect_note(error.code, error.headers.get("Location"))) from None
        status, raw = error.code, error.read()
    except (urllib.error.URLError, TimeoutError) as error:
        msg = f"the Power BI request failed: {type(error).__name__}"
        raise SemanticError(msg) from None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class PowerBI:
    """Refresh history and refresh trigger of the declared datasets of one Power BI workspace."""

    name = "powerbi"

    def __init__(  # noqa: PLR0913 - the declaration's own fields
        self,
        *,
        workspace_id: str,
        model_ids: list[str],
        tenant_id: str,
        client_id: str,
        secret: Callable[[], str],
        http: Http = urllib_http,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the declaration; nothing is requested until a method is called."""
        self.workspace_id, self.model_ids, self.tenant_id, self.client_id = (
            workspace_id,
            model_ids,
            tenant_id,
            client_id,
        )
        self._secret, self._http, self._clock = secret, http, clock
        self._token: tuple[str, float] | None = None

    def _bearer(self) -> str:
        if self._token and self._clock() < self._token[1]:
            return self._token[0]
        form = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self._secret(),
            "scope": SCOPE,
        }).encode()  # fmt: skip
        url = f"{LOGIN}/{urllib.parse.quote(self.tenant_id, safe='')}/oauth2/v2.0/token"
        status, data = self._http("POST", url, {"Content-Type": "application/x-www-form-urlencoded"}, form)
        if status >= _ERROR or not isinstance(data, dict) or "access_token" not in data:
            code = data.get("error") if isinstance(data, dict) else None
            msg = f"the Power BI token request failed ({status}{f', {code}' if code else ''})"
            raise SemanticError(msg)
        lifetime = float(data.get("expires_in", 0)) - _EXPIRY_MARGIN
        self._token = (str(data["access_token"]), self._clock() + max(lifetime, 0.0))
        return self._token[0]

    def _call(self, method: str, path: str, body: bytes | None = None) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self._bearer()}", "Content-Type": "application/json"}
        return self._http(method, f"{API}/groups/{urllib.parse.quote(self.workspace_id, safe='')}{path}", headers, body)

    def _dataset(self, model: str) -> str:
        if model not in self.model_ids:
            msg = f"{model} is not a declared semantic model"
            raise SemanticError(msg)
        return f"/datasets/{urllib.parse.quote(model, safe='')}"

    def models(self) -> list[Model]:
        """Return the declared datasets with their names (the id when a name cannot be read)."""
        found: list[Model] = []
        for model_id in self.model_ids:
            status, data = self._call("GET", self._dataset(model_id))
            name = data.get("name") if status < _ERROR and isinstance(data, dict) else None
            found.append(Model(model_id, str(name or model_id)))
        return found

    def history(self, model: str, top: int = 10) -> list[Refresh]:
        """Return the newest ``top`` refreshes, newest first."""
        status, data = self._call("GET", f"{self._dataset(model)}/refreshes?$top={int(top)}")
        if status >= _ERROR or not isinstance(data, dict):
            msg = f"the refresh history of {model} could not be read ({status})"
            raise SemanticError(msg)
        return [_refresh(item) for item in data.get("value", []) if isinstance(item, dict)]

    def trigger(self, model: str) -> None:
        """Ask for a refresh; ``409`` is :class:`AlreadyRunning`, any other error status a :class:`SemanticError`."""
        body = json.dumps({"notifyOption": "NoNotification"}).encode()
        status, _ = self._call("POST", f"{self._dataset(model)}/refreshes", body)
        if status == _CONFLICT:
            raise AlreadyRunning(model)
        if status >= _ERROR:
            msg = f"the refresh of {model} was refused ({status})"
            raise SemanticError(msg)


def _refresh(item: dict[str, Any]) -> Refresh:
    ended = str(item.get("endTime") or "")
    status = str(item.get("status") or "")
    word = "running" if status == "Unknown" and not ended else status.lower() or "unknown"
    error = item.get("serviceExceptionJson") or ""
    return Refresh(word, str(item.get("startTime") or ""), ended, str(item.get("refreshType") or ""), str(error))


__all__ = ["API", "LOGIN", "SCOPE", "Http", "PowerBI", "urllib_http"]
