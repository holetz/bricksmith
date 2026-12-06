"""A credential chain: ordered sources asked for a secret reference, the first one with a value answers.

Three sources ship: Databricks workspace secrets, the local OS keyring (optional ``keyring`` extra, imported on first
use) and environment variables. Every value the chain returns is registered in a :class:`Redactor` first, and no
error, report or ``repr`` carries a value.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from bricksmith.errors import MissingExtraError
from bricksmith.io.errors import SecretError
from bricksmith.io.secrets import PREFIX, Redactor, SecretRef

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.clients import Client

DEFAULT_SERVICE = "bricksmith"
DEFAULT_ENV_PREFIX = "BRICKSMITH_SECRET_"
_NOT_FOUND = re.compile(r"NotFound|DoesNotExist|NoSuch", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


def as_ref(ref: SecretRef | str) -> SecretRef:
    """Accept a :class:`SecretRef`, ``secret:<scope>/<key>`` or ``<scope>/<key>``."""
    if isinstance(ref, SecretRef):
        return ref
    text = ref if ref.startswith(PREFIX) else PREFIX + ref
    return SecretRef.parse(text)


@runtime_checkable
class CredentialSource(Protocol):
    """One place a credential may live; ``lookup`` returns ``None`` when it is not there."""

    name: str

    def lookup(self, ref: SecretRef) -> str | None:
        """Return the value of ``ref`` or ``None`` when this source has none; raise ``SecretError`` on failure."""
        ...


class WorkspaceSource:
    """Databricks workspace secrets through a secrets client (``Clients.secrets()``)."""

    name = "workspace"

    def __init__(self, secrets_client: Client) -> None:
        """Keep the client; nothing is read until a lookup."""
        self._client = secrets_client

    def __repr__(self) -> str:
        """Name the source only."""
        return "WorkspaceSource()"

    def lookup(self, ref: SecretRef) -> str | None:
        """Read and decode the secret; a not-found error is a miss, any other failure names only its class."""
        try:
            response = self._client.get_secret(scope=ref.scope, key=ref.key)
        except Exception as error:  # noqa: BLE001 - never echo what the client reports
            if _NOT_FOUND.search(type(error).__name__):
                return None
            msg = f"workspace lookup failed ({type(error).__name__})"
            raise SecretError(msg) from None
        try:
            value = base64.b64decode(response.value).decode()
        except (binascii.Error, UnicodeDecodeError, AttributeError, TypeError):
            msg = "workspace value is unreadable"
            raise SecretError(msg) from None
        return value or None


class KeyringSource:
    """The local OS keyring; the ``keyring`` package (extra ``keyring``) is imported on first use."""

    name = "keyring"

    def __init__(self, service: str = DEFAULT_SERVICE, backend: Any = None) -> None:  # noqa: ANN401 - duck-typed backend
        """Keep the service name; ``backend`` (anything with the keyring functions) defaults to the package."""
        self.service = service
        self._backend = backend

    def __repr__(self) -> str:
        """Name the source and its service only."""
        return f"KeyringSource(service={self.service!r})"

    @staticmethod
    def username(ref: SecretRef) -> str:
        """Return the keyring user name of ``ref``: ``<scope>/<key>``."""
        return f"{ref.scope}/{ref.key}"

    def _keyring(self) -> Any:  # noqa: ANN401 - duck-typed backend
        if self._backend is None:
            from bricksmith.clients import import_extra  # noqa: PLC0415 - keeps this module free of clients

            self._backend = import_extra("keyring", "keyring")
        return self._backend

    def _call(self, action: str, *args: str) -> Any:  # noqa: ANN401 - backend return values
        backend = self._keyring()
        try:
            return getattr(backend, action)(self.service, *args)
        except Exception as error:  # noqa: BLE001 - backend messages may echo values
            msg = f"keyring {action} failed ({type(error).__name__})"
            raise SecretError(msg) from None

    def lookup(self, ref: SecretRef) -> str | None:
        """Return the stored value or ``None``."""
        value = self._call("get_password", self.username(ref))
        return str(value) if value else None

    def store(self, ref: SecretRef, value: str) -> None:
        """Store ``value`` for ``ref``; an empty value is refused."""
        if not value:
            msg = f"refusing to store an empty value for {ref}"
            raise SecretError(msg)
        self._call("set_password", self.username(ref), value)

    def delete(self, ref: SecretRef) -> bool:
        """Delete the value of ``ref``; return whether one was stored."""
        if self.lookup(ref) is None:
            return False
        self._call("delete_password", self.username(ref))
        return True


class EnvSource:
    """Environment variables named ``<prefix><SCOPE>__<KEY>`` (upper case, non-alphanumerics as ``_``)."""

    name = "env"

    def __init__(self, environ: Mapping[str, str] | None = None, prefix: str = DEFAULT_ENV_PREFIX) -> None:
        """Read ``environ`` when given, else the process environment at lookup time."""
        self._environ = environ
        self.prefix = prefix

    def __repr__(self) -> str:
        """Name the source and its prefix only."""
        return f"EnvSource(prefix={self.prefix!r})"

    def variable(self, ref: SecretRef) -> str:
        """Return the variable name read for ``ref``."""
        return f"{self.prefix}{_NON_ALNUM.sub('_', ref.scope).upper()}__{_NON_ALNUM.sub('_', ref.key).upper()}"

    def lookup(self, ref: SecretRef) -> str | None:
        """Return the variable's value, or ``None`` when it is unset or empty."""
        environ = os.environ if self._environ is None else self._environ
        return environ.get(self.variable(ref)) or None


class CredentialChain:
    """Ask each source in order; the first value wins and goes to the redactor before it is returned."""

    def __init__(self, sources: Iterable[CredentialSource], redactor: Redactor | None = None) -> None:
        """Keep the ordered sources and the redactor that collects every value returned."""
        self.sources = tuple(sources)
        if not self.sources:
            msg = "a credential chain needs at least one source"
            raise SecretError(msg)
        self.redactor = Redactor() if redactor is None else redactor

    def __repr__(self) -> str:
        """Name the sources in order; never a value."""
        return f"CredentialChain({', '.join(source.name for source in self.sources)})"

    def _first(self, ref: SecretRef) -> tuple[str, str]:
        reasons: list[str] = []
        for source in self.sources:
            try:
                value = source.lookup(ref)
            except (SecretError, MissingExtraError) as error:
                reasons.append(f"{source.name}: {self.redactor.scrub(error.message)}")
                continue
            if value:
                self.redactor.add(value)
                return source.name, value
            reasons.append(f"{source.name}: missing")
        msg = f"secret {ref} not found; " + ", ".join(reasons)
        raise SecretError(msg)

    def resolve(self, ref: SecretRef | str) -> str:
        """Return the first available value of ``ref``; raise ``SecretError`` naming each source's reason."""
        return self._first(as_ref(ref))[1]

    def __call__(self, ref: SecretRef) -> str:
        """Act as a ``SecretResolver``."""
        return self.resolve(ref)

    def which(self, ref: SecretRef | str) -> str:
        """Return the name of the source that answers ``ref``; the value is redacted and discarded."""
        return self._first(as_ref(ref))[0]


def chain_resolver(*sources: CredentialSource, redactor: Redactor | None = None) -> CredentialChain:
    """Build a :class:`CredentialChain` over ``sources`` in the given order (for example workspace, keyring, env)."""
    return CredentialChain(sources, redactor)
