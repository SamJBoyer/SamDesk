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

    @property
    def keep(self) -> int:
        """How many trailing bytes of a stream to hold back so no secret is cut un-redacted.

        At least the longest secret encoding, doubled, and never under 600 (a
        credential-shaped token has no fixed length).
        """
        longest = len(self._needles[0]) if self._needles else 0
        return max(600, longest * 2)

    def _spans(self, data: bytes) -> list:
        spans = [m.span() for m in SHAPES.finditer(data)]
        for needle in self._needles:
            start = data.find(needle)
            while start != -1:
                spans.append((start, start + len(needle)))
                start = data.find(needle, start + 1)
        return spans

    def cut_point(self, data: bytes) -> int:
        """Where ``data`` may be split: ``data[:cut]`` is redacted and written, the rest is carried.

        The cut leaves ``keep`` bytes in the carry (a secret that starts in the last
        ``keep`` bytes may continue in the next read) and is moved left of any
        secret it would split, so redaction always sees a secret whole.
        """
        cut = max(0, len(data) - self.keep)
        spans = self._spans(data)
        moved = True
        while moved:
            moved = False
            for start, end in spans:
                if start < cut < end:
                    cut = start
                    moved = True
        return cut

    def value(self, item):
        """``item`` (decoded JSON) with every string, and every key, redacted, recursively."""
        if isinstance(item, str):
            return self.text(item)
        if isinstance(item, dict):
            return {self.value(key): self.value(inner) for key, inner in item.items()}
        if isinstance(item, list):
            return [self.value(inner) for inner in item]
        return item

    def text(self, text: str) -> str:
        return self.bytes(str(text).encode("utf-8", errors="replace")).decode("utf-8", errors="replace")
