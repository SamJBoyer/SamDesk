"""DATA cable values: one flat object of strings.

WHEN is not a value. ``check`` refuses anything that is not a JSON object of
strings, so a cable can ride through ``json.dumps`` and a Redis hash without
changing keys or values.
"""

from __future__ import annotations

import json
from collections.abc import Mapping


class CableCollision(ValueError):
    """Two DATA values supplied the same key. ``key`` is that name."""

    def __init__(self, key: str) -> None:
        self.key = str(key)
        super().__init__(self.key)


def check(value: object) -> dict[str, str]:
    """Copy ``value`` when it is a flat ``dict[str, str]``.

    Raises ``TypeError`` when ``value`` is not an object, when a key or a
    value is not a string, or when a value is nested.
    """
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Mapping):
        raise TypeError("a cable value is a flat object of strings")
    out: dict[str, str] = {}
    for key, item in value.items():
        if isinstance(key, bytes) or not isinstance(key, str):
            raise TypeError("a cable key is a string")
        if not isinstance(item, str):
            raise TypeError(f"cable field {key!r} is a string")
        out[key] = item
    return out


def encode(value: Mapping[str, str]) -> str:
    """JSON text for ``value``. Key order is not part of the value."""
    return json.dumps(
        check(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def decode(text: str) -> dict[str, str]:
    """The object ``encode`` wrote. Raises when the text is not that object."""
    loaded = json.loads(text)
    return check(loaded)


def merge(*values: Mapping[str, str]) -> dict[str, str]:
    """One object from ``values``. A repeated key raises ``CableCollision``."""
    out: dict[str, str] = {}
    for value in values:
        for key, item in check(value).items():
            if key in out:
                raise CableCollision(key)
            out[key] = item
    return out
