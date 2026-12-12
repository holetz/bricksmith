"""Bookmark encoding for tokens, ledgers and stores.

``int``, ``str`` and other JSON-native bookmarks serialize exactly as plain JSON. ``datetime``,
``date`` and ``Decimal`` use a tagged single-key object that round-trips to the same value;
any other type raises a ``ValidationError`` naming it.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

from bricksmith.errors import ValidationError

_TAGS = ("$datetime", "$date", "$decimal")


def _default(value: object) -> object:
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, Decimal):
        return {"$decimal": str(value)}
    msg = f"a bookmark of type {type(value).__name__} cannot be stored; use int, str, datetime, date or Decimal"
    raise ValidationError(msg)


def _hook(obj: dict[str, object]) -> object:
    if len(obj) == 1:
        ((tag, text),) = obj.items()
        if tag in _TAGS and isinstance(text, str):
            if tag == "$datetime":
                return datetime.fromisoformat(text)
            if tag == "$date":
                return date.fromisoformat(text)
            return Decimal(text)
    return obj


def encode_bookmark(value: object, *, sort_keys: bool = False) -> str:
    """Return the JSON text of ``value``, tagging datetime, date and Decimal."""
    return json.dumps(value, default=_default, sort_keys=sort_keys)


def decode_bookmark(text: str) -> object:
    """Rebuild the value :func:`encode_bookmark` wrote."""
    return json.loads(text, object_hook=_hook)
