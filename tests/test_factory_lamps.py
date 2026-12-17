"""Ticket lamps on the factory running column.

No Redis and no Dear PyGui context: the color is decided before anything is drawn.
"""

from __future__ import annotations

import pytest
from samdesk_contracts.chrome import STATUS_FAIL, STATUS_OFF, STATUS_OK, STATUS_PENDING
from samdesk_contracts.wire.factory import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STARTUP_ERROR,
)

# Every word a run can carry, plus the empty word and a provider word that
# normalize_status would call running. The column must not care which one it is.
_LIVE_STATUSES = (
    "",
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_FINISHED,
    STATUS_ERROR,
    STATUS_CANCELLED,
    STATUS_STARTUP_ERROR,
    "creating",
)


def _boards():
    from cloud_factory_frontend.app import CursorCloudFactoryFE
    from cloud_remote_frontend.app import CursorRemoteFactoryFE

    return (CursorCloudFactoryFE(), CursorRemoteFactoryFE())


def test_a_running_column_ticket_stays_green(monkeypatch: pytest.MonkeyPatch) -> None:
    boards = _boards()
    for frozen in (0.0, 0.2, 0.5, 0.55, 1.1, 3.3):
        monkeypatch.setattr(
            "cloud_factory_frontend.app.time.monotonic",
            lambda frozen=frozen: frozen,
        )
        for board in boards:
            for status in _LIVE_STATUSES:
                assert board._ticket_lamp_color(status, live=True) == STATUS_OK


def test_the_queued_and_complete_columns_keep_their_colors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cloud_factory_frontend.app import CursorCloudFactoryFE

    board = CursorCloudFactoryFE()
    monkeypatch.setattr("cloud_factory_frontend.app.time.monotonic", lambda: 0.0)
    assert board._ticket_lamp_color("", live=False) == STATUS_PENDING
    assert board._ticket_lamp_color(STATUS_ERROR, live=False) == STATUS_FAIL
    assert board._ticket_lamp_color(STATUS_STARTUP_ERROR, live=False) == STATUS_FAIL
    assert board._ticket_lamp_color(STATUS_CANCELLED, live=False) == STATUS_FAIL
    assert board._ticket_lamp_color(STATUS_FINISHED, live=False) == STATUS_OK
    assert board._ticket_lamp_color(STATUS_RUNNING, live=False) == STATUS_OK

    monkeypatch.setattr("cloud_factory_frontend.app.time.monotonic", lambda: 0.5)
    assert board._ticket_lamp_color("", live=False) == STATUS_OFF
