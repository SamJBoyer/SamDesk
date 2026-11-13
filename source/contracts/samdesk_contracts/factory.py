"""The normalized shape of a place that runs an agent for you.

A Factory turns an order into a working agent. CursorCloudFactory asks Cursor for a
VM, then answers the same three questions — start this, where has it got to,
stop it — so a graph can hand work over without knowing the infrastructure.
It produces a pull-request URL as ``RunStatus.result``.

Three verbs and two shapes:

* ``launch`` returns a :class:`RunHandle` or raises. The raise is load-bearing:
  ``AgentStartupError`` means nothing started and a retry is safe, any other
  ``AgentError`` means something may have started and a retry could duplicate it.
* ``poll`` returns a :class:`RunStatus` whose ``status`` is one of
  ``samdesk_contracts.wire.factory.RUN_STATUSES``.
* ``cancel`` stops a run by the same key ``launch`` handed back.

An order is a mapping rather than a fixed dataclass. Every order shares
``instructions`` and ``model``; a cloud order also needs ``repo_url`` /
``auto_pr`` / ``ref``, projected from a WORK hash by
``wire.work.cloud_order_from_work`` before it reaches the runtime.

Writing the node against this surface is also what makes it testable without a
paid Cursor VM; see ``samdesk_contracts.testing.fakes``.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, runtime_checkable


@dataclass
class RunHandle:
    """What a factory hands back once an agent exists somewhere.

    ``run_key`` is the id the factory's own registry is keyed by — Cursor's
    ``bc-`` agent id for CursorCloudFactory — and it is the only handle ``poll`` and
    ``cancel`` accept. ``run_id`` is the provider's separate id for the run
    itself, when there is one worth keeping for support.
    """

    run_key: str
    run_id: str = ""


@dataclass
class RunStatus:
    """Where a launched run has got to, and what it produced.

    ``result`` is the run's addressable output: a pull-request URL. That is
    "go here to see what happened", which is as much as a graph needs to
    route the next step.

    ``provider_finished`` is the provider's own finished/completed/success,
    before a runtime rewrites that word. CursorCloudFactory's poll still reports
    ``running`` or ``error`` so a pull-request URL is not published as
    SamDesk finished. A fix on a branch that already has a pull request
    reads the flag: that URL was already there.
    """

    status: str
    result: str = ""
    detail: str = ""
    provider_finished: bool = False


@runtime_checkable
class AgentFactory(Protocol):
    """What a Factory node needs from whoever actually runs the agent."""

    def launch(self, order: Mapping[str, Any]) -> RunHandle: ...

    def poll(self, run_key: str) -> RunStatus: ...

    def cancel(self, run_key: str) -> None: ...


def prompt_payload(text: str, pictures: Sequence[Any] = ()) -> Any:
    """What ``agent.send`` receives: a string, or text plus images.

    A bare string stays the payload when the order has no pictures, so
    existing callers and test fakes keep working. Each picture is a URL
    string or an object with ``url`` / ``data`` / ``mime_type`` (see
    ``IssuePicture``). Bytes are sent inline; Cursor fetches URL images
    itself, which 404s for private GitHub attachments.
    """
    specs = [spec for spec in (_picture_view(item) for item in pictures) if spec]
    if not specs:
        return text
    try:
        from cursor_sdk import SDKImage, UserMessage
    except ImportError:
        return _payload_dict(text, specs)
    if any(data for _url, data, _mime in specs) and not callable(
        getattr(SDKImage, "from_data", None)
    ):
        return _payload_dict(text, specs)
    builder = getattr(SDKImage, "url_image", None)
    images: list[Any] = []
    for url, data, mime in specs:
        if data:
            images.append(
                SDKImage.from_data(data, mime or "application/octet-stream")
            )
        elif callable(builder):
            images.append(builder(url))
        else:
            images.append({"url": url})
    return UserMessage(text=text, images=images)


def _picture_view(item: Any) -> tuple[str, bytes, str] | None:
    if isinstance(item, str):
        url = item.strip()
        return (url, b"", "") if url else None
    url = str(getattr(item, "url", "") or "").strip()
    data = getattr(item, "data", b"") or b""
    mime = str(getattr(item, "mime_type", "") or "").strip()
    if isinstance(data, str) or not isinstance(data, (bytes, bytearray)):
        data = b""
    if not url and not data:
        return None
    return url, bytes(data), mime


def _payload_dict(text: str, specs: Sequence[tuple[str, bytes, str]]) -> dict[str, Any]:
    images: list[dict[str, str]] = []
    for url, data, mime in specs:
        if data:
            images.append(
                {
                    "data": base64.b64encode(data).decode("ascii"),
                    "mime_type": mime or "application/octet-stream",
                }
            )
        else:
            images.append({"url": url})
    return {"text": text, "images": images}
