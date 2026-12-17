"""Which node model class each graph member gets, and re-importing them on reload.

A node exposes its model with ``get_model_spec()`` in its entry module, beside
``get_fe_spec`` (``runner.md``, "Node model"). The catalog imports only the
nodes a graph uses (``samdesk_contracts.discovery.node_module``), never the
whole tree, and remembers what it found. A node with no ``get_model_spec`` is
*no model* (reported, not fatal); a node whose import or ``get_model_spec``
raises is *failed* (the member is ``error``).
"""

from __future__ import annotations

import importlib
import logging
import sys
from dataclasses import dataclass
from types import ModuleType
from typing import Callable, Optional

from samdesk_contracts.chrome import canonical_node_name
from samdesk_contracts.discovery import model_spec_of, node_module
from samdesk_contracts.runner.model import NodeModel

log = logging.getLogger("samdesk.runner.catalog")


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


@dataclass(frozen=True)
class ModelEntry:
    """What the catalog knows about one node name.

    ``model`` is the class to build, or ``None``. ``failed`` is true when the
    node could not be imported or its ``get_model_spec`` raised (``problem``
    says why); otherwise ``model=None`` means the node has no model yet, and
    ``problem`` is non-empty only when the node is not installed at all.
    """

    node_name: str
    model: Optional[type[NodeModel]] = None
    problem: str = ""
    failed: bool = False


class ModelCatalog:
    """Node name → :class:`ModelEntry`, looked up lazily and cached until :meth:`reload`.

    ``find_module`` replaces discovery in tests (``name -> module or None``).
    """

    def __init__(self, find_module: Optional[Callable[[str], Optional[ModuleType]]] = None) -> None:
        self._find_module = find_module or node_module
        self._entries: dict[str, ModelEntry] = {}
        self._modules: dict[str, ModuleType] = {}

    def lookup(self, node_name: str) -> ModelEntry:
        name = canonical_node_name(str(node_name or ""))
        found = self._entries.get(name)
        if found is None:
            found = self._entries[name] = self._load(name)
        return found

    def _load(self, name: str) -> ModelEntry:
        try:
            mod = self._find_module(name)
        except Exception as exc:  # noqa: BLE001 - a broken node must not stop the graph
            log.exception("node %s failed to import", name)
            return ModelEntry(name, None, f"{name} failed to import: {_describe(exc)}", True)
        if mod is None:
            return ModelEntry(name, None, f"node {name} is not installed")
        self._modules[name] = mod
        return self._entry_of(name, mod)

    @staticmethod
    def _entry_of(name: str, mod: ModuleType) -> ModelEntry:
        try:
            spec = model_spec_of(mod)
        except Exception as exc:  # noqa: BLE001
            log.exception("get_model_spec failed for %s", name)
            return ModelEntry(name, None, f"{name}: get_model_spec failed: {_describe(exc)}", True)
        if spec is None:
            return ModelEntry(name)
        return ModelEntry(name, spec.model)

    def reload(self) -> dict[str, str]:
        """Re-import every node looked up so far: its model module, then its entry module.

        The next :meth:`lookup` sees the new classes. Returns ``{node name:
        problem}`` for nodes that failed to re-import; those look up as
        ``failed``.
        """
        failures: dict[str, str] = {}
        old = dict(self._entries)
        self._entries.clear()
        for name, mod in list(self._modules.items()):
            entry = old.get(name)
            try:
                if entry is not None and entry.model is not None:
                    model_module = sys.modules.get(entry.model.__module__)
                    if model_module is not None and model_module is not mod:
                        importlib.reload(model_module)
                fresh = importlib.reload(mod)
            except Exception as exc:  # noqa: BLE001
                log.exception("re-importing %s failed", name)
                problem = f"{name} failed to re-import: {_describe(exc)}"
                failures[name] = problem
                self._entries[name] = ModelEntry(name, None, problem, True)
                continue
            self._modules[name] = fresh
            self._entries[name] = self._entry_of(name, fresh)
        return failures
