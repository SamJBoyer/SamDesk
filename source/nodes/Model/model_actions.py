"""Model: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Chooses the coding model and broadcasts it to the Task Stage cabled to it."

PINS: tuple[PinSpec, ...] = (
    PinSpec("model", "model", "out", required=False, description="The model string. Cursor: bare id plus parameters such as effort=xhigh. Anthropic: anthropic:<id>."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_MODELS",
        fn="model_app.list_models",
        summary="The catalog of the chosen provider: Cursor SDK models (one per parameter variant) or anthropic:<id> strings.",
        returns="[str]; empty when the SDK cannot be asked.",
        read_only=True,
    ),
    NodeAction(
        name="SHORT_LIST",
        fn="model_app.short_list",
        summary="Models on the depth queue, oldest first.",
        returns="[str]",
        read_only=True,
    ),
    NodeAction(
        name="SELECT_MODEL",
        fn="model_app.select_model",
        summary="Add a model to the depth queue. Past the depth cap the oldest entry leaves.",
        params=(
            ActionParam("model", "str", "A string from LIST_MODELS."),
        ),
        returns="bool: false when model is blank.",
    ),
    NodeAction(
        name="USE_MODEL",
        fn="model_app.use_model",
        summary="Broadcast a queued model on the MODEL pin, as clicking its row does.",
        params=(
            ActionParam("model", "str", "A string from SHORT_LIST."),
        ),
        returns="bool: false when it is not on the queue.",
    ),
)
