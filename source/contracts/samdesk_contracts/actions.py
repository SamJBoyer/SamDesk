"""Node actions: the public calls of a node, declared as data.

Each node documents its public calls in ``API.md``. This module is the
machine-readable half of that document: one :class:`NodeAction` per call, so a
host (the MCP server in ``samdesk_engine.mcp``) can list, validate, and invoke
them without importing a node by name. The contract adds no call of its own:
``tests/test_action_parity.py`` fails when the declared names differ from the
calls in ``API.md``, when a ``fn`` does not resolve, or when a parameter name
is not in the Python signature.

Pure: no Dear PyGui, no other samdesk package. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

import importlib
import inspect
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

PARAM_TYPES = ("str", "int", "float", "bool", "list[str]")

PIN_ROLES = ("in", "out")


class ActionError(ValueError):
    """Arguments do not fit an action, or the action cannot be resolved.

    The message is written for the caller (a model): it names what was wrong
    and what would be accepted.
    """


@dataclass(frozen=True)
class ActionParam:
    """One argument of a node action, after ``tag_prefix``."""

    name: str
    type: str
    description: str
    required: bool = True
    enum: Optional[tuple[str, ...]] = None

    def __post_init__(self) -> None:
        if self.type not in PARAM_TYPES:
            raise ValueError(
                f"ActionParam {self.name!r}: type {self.type!r} is not one of {PARAM_TYPES}"
            )
        if self.enum is not None:
            object.__setattr__(self, "enum", tuple(str(item) for item in self.enum))

    def schema(self) -> dict[str, Any]:
        """JSON Schema for this argument."""
        if self.type == "list[str]":
            out: dict[str, Any] = {"type": "array", "items": {"type": "string"}}
        else:
            out = {
                "type": {
                    "str": "string",
                    "int": "integer",
                    "float": "number",
                    "bool": "boolean",
                }[self.type]
            }
        if self.enum is not None:
            out["enum"] = list(self.enum)
        out["description"] = self.description
        return out


@dataclass(frozen=True)
class NodeAction:
    """One public call of a node.

    ``name`` is the spelling in the node's ``API.md`` (``LIST_TICKETS``).
    ``fn`` is a dotted path (``issue_selector_app.list_tickets``) or the
    callable; either way it takes the hosted ``tag_prefix`` first, then
    ``params`` by name.

    ``read_only`` actions change nothing. ``destructive`` actions remove or
    cancel something. ``external`` actions reach outside SamDesk: a GitHub
    write, a Cursor cloud-agent launch or abort, anything that costs money or
    opens a pull request.
    """

    name: str
    fn: str | Callable[..., Any]
    summary: str
    params: tuple[ActionParam, ...] = ()
    returns: str = ""
    read_only: bool = False
    destructive: bool = False
    external: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "params", tuple(self.params))
        if self.read_only and (self.destructive or self.external):
            raise ValueError(
                f"NodeAction {self.name!r}: a read-only action is neither destructive nor external"
            )

    def resolve(self) -> Callable[..., Any]:
        """The Python callable behind this action."""
        return resolve_callable(self.fn)

    def input_schema(self) -> dict[str, Any]:
        """JSON Schema of the ``args`` object (``tag_prefix`` is supplied by the host)."""
        return {
            "type": "object",
            "properties": {param.name: param.schema() for param in self.params},
            "required": [param.name for param in self.params if param.required],
            "additionalProperties": False,
        }

    def hints(self) -> dict[str, bool]:
        """The three behavior hints, in MCP's vocabulary."""
        return {
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "openWorldHint": self.external,
        }

    def describe(self) -> dict[str, Any]:
        """JSON-ready description for catalogs and ``list_actions``."""
        return {
            "name": self.name,
            "summary": self.summary,
            "input_schema": self.input_schema(),
            "returns": self.returns,
            "read_only": self.read_only,
            "destructive": self.destructive,
            "external": self.external,
        }

    def check_args(self, args: Optional[Mapping[str, Any]]) -> dict[str, Any]:
        """Validate ``args`` against :attr:`params` and return them as keyword arguments.

        Raises :class:`ActionError` naming the accepted arguments.
        """
        given = dict(args or {})
        known = {param.name: param for param in self.params}
        accepted = ", ".join(
            f"{p.name}: {p.type}" + ("" if p.required else " (optional)") for p in self.params
        ) or "no arguments"
        unknown = sorted(set(given) - set(known))
        if unknown:
            raise ActionError(
                f"{self.name} does not take {', '.join(unknown)}. It takes: {accepted}."
            )
        missing = [p.name for p in self.params if p.required and p.name not in given]
        if missing:
            raise ActionError(
                f"{self.name} is missing {', '.join(missing)}. It takes: {accepted}."
            )
        out: dict[str, Any] = {}
        for name, value in given.items():
            out[name] = _coerce(self.name, known[name], value)
        return out


@dataclass(frozen=True)
class PinSpec:
    """One pin a node builds: its name, cable kind, and role (``in`` / ``out``).

    ``required`` marks a pin the node cannot do its job without; a graph
    description lists it under "Needs attention" while it is unconnected.

    ``live`` is False for a cable-multiplexer position that is parked when
    the node is first dropped (``samdesk_ui.mux``): the pin is declared, but
    it takes no cable. Which position is live can change at run time, so a
    model answers that with ``NodeModel.pin_live`` (graph runners refuse a
    cable to a parked pin, as the canvas does). ``describe()`` leaves it out.
    """

    name: str
    kind: str
    role: str
    required: bool = False
    description: str = ""
    live: bool = True

    def __post_init__(self) -> None:
        if self.role not in PIN_ROLES:
            raise ValueError(f"PinSpec {self.name!r}: role must be 'in' or 'out'")

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "role": self.role,
            "required": self.required,
            "description": self.description,
        }


def _coerce(action: str, param: ActionParam, value: Any) -> Any:
    def bad() -> ActionError:
        return ActionError(
            f"{action}: {param.name} must be {param.type}, got {type(value).__name__} {value!r}."
        )

    kind = param.type
    if kind == "str":
        if not isinstance(value, str):
            raise bad()
    elif kind == "bool":
        if not isinstance(value, bool):
            raise bad()
    elif kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise bad()
    elif kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise bad()
        value = float(value)
    else:
        if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
            raise bad()
        value = list(value)
    if param.enum is not None and kind != "list[str]" and str(value) not in param.enum:
        raise ActionError(
            f"{action}: {param.name} must be one of {', '.join(param.enum)}; got {value!r}."
        )
    return value


def resolve_callable(fn: str | Callable[..., Any]) -> Callable[..., Any]:
    """Turn ``module.attr`` (or a callable) into the callable. Raises :class:`ActionError`."""
    if callable(fn):
        return fn
    path = str(fn or "").strip()
    module_name, _, attr = path.rpartition(".")
    if not module_name or not attr:
        raise ActionError(f"{path!r} is not a dotted path to a function")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise ActionError(f"cannot import {module_name!r} for {path!r}: {exc}") from exc
    target = getattr(module, attr, None)
    if not callable(target):
        raise ActionError(f"{path!r} is not a function")
    return target


def find_action(actions: Sequence[NodeAction], name: str) -> Optional[NodeAction]:
    """The action called ``name``. Case is ignored: ``list_tickets`` finds ``LIST_TICKETS``."""
    wanted = str(name or "").strip().casefold()
    for action in actions:
        if action.name.casefold() == wanted:
            return action
    return None


def signature_params(fn: Callable[..., Any]) -> list[str]:
    """Parameter names of ``fn`` after the leading ``tag_prefix``."""
    names = [
        p.name
        for p in inspect.signature(fn).parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    ]
    return names[1:]


# --- API.md ---

_API_BLOCK = re.compile(r"<API>(.*?)</API>", re.DOTALL | re.IGNORECASE)
# ``LIST_TICKETS(tag_prefix) → [...]`` or ``set_gh_url(tag_prefix, url)``.
_CALL_WITH_ARGS = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(([^)]*)\)")
# A bare ``PULSE`` or ``LIST_FOLDERS`` line.
_BARE_CALL = re.compile(r"^([A-Z][A-Z0-9_]*)$")


def documented_calls(api_md: str) -> dict[str, Optional[list[str]]]:
    """The calls a node's ``API.md`` documents, in file order.

    A call is a line inside ``<API>…</API>`` that starts with ``NAME(`` or is a
    bare ``NAME`` in capitals. The value is the documented argument names after
    ``tag_prefix``, or ``None`` when the line gives no argument list.
    """
    block = _API_BLOCK.search(api_md or "")
    text = block.group(1) if block else ""
    calls: dict[str, Optional[list[str]]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        with_args = _CALL_WITH_ARGS.match(line)
        if with_args:
            args = [part.strip() for part in with_args.group(2).split(",") if part.strip()]
            calls[with_args.group(1)] = [a for a in args if a != "tag_prefix"]
            continue
        bare = _BARE_CALL.match(line)
        if bare:
            calls[bare.group(1)] = None
    return calls
