"""Discover SamDesk nodes and resolve FE/BE/model/tool specs.

In-repo nodes are found by reading ``[project.entry-points."SamDesk.nodes"]``
from ``nodes/**/pyproject.toml`` (stdlib ``tomllib``). Each node directory is
put on ``sys.path`` and ``PYTHONPATH`` so the canvas and the back-ends its
Supervisor launches import it without ``pip install``.

Installed ``SamDesk.nodes`` entry points are a fallback for a package that is
not in the tree. A tree entry with the same name wins.

A node's entry module may expose ``get_fe_spec`` (the canvas view),
``get_be_spec`` (a Supervisor back-end), ``get_model_spec`` (the headless
model a graph runner hosts, ``samdesk_contracts.runner.model``), and
``get_tool_spec``. ``SAMDESK_NODES_ROOT`` points discovery at another tree
(tests use it for fixture nodes).
"""

from __future__ import annotations

import importlib
import inspect
import logging
import os
import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterator, Mapping, Optional

from samdesk_contracts.chrome import canonical_node_name
from samdesk_contracts.exec_spec import BeSpec, FeSpec
from samdesk_contracts.paths import core_package_dirs, resolve_source_root
from samdesk_contracts.runner.model import MODEL_SPEC_FUNCTION, ModelSpec, NodeModel

log = logging.getLogger("samdesk_contracts.discovery")

ENTRY_POINT_GROUP = "SamDesk.nodes"
ENV_NODES_ROOT = "SAMDESK_NODES_ROOT"

# Disposable checkouts and environments that must not be scanned.
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".eggs",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "venv",
        "Floor",
        "Scope",
        "notes",
        "build",
        "dist",
    }
)


@dataclass(frozen=True)
class _Ref:
    name: str
    load: Callable[[], Optional[ModuleType]]


def nodes_root() -> Path:
    """Directory whose ``pyproject.toml`` files declare ``SamDesk.nodes``.

    ``SAMDESK_NODES_ROOT`` wins. Otherwise this is ``<source>/nodes``.
    """
    env = (os.environ.get(ENV_NODES_ROOT) or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (resolve_source_root() / "nodes").resolve()


def _iter_pyprojects(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name
            for name in dirnames
            if name not in _SKIP_DIRS and not name.startswith(".") and not name.endswith(".egg-info")
        ]
        if "pyproject.toml" in filenames:
            yield Path(dirpath) / "pyproject.toml"


def _manifest_table(path: Path) -> dict[str, str]:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        log.exception("could not read node manifest %s", path)
        return {}
    project = data.get("project")
    if not isinstance(project, dict):
        return {}
    groups = project.get("entry-points")
    if not isinstance(groups, dict):
        return {}
    table = groups.get(ENTRY_POINT_GROUP)
    if not isinstance(table, dict):
        return {}
    out: dict[str, str] = {}
    for name, target in table.items():
        if isinstance(name, str) and isinstance(target, str) and target.strip():
            out[name] = target.strip()
    return out


def _module_name(target: str) -> str:
    """``module`` or ``module:attr`` → module name."""
    return target.split(":", 1)[0].strip()


def iter_node_manifests(root: Path | None = None) -> Iterator[tuple[str, str, Path]]:
    """Yield ``(entry name, module, node directory)`` from the tree.

    The entry-point table is a manifest. Nothing has to be installed for a
    row to show up here.
    """
    base = root if root is not None else nodes_root()
    for path in _iter_pyprojects(base):
        for name, target in _manifest_table(path).items():
            module = _module_name(target)
            if module:
                yield name, module, path.parent.resolve()


def _prepend_sys_path(path: Path) -> None:
    text = str(path.resolve())
    key = os.path.normcase(text)
    kept: list[str] = []
    for entry in sys.path:
        if not entry:
            kept.append(entry)
            continue
        try:
            current = os.path.normcase(str(Path(entry).resolve()))
        except OSError:
            kept.append(entry)
            continue
        if current != key:
            kept.append(entry)
    sys.path[:] = [text, *kept]


def import_path_entries(root: Path | None = None) -> list[Path]:
    """Node roots, then the core package directories, with duplicates removed."""
    ordered: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if not resolved.is_dir():
            return
        key = os.path.normcase(str(resolved))
        if key in seen:
            return
        seen.add(key)
        ordered.append(resolved)

    directories = {directory for _name, _module, directory in iter_node_manifests(root)}
    for directory in sorted(directories, key=lambda item: os.path.normcase(str(item))):
        add(directory)
    for directory in core_package_dirs():
        add(directory)
    return ordered


def apply_import_path(root: Path | None = None) -> str:
    """Put discovered roots at the front of ``sys.path`` and ``PYTHONPATH``.

    Back-end processes the Supervisor launches inherit ``PYTHONPATH``.
    Returns the value written to the environment.
    """
    entries = [str(path) for path in import_path_entries(root)]
    for path in reversed(entries):
        _prepend_sys_path(Path(path))
    existing = [part for part in os.environ.get("PYTHONPATH", "").split(os.pathsep) if part]
    merged: list[str] = []
    seen: set[str] = set()
    for part in entries + existing:
        key = os.path.normcase(part)
        if key in seen:
            continue
        seen.add(key)
        merged.append(part)
    value = os.pathsep.join(merged)
    os.environ["PYTHONPATH"] = value
    return value


def _import_tree_module(directory: Path, module: str) -> ModuleType:
    _prepend_sys_path(directory)
    loaded = importlib.import_module(module)
    if not isinstance(loaded, ModuleType):
        raise TypeError(f"{module} did not import as a module")
    return loaded


def _module_of(loaded: object) -> Optional[ModuleType]:
    if isinstance(loaded, ModuleType):
        return loaded
    if callable(loaded):
        return inspect.getmodule(loaded)
    return None


def _installed_refs(skip: set[str]) -> list[_Ref]:
    try:
        installed = list(entry_points().select(group=ENTRY_POINT_GROUP))
    except Exception:
        log.exception("installed %s entry points could not be read", ENTRY_POINT_GROUP)
        return []
    refs: list[_Ref] = []
    for ep in installed:
        if ep.name in skip:
            continue

        def load(ep=ep) -> Optional[ModuleType]:
            try:
                loaded = ep.load()
            except ModuleNotFoundError as exc:
                log.warning(
                    "installed SamDesk.nodes entry %s is not importable (%s)",
                    ep.name,
                    exc,
                )
                return None
            mod = _module_of(loaded)
            if mod is None:
                log.error("SamDesk.nodes entry %s did not resolve to a module", ep.name)
            return mod

        refs.append(_Ref(ep.name, load))
    return refs


def _refs() -> list[_Ref]:
    apply_import_path()
    refs: list[_Ref] = []
    seen: set[str] = set()
    for name, module, directory in iter_node_manifests():
        if name in seen:
            log.error("duplicate SamDesk.nodes entry %s in %s", name, directory)
            continue
        seen.add(name)

        def load(directory: Path = directory, module: str = module) -> ModuleType:
            return _import_tree_module(directory, module)

        refs.append(_Ref(name, load))
    refs.extend(_installed_refs(seen))
    return refs


def _takes_parameters(fn: Callable[..., Any]) -> bool:
    """Whether ``fn`` accepts a ``parameters`` keyword.

    Nodes without parameters keep a zero-argument ``get_fe_spec``, so the caller
    must not force the keyword on them.
    """
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in signature.parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == "parameters" and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _call_spec_fn(
    fn: Callable[..., Any],
    parameters: Optional[Mapping[str, str]] = None,
) -> Any:
    if parameters is not None and _takes_parameters(fn):
        return fn(parameters=parameters)
    return fn()


def _call_fe(
    mod: Optional[ModuleType],
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    if mod is None or not callable(getattr(mod, "get_fe_spec", None)):
        return None
    spec = _call_spec_fn(mod.get_fe_spec, parameters=parameters)
    return spec if isinstance(spec, FeSpec) else None


def _call_be(mod: Optional[ModuleType]) -> BeSpec | None:
    if mod is None or not callable(getattr(mod, "get_be_spec", None)):
        return None
    spec = mod.get_be_spec()
    return spec if isinstance(spec, BeSpec) else None


def _scan(name: str, call) -> FeSpec | BeSpec | None:
    """Load entries and return the first spec whose name matches ``name``."""
    found = _refs()
    ordered = [ref for ref in found if ref.name == name]
    ordered += [ref for ref in found if ref.name != name]

    for ref in ordered:
        try:
            spec = call(ref.load())
        except Exception:
            log.exception("spec load failed for %s", ref.name)
            continue
        if spec is not None and name in (ref.name, getattr(spec, "name", None)):
            return spec
    return None


def load_fe_spec(
    name: str,
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """Resolve one FE spec by name, built with ``parameters`` folded in.

    Matches the manifest / entry-point name first, then ``FeSpec.name``.
    An old catalog id (``git``, ``work_dispatcher``, …) resolves to the
    camel-case name.
    """
    name = canonical_node_name(name)

    def call(mod: Optional[ModuleType]) -> FeSpec | None:
        return _call_fe(mod, parameters)

    spec = _scan(name, call)
    return spec if isinstance(spec, FeSpec) else None


def load_be_spec(name: str) -> BeSpec | None:
    """Resolve one BE spec by manifest name or ``BeSpec.name``."""
    spec = _scan(canonical_node_name(name), _call_be)
    return spec if isinstance(spec, BeSpec) else None


def discover_frontends() -> dict[str, FeSpec]:
    """Return name → FeSpec for every node that exposes an FE."""
    out: dict[str, FeSpec] = {}
    for ref in _refs():
        try:
            spec = _call_fe(ref.load())
        except Exception:
            log.exception("FE discovery failed for %s", ref.name)
            continue
        if isinstance(spec, FeSpec):
            out[spec.name or ref.name] = spec
    return out


def discover_backends() -> dict[str, BeSpec]:
    """Return name → BeSpec for every node that exposes a BE."""
    out: dict[str, BeSpec] = {}
    for ref in _refs():
        try:
            spec = _call_be(ref.load())
        except Exception:
            log.exception("BE discovery failed for %s", ref.name)
            continue
        if isinstance(spec, BeSpec):
            out[spec.name or ref.name] = spec
    return out


def model_spec_of(mod: Optional[ModuleType]) -> ModelSpec | None:
    """``mod.get_model_spec()`` (``MODEL_SPEC_FUNCTION``), or ``None`` when the node has no model.

    Raises ``TypeError`` when the function returns something that is not a
    :class:`ModelSpec` naming a ``NodeModel`` subclass, and lets an exception
    from the function itself through: a broken model is not "no model".
    """
    fn = getattr(mod, MODEL_SPEC_FUNCTION, None) if mod is not None else None
    if not callable(fn):
        return None
    spec = fn()
    if spec is None:
        return None
    if not isinstance(spec, ModelSpec):
        raise TypeError(f"{MODEL_SPEC_FUNCTION}() returned {type(spec).__name__}, not ModelSpec")
    if not (isinstance(spec.model, type) and issubclass(spec.model, NodeModel)):
        raise TypeError(f"{MODEL_SPEC_FUNCTION}() names {spec.model!r}, not a NodeModel subclass")
    return spec


def node_module(name: str) -> Optional[ModuleType]:
    """Import one node's entry module by manifest or entry-point name; no other node is imported.

    An old catalog id resolves to the camel-case name. ``None`` when no node
    has that name. Import errors are raised.
    """
    name = canonical_node_name(name)
    for ref in _refs():
        if ref.name == name:
            return ref.load()
    return None


def load_model_spec(name: str) -> ModelSpec | None:
    """Resolve one node's model spec by name (``get_model_spec`` beside ``get_fe_spec``).

    The node whose manifest name matches is imported alone. When no manifest
    has that name, every node is scanned for a ``ModelSpec.name`` that does.
    ``None`` means the node has no model yet (or does not exist).
    """
    name = canonical_node_name(name)
    mod = node_module(name)
    if mod is not None:
        return model_spec_of(mod)
    spec = _scan(name, model_spec_of)
    return spec if isinstance(spec, ModelSpec) else None


def discover_models() -> dict[str, ModelSpec]:
    """Return name → ModelSpec for every node that exposes a model."""
    out: dict[str, ModelSpec] = {}
    for ref in _refs():
        try:
            spec = model_spec_of(ref.load())
        except Exception:
            log.exception("model discovery failed for %s", ref.name)
            continue
        if spec is not None:
            out[spec.name or ref.name] = spec
    return out


def discover_tools() -> dict[str, Any]:
    """Return name → tool spec for every node whose module defines ``get_tool_spec``.

    A missing function or a ``None`` return means the node has no tools. Import
    failures are logged and skipped, same as FE/BE discovery.
    """
    out: dict[str, Any] = {}
    for ref in _refs():
        try:
            mod = ref.load()
        except Exception:
            log.exception("tool discovery failed for %s", ref.name)
            continue
        fn = getattr(mod, "get_tool_spec", None) if mod is not None else None
        if not callable(fn):
            continue
        try:
            spec = fn()
        except Exception:
            log.exception("get_tool_spec failed for %s", ref.name)
            continue
        if spec is None:
            continue
        key = getattr(spec, "name", None) or ref.name
        out[str(key)] = spec
    return out


def get_backend(name: str) -> Optional[BeSpec]:
    """Resolve a BE spec by node name (manifest name or BeSpec.name)."""
    return load_be_spec(name)
