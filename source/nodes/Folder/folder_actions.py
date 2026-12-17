"""Folder: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Broadcasts the name of a folder grant on this computer to the nodes cabled to it."

PINS: tuple[PinSpec, ...] = (
    PinSpec("folder", "folder", "out", required=False, description="The grant name, never a path."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_FOLDERS",
        fn="folder_app.list_folders",
        summary="The folder grants on this computer: each name and whether it is writable. Never a path.",
        returns="[{name, writable}]",
        read_only=True,
    ),
    NodeAction(
        name="SET_FOLDER",
        fn="folder_app.set_folder",
        summary="Pick a grant by name and broadcast it. An empty name clears it.",
        params=(
            ActionParam("name", "str", "A name from LIST_FOLDERS, or '' to clear."),
        ),
        returns="nothing",
    ),
)
