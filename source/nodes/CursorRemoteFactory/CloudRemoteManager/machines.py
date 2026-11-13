"""Personal Cursor machines the CursorRemoteFactory dropdown can target.

``GET /v0/private-workers?scope=personal`` is the account's My Machines
list. The dropdown shows ``name`` (the worker's ``--name``, or the
hostname when that flag was omitted). Worker ids are UUIDs and never
appear on the node.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping, Optional

from samdesk_contracts.secrets import get_secret

WORKERS_URL = "https://api.cursor.com/v0/private-workers"
_PAGE_LIMIT = 100
_MAX_PAGES = 5
_TIMEOUT_SEC = 8.0
_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def display_name(value: Any) -> str:
    """A machine label safe to put in the combo. Blank and UUIDs are dropped."""
    text = str(value or "").strip()
    if not text or _UUID.match(text):
        return ""
    return text


def names_from_workers(payload: Any) -> list[str]:
    """Display names from one list-workers page, in response order."""
    if not isinstance(payload, Mapping):
        return []
    rows = payload.get("workers")
    if not isinstance(rows, list):
        return []
    names: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        name = display_name(row.get("name"))
        if name and name not in names:
            names.append(name)
    return names


def list_personal_machines(
    *,
    api_key: Optional[str] = None,
    fetch: Any = None,
) -> list[str]:
    """Connected personal machines. Empty when there is no API key.

    ``fetch(url, query, api_key) -> payload`` replaces HTTP in tests.
    """
    key = api_key if api_key is not None else get_secret("CURSOR_API_KEY")
    key = str(key or "").strip()
    if not key:
        return []
    getter = fetch or _http_get_json
    names: list[str] = []
    token = ""
    for _page in range(_MAX_PAGES):
        query = {"scope": "personal", "status": "all", "limit": str(_PAGE_LIMIT)}
        if token:
            query["pageToken"] = token
        payload = getter(WORKERS_URL, query, key)
        for name in names_from_workers(payload):
            if name not in names:
                names.append(name)
        token = ""
        if isinstance(payload, Mapping):
            token = str(payload.get("nextPageToken") or "").strip()
        if not token:
            break
    return names


def _http_get_json(url: str, query: Mapping[str, str], api_key: str) -> Any:
    target = url
    if query:
        target = f"{url}?{urllib.parse.urlencode(query)}"
    token = base64.b64encode(f"{api_key}:".encode()).decode("ascii")
    request = urllib.request.Request(
        target,
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SEC) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Cursor workers {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cursor workers unreachable: {exc.reason}") from exc
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError as exc:
        raise RuntimeError("Cursor workers returned non-JSON") from exc
