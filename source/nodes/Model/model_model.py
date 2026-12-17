"""Model node's model: the catalog, the depth queue, and the MODEL output, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``model_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model") is the contract.

The catalog comes from the Cursor SDK on a worker (``ctx.port.submit``). The
Anthropic catalog is the Models API when ``ANTHROPIC_API_KEY`` is set, else a
static list; it loads on a worker too. ``PROVIDER`` (``cursor`` default, or
``anthropic``) picks which catalog the dropdown shows. A Cursor model is the
bare string saved graphs already hold; an Anthropic model is ``anthropic:<id>``
(``samdesk_contracts.wire.factory``).
``MAX_DEPTH``, ``SHORT_LIST`` and ``CHOSEN`` are graph parameters, kept in
step with the queue so Capture saves what is shown. The search field is
view-local: it only narrows what the dropdown shows (``matching_models``).
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any, Mapping, Sequence

from samdesk_contracts import load_parameter_names, log_fe_error
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.wire.factory import (
    ANTHROPIC_MODELS,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_PROVIDER,
    PROVIDER_ANTHROPIC,
    PROVIDER_CURSOR,
    PROVIDERS,
    format_model,
    format_provider_model,
    provider_of,
)

from model_actions import ACTIONS, PINS

PARAM_MAX_DEPTH = "MAX_DEPTH"
PARAM_SHORT_LIST = "SHORT_LIST"
PARAM_CHOSEN = "CHOSEN"
PARAM_PROVIDER = "PROVIDER"

ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"
ANTHROPIC_VERSION = "2023-06-01"

DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
SPLIT = "|"


def clamp_depth(value: object) -> int:
    try:
        depth = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


def _field(obj: object, name: str, default: object = "") -> object:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def matching_models(catalog: Sequence[str], query: str) -> list[str]:
    """Catalog entries whose text contains ``query``. Blank query keeps all."""
    names = [str(item) for item in catalog if str(item).strip()]
    text = str(query or "").strip().lower()
    if not text:
        return names
    return [item for item in names if text in item.lower()]


def catalog_entries(models: Sequence[object]) -> list[str]:
    """Wire strings for SDK models, one per variant, parameters included."""
    seen: list[str] = []

    def add(text: str) -> None:
        if text and text not in seen:
            seen.append(text)

    for model in models or []:
        model_id = str(_field(model, "id") or "").strip()
        if not model_id:
            continue
        variants = list(_field(model, "variants") or [])  # type: ignore[call-overload]
        if variants:
            for variant in variants:
                params = []
                for param in list(_field(variant, "params") or []):  # type: ignore[call-overload]
                    params.append(
                        (str(_field(param, "id") or ""), str(_field(param, "value") or ""))
                    )
                add(format_model(model_id, params))
            continue
        add(model_id)
        parameters = list(_field(model, "parameters") or [])  # type: ignore[call-overload]
        if len(parameters) != 1:
            continue
        param = parameters[0]
        pid = str(_field(param, "id") or "")
        for value in list(_field(param, "values") or []):  # type: ignore[call-overload]
            raw = str(_field(value, "value") or "").strip()
            if raw:
                add(format_model(model_id, [(pid, raw)]))
    return seen


def list_sdk_models() -> list[object]:
    """Models this account can use. Empty when the SDK cannot be asked. Blocking: call it on a worker."""
    try:
        from samdesk_contracts import get_secret

        key = get_secret("CURSOR_API_KEY")
    except Exception:  # noqa: BLE001
        return []
    if not key:
        return []
    try:
        from cursor_sdk import Client
    except ImportError:
        return []
    client = None
    try:
        client = Client.launch_bridge(timeout=20)
        return list(client.models.list(api_key=key) or [])
    except Exception as exc:  # noqa: BLE001
        log_fe_error("Model", "could not list models", exc)
        return []
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def load_catalog() -> list[str]:
    """The SDK catalog as wire strings (a worker job)."""
    return catalog_entries(list_sdk_models())


def clamp_provider(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if text in PROVIDERS else DEFAULT_PROVIDER


def static_anthropic_catalog() -> list[str]:
    """Wire strings for the built-in Anthropic list, default first."""
    ids = [DEFAULT_ANTHROPIC_MODEL] + [m for m in ANTHROPIC_MODELS if m != DEFAULT_ANTHROPIC_MODEL]
    return [format_provider_model(PROVIDER_ANTHROPIC, item) for item in ids]


def anthropic_catalog_entries(payload: object) -> list[str]:
    """Wire strings from a ``GET /v1/models`` body. Empty when it has no ids."""
    data = payload.get("data") if isinstance(payload, dict) else None
    out: list[str] = []
    for item in data or []:
        model_id = str(_field(item, "id") or "").strip()
        wire = format_provider_model(PROVIDER_ANTHROPIC, model_id)
        if wire and wire not in out:
            out.append(wire)
    return out


def list_anthropic_models() -> list[str]:
    """Anthropic catalog as wire strings. Blocking: call it on a worker.

    Asks the Models API (plain HTTPS, no SDK needed) when ``ANTHROPIC_API_KEY``
    is available. Without a key, or when the call fails, it is the static list.
    The key is never logged or stored.
    """
    try:
        from samdesk_contracts import get_secret

        key = get_secret("ANTHROPIC_API_KEY")
    except Exception:  # noqa: BLE001
        key = ""
    if not key:
        return static_anthropic_catalog()
    request = urllib.request.Request(
        f"{ANTHROPIC_MODELS_URL}?limit=100",
        headers={"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - fixed https URL
            names = anthropic_catalog_entries(json.loads(response.read().decode("utf-8")))
    except Exception as exc:  # noqa: BLE001
        # Only the exception type: a message could echo request details.
        log_fe_error("Model", f"could not list Anthropic models ({type(exc).__name__}); using the built-in list")
        return static_anthropic_catalog()
    return names or static_anthropic_catalog()


def load_catalogs() -> dict[str, list[str]]:
    """Both catalogs, keyed by provider (a worker job)."""
    return {PROVIDER_CURSOR: load_catalog(), PROVIDER_ANTHROPIC: list_anthropic_models()}


def split_saved(value: str) -> list[str]:
    out: list[str] = []
    for part in str(value or "").split(SPLIT):
        text = part.strip()
        if text and text not in out:
            out.append(text)
    return out


INPUTS: tuple[NodeAction, ...] = (
    NodeAction(
        name="set_provider",
        fn="model_model.set_provider",
        summary="Pick the catalog provider: cursor or anthropic.",
        params=(ActionParam("provider", "str", "cursor or anthropic."),),
        returns="bool: false for an unknown provider.",
    ),
    NodeAction(
        name="set_depth",
        fn="model_model.set_depth",
        summary="Set the depth queue length (the incrementor). The oldest models leave past it.",
        params=(ActionParam("depth", "int", "Queue length, clamped to 1..20."),),
        returns="nothing",
    ),
)


class ModelModel(NodeModel):
    """The Model node: a catalog, a depth queue, and the queued model on the MODEL pin."""

    node_name = "Model"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        values = self._parameters
        self._depth = clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._short = self._trim(split_saved(values.get(PARAM_SHORT_LIST, "")))
        chosen = str(values.get(PARAM_CHOSEN, "") or "").strip()
        self._chosen = chosen if chosen in self._short else (self._short[-1] if self._short else "")
        self._provider = clamp_provider(values.get(PARAM_PROVIDER, ""))
        self._catalog: list[str] = []
        self._anthropic_catalog: list[str] = static_anthropic_catalog()
        self._store()

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "depth": self._depth,
            "short_list": list(self._short),
            "chosen": self._chosen,
            "catalog": self._shown_catalog(),
            "provider": self._provider,
            "providers": list(PROVIDERS),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        catalog = state.get("catalog")
        if isinstance(catalog, list):
            names = [str(item) for item in catalog if str(item).strip()]
            if self._provider == PROVIDER_ANTHROPIC:
                self._anthropic_catalog = names or self._anthropic_catalog
            else:
                self._catalog = names

    # --- lifecycle --------------------------------------------------------

    def start(self) -> None:
        self.emit_value("model", self._chosen)
        self.ctx.port.submit(load_catalogs, on_done=self._catalogs_loaded)

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_MAX_DEPTH in changed:
            self._depth = clamp_depth(changed[PARAM_MAX_DEPTH])
        if PARAM_SHORT_LIST in changed:
            self._short = split_saved(changed[PARAM_SHORT_LIST])
        if PARAM_PROVIDER in changed:
            self._provider = clamp_provider(changed[PARAM_PROVIDER])
        if PARAM_CHOSEN in changed:
            self._chosen = str(changed[PARAM_CHOSEN] or "").strip()
        self._short = self._trim(self._short)
        self._sync()

    # --- actions ----------------------------------------------------------

    def list_models(self) -> list[str]:
        """LIST_MODELS. The catalog of the chosen provider."""
        return self._shown_catalog()

    def short_list(self) -> list[str]:
        """SHORT_LIST."""
        return list(self._short)

    def select_model(self, model: str) -> bool:
        """SELECT_MODEL. A repeat moves it to the newest end."""
        text = str(model or "").strip()
        if not text:
            return False
        items = [item for item in self._short if item != text]
        items.append(text)
        self._short = self._trim(items)
        if not self._chosen or self._chosen not in self._short:
            self._chosen = text if text in self._short else (self._short[-1] if self._short else "")
        self._sync()
        return text in self._short

    def use_model(self, model: str) -> bool:
        """USE_MODEL. Broadcast a queued model."""
        text = str(model or "").strip()
        if text not in self._short:
            return False
        self._chosen = text
        self._sync()
        return True

    def set_provider(self, provider: str) -> bool:
        """View input: the provider filter. False for an unknown provider.

        Switching to Anthropic with no Anthropic model on the queue queues the
        default (``claude-sonnet-5-5``) so the pin has a valid value to offer.
        """
        text = str(provider or "").strip().lower()
        if text not in PROVIDERS:
            return False
        self._provider = text
        if text == PROVIDER_ANTHROPIC and not any(
            provider_of(item) == PROVIDER_ANTHROPIC for item in self._short
        ):
            default = format_provider_model(PROVIDER_ANTHROPIC, DEFAULT_ANTHROPIC_MODEL)
            self.select_model(default)
            self.use_model(default)
            return True
        self._sync()
        return True

    def set_depth(self, depth: int) -> None:
        """View input: the depth incrementor."""
        self._depth = clamp_depth(depth)
        self._short = self._trim(self._short)
        self._sync()

    # --- private ----------------------------------------------------------

    def _shown_catalog(self) -> list[str]:
        if self._provider == PROVIDER_ANTHROPIC:
            return list(self._anthropic_catalog)
        return list(self._catalog)

    def _catalogs_loaded(self, catalogs: Mapping[str, Sequence[str]]) -> None:
        """The worker's catalogs. An empty list keeps what is there."""
        anthropic = [str(item) for item in catalogs.get(PROVIDER_ANTHROPIC) or []]
        if anthropic:
            self._anthropic_catalog = anthropic
        self._catalog_loaded(catalogs.get(PROVIDER_CURSOR) or [])
        self.changed()

    def _catalog_loaded(self, names: Sequence[str]) -> None:
        """The worker's catalog. An empty answer (SDK unreachable) keeps what is there."""
        if names:
            self._catalog = [str(item) for item in names]
            self.changed()

    def _trim(self, items: list[str]) -> list[str]:
        depth = clamp_depth(self._depth)
        return list(items[-depth:]) if len(items) > depth else list(items)

    def _store(self) -> None:
        self._parameters[PARAM_MAX_DEPTH] = str(self._depth)
        self._parameters[PARAM_SHORT_LIST] = SPLIT.join(self._short)
        self._parameters[PARAM_CHOSEN] = self._chosen
        self._parameters[PARAM_PROVIDER] = self._provider

    def _sync(self) -> None:
        if self._chosen not in self._short:
            self._chosen = self._short[-1] if self._short else ""
        self._store()
        self.emit_value("model", self._chosen)
        self.changed()
