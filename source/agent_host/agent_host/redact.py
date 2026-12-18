"""Remove the runner's secrets from everything an agent's output can reach the canvas through.

The agent shares a uid with ``claude`` and holds both tokens in its environment:
``env``, ``gh auth status -t`` or a ``cat /proc/self/environ`` puts them into the
CLI's stdout, which the runner copies into ``events.jsonl`` and the canvas then
copies into traces. So the runner redacts the exact values, their base64 and URL
encodings, and anything shaped like a GitHub or Anthropic credential, before a
byte is written.
"""

from __future__ import annotations

import base64
import re
import urllib.parse
from typing import Iterable

MIN_SECRET_LEN = 8
MARK = b"[redacted]"

# Credentials by shape, so a token that is not one of ours (the agent found one
# in the repository) is not copied into a trace either.
SHAPES = re.compile(
    rb"gh[pousr]_[A-Za-z0-9]{20,}"
    rb"|github_pat_[A-Za-z0-9_]{20,}"
    rb"|sk-ant-[A-Za-z0-9_-]{16,}"
    rb"|sk-[A-Za-z0-9_-]{32,}"
)


def _variants(secret: str) -> set[bytes]:
    raw = secret.encode("utf-8")
    out = {raw, urllib.parse.quote(secret, safe="").encode(), urllib.parse.quote_plus(secret).encode()}
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        for pad, lead in ((0, 0), (1, 2), (2, 3)):
            text = encode(b"\0" * pad + raw).decode().rstrip("=")
            # The first characters encode the padding bytes, the last one or two a
            # partial group: what is left is the same wherever the secret sits.
            core = text[lead : len(text) - 2]
            if len(core) >= MIN_SECRET_LEN:
                out.add(core.encode())
    return {item for item in out if len(item) >= MIN_SECRET_LEN}


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        found: set[bytes] = set()
        for secret in secrets:
            if secret and len(secret) >= MIN_SECRET_LEN:
                found |= _variants(secret)
        self._needles = sorted(found, key=len, reverse=True)

    def bytes(self, data: bytes) -> bytes:
        for needle in self._needles:
            if needle in data:
                data = data.replace(needle, MARK)
        return SHAPES.sub(MARK, data)

    def text(self, text: str) -> str:
        return self.bytes(str(text).encode("utf-8", errors="replace")).decode("utf-8", errors="replace")
