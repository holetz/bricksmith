"""The Power BI REST implementation of :class:`SemanticModelRefresh`.

The service principal's secret is read through ``secret`` (a callable, so it comes from an environment variable or a
secret scope only when needed) and appears only in the token request body: no payload, error or log carries it. The
HTTP call is injectable (``http``) so tests run over fakes; the default uses :mod:`urllib` with a timeout.
"""

from __future__ import annotations

import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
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
#: How an upload treats a report of the same name: replace it or create it, replace only an existing one, or refuse.
CONFLICT_MODES = ("CreateOrOverwrite", "Overwrite", "Abort")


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
    """Refresh history and trigger of the declared datasets of one Power BI workspace, and report file uploads."""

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
            code = _word(data.get("error")) if isinstance(data, dict) else ""
            msg = f"the Power BI token request failed ({status}{f', {code}' if code else ''})"
            raise SemanticError(msg)
        lifetime = float(data.get("expires_in", 0)) - _EXPIRY_MARGIN
        self._token = (str(data["access_token"]), self._clock() + max(lifetime, 0.0))
        return self._token[0]

    def _call(
        self, method: str, path: str, body: bytes | None = None, content_type: str = "application/json"
    ) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self._bearer()}", "Content-Type": content_type}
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

    def upload(self, name: str, data: bytes, filename: str, conflict: str = "CreateOrOverwrite") -> str:
        """Upload a report file to the workspace as ``name`` and return the import id the service assigned."""
        if conflict not in CONFLICT_MODES:
            msg = f"conflict must be one of {', '.join(CONFLICT_MODES)}, got {conflict!r}"
            raise SemanticError(msg)
        boundary = f"bricksmith-{secrets.token_hex(16)}"
        safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
        body = b"".join((
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'.encode(),
            b"Content-Type: application/octet-stream\r\n\r\n",
            data,
            f"\r\n--{boundary}--\r\n".encode(),
        ))  # fmt: skip
        query = urllib.parse.urlencode({"datasetDisplayName": name, "nameConflict": conflict})
        status, reply = self._call("POST", f"/imports?{query}", body, f"multipart/form-data; boundary={boundary}")
        if status >= _ERROR or not isinstance(reply, dict) or not reply.get("id"):
            msg = f"the upload of {name} was refused ({status}{_error_code(reply)})"
            raise SemanticError(msg)
        return str(reply["id"])

    def import_state(self, import_id: str) -> ImportState:
        """Return the state of one import: ``Publishing``, ``Succeeded`` or ``Failed`` with what it created."""
        status, reply = self._call("GET", f"/imports/{urllib.parse.quote(import_id, safe='')}")
        if status >= _ERROR or not isinstance(reply, dict):
            msg = f"the import {import_id} could not be read ({status}{_error_code(reply)})"
            raise SemanticError(msg)
        error = reply.get("error")
        return ImportState(
            import_id,
            str(reply.get("importState") or "Unknown"),
            tuple(str(item.get("id")) for item in reply.get("reports") or [] if isinstance(item, dict)),
            tuple(str(item.get("id")) for item in reply.get("datasets") or [] if isinstance(item, dict)),
            _word(error.get("code")) if isinstance(error, dict) else "",
        )


@dataclass(frozen=True)
class ImportState:
    """One import of a report file; ``state`` is the service's word (``Publishing``, ``Succeeded``, ``Failed``)."""

    id: str
    state: str
    reports: tuple[str, ...] = ()
    datasets: tuple[str, ...] = ()
    error: str = ""


def _word(code: object) -> str:
    """Return an error code of the service, or ``""`` for a text that is not one: it could quote anything."""
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z_]{1,80}", code) else ""


def _exception_code(text: object) -> str:
    """Return the ``errorCode`` of a refresh's ``serviceExceptionJson``, or fixed words when it names none."""
    if not text:
        return ""
    try:
        found = json.loads(str(text))
    except ValueError:
        found = None
    code = _word(found.get("errorCode")) if isinstance(found, dict) else ""
    return code or "the refresh failed and the service gave no error code"


def _error_code(reply: object) -> str:
    error = reply.get("error") if isinstance(reply, dict) else None
    code = _word(error.get("code")) if isinstance(error, dict) else ""
    return f", {code}" if code else ""


def _refresh(item: dict[str, Any]) -> Refresh:
    ended = str(item.get("endTime") or "")
    status = str(item.get("status") or "")
    word = "running" if status == "Unknown" and not ended else status.lower() or "unknown"
    error = _exception_code(item.get("serviceExceptionJson"))
    return Refresh(word, str(item.get("startTime") or ""), ended, str(item.get("refreshType") or ""), error)


__all__ = ["API", "CONFLICT_MODES", "LOGIN", "SCOPE", "Http", "ImportState", "PowerBI", "urllib_http"]
