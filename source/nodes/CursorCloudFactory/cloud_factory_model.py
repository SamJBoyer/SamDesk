"""CursorCloudFactory model: the board half, with no Dear PyGui.

The back-end (``CloudFactoryManager``) does the work: it listens on
``WORK:<member_id>``, launches each Cursor cloud agent, follows it to a pull
request, links the pull to its issue and records the outcome. This model reads
what the back-end records (``CLOUDRUN``, ``CLOUDSETTLED``, ``CLOUDFINISHED``,
the ``WORK`` hashes) into the queued, running and completed lists and serves
the public actions. ``samdesk_contracts.runner.factory.FactoryModel`` is the
shared logic; ``source/contracts/redis/runner.md`` ("Factories") the contract.

It declares the back-end, so a graph runner ``ensure``s it for the member
(``MEMBER_ID`` added; no other launch parameter, as the canvas's
``LAUNCHREQUEST`` sends none). It is not an ``address_sink``: the back-end owns
``WORK:<member_id>``.
"""

from __future__ import annotations

from samdesk_contracts import load_parameter_names
from samdesk_contracts.runner.board import depth_input
from samdesk_contracts.runner.factory import (  # noqa: F401 - names the view and tests import
    POLL_INTERVAL_SEC,
    FactoryModel,
    LiveRow,
    OrderRow,
    lamp_tip,
)
from samdesk_contracts.wire import cloud as cloud_wire

from cloud_factory_actions import ACTIONS, PINS

NODE_NAME = "CursorCloudFactory"


class CursorCloudFactoryModel(FactoryModel):
    node_name = NODE_NAME
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    backends = (NODE_NAME,)
    backend_parameter_names = ()
    actions = ACTIONS
    inputs = (depth_input("cloud_factory_frontend.app"),)
    wire = cloud_wire
