"""The secrets policy (docs/robots/ROBOTS.md, Host secrets), checked against the tree.

Front-ends share the canvas process, so nothing at runtime stops one from
reading a credential it never declared. These tests are that stop.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from samdesk_contracts import discover_backends
from samdesk_contracts.discovery import iter_node_manifests
from samdesk_contracts.parameters import load_parameter_names
from samdesk_contracts.secrets import (
    declared_secret_names,
    load_secret_names,
    looks_like_credential,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
NODES = SOURCE / "nodes"
GRAPHS = ROOT / "graphs"
HUMAN_GATE = SOURCE / "contracts" / "samdesk_contracts" / "human_gate.py"
_SKIP_DIRS = {"__pycache__", "Scope", "Floor", "notes", ".venv", "venv", "build", "dist"}

_TOKEN = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|crsr_[A-Za-z0-9]{20,}"
    r"|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
)
_HOST_PATH = re.compile(r"^([A-Za-z]:[\\/]|\\\\|/(home|Users|mnt|root|media|Volumes)/)")


def _node_dirs() -> dict[str, Path]:
    return {name: directory for name, _module, directory in iter_node_manifests(NODES)}


def _sources(directory: Path) -> list[Path]:
    return [
        path
        for path in sorted(directory.rglob("*.py"))
        if not _SKIP_DIRS.intersection(path.relative_to(directory).parts)
    ]


def _github_functions() -> frozenset[str]:
    """``human_gate`` functions that reach ``github_request``, so need ``GH_TOKEN``."""
    tree = ast.parse(HUMAN_GATE.read_text(encoding="utf-8"))
    refs = {
        node.name: {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    needs = {"github_request", "resolve_github_token"}
    grew = True
    while grew:
        grew = False
        for name, names in refs.items():
            if name not in needs and names & needs:
                needs.add(name)
                grew = True
    return frozenset(needs)


def _const(node: ast.AST) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _is_environ(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
        isinstance(node, ast.Name) and node.id == "environ"
    )


def _env_reads(tree: ast.AST) -> set[str]:
    """Names read straight from ``os.environ`` / ``os.getenv``."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _is_environ(node.value):
            names.add(_const(node.slice))
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "get" and _is_environ(func.value):
                names.add(_const(node.args[0]))
            elif (isinstance(func, ast.Attribute) and func.attr == "getenv") or (
                isinstance(func, ast.Name) and func.id == "getenv"
            ):
                names.add(_const(node.args[0]))
    names.discard("")
    return names


def _secrets_used(tree: ast.AST, github: frozenset[str]) -> set[str]:
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name == "get_secret" and _const(node.args[0]):
                used.add(_const(node.args[0]))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "samdesk_contracts.human_gate":
                if {alias.name for alias in node.names} & github:
                    used.add("GH_TOKEN")
            elif module.split(".")[0] == "cursor_sdk":
                used.add("CURSOR_API_KEY")
        elif isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] == "cursor_sdk" for alias in node.names):
                used.add("CURSOR_API_KEY")
    return used


def test_nodes_read_credentials_only_through_get_secret() -> None:
    catalog = declared_secret_names(NODES)
    offenders: list[str] = []
    for directory in sorted(set(_node_dirs().values())):
        for path in _sources(directory):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for name in sorted(_env_reads(tree)):
                if name in catalog or looks_like_credential(name):
                    offenders.append(f"{path.relative_to(ROOT)}: {name}")
    assert not offenders, "read these with get_secret():\n" + "\n".join(offenders)


def test_every_secret_a_node_uses_is_declared() -> None:
    github = _github_functions()
    missing: list[str] = []
    for directory in sorted(set(_node_dirs().values())):
        used: set[str] = set()
        for path in _sources(directory):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            used |= _secrets_used(tree, github)
        undeclared = used - set(load_secret_names(directory))
        if undeclared:
            missing.append(f"{directory.relative_to(ROOT)}: {', '.join(sorted(undeclared))}")
    assert not missing, "add these to the node's secrets.yaml:\n" + "\n".join(missing)


def test_backends_carry_their_declaration(monkeypatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "")
    dirs = _node_dirs()
    backends = discover_backends()
    assert backends, "no back-ends discovered"
    for name, spec in backends.items():
        assert name in dirs, f"{name} has no manifest row"
        assert spec.secrets == load_secret_names(dirs[name]), name


_CLAUDE_SECRETS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


def test_claude_secrets_are_platform_secrets_and_compose_delivered() -> None:
    import sys

    from samdesk_contracts.secrets import PLATFORM_SECRETS

    scripts = str(ROOT / "tools" / "scripts")
    sys.path.insert(0, scripts)
    try:
        from stack_env import AGENT_HOST_SECRETS, CANVAS_SECRETS, SERVER_SECRETS
    finally:
        sys.path.remove(scripts)
    compose = (SOURCE / "docker-compose.yml").read_text(encoding="utf-8")
    for name in _CLAUDE_SECRETS:
        assert name in PLATFORM_SECRETS and looks_like_credential(name)
        assert name not in SERVER_SECRETS
        assert f"  {name}:\n    environment: {name}\n" in compose
    # The API key is the canvas's (the Model node); the subscription token is
    # agent-host's alone, so the canvas cannot hand it to anything.
    assert "ANTHROPIC_API_KEY" in CANVAS_SECRETS and "ANTHROPIC_API_KEY" not in AGENT_HOST_SECRETS
    assert "CLAUDE_CODE_OAUTH_TOKEN" in AGENT_HOST_SECRETS
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in CANVAS_SECRETS
    # The agent's GitHub token is its own secret, in agent-host only (the canvas keeps GH_TOKEN).
    assert AGENT_HOST_SECRETS == ("CLAUDE_CODE_OAUTH_TOKEN", "AGENT_GH_TOKEN")
    assert "AGENT_GH_TOKEN" in PLATFORM_SECRETS and "AGENT_GH_TOKEN" not in CANVAS_SECRETS
    assert "GH_TOKEN" not in AGENT_HOST_SECRETS


def test_claude_secrets_stay_optional() -> None:
    # Compose is handed "" for a name 1Password lacks, so nothing may require a
    # value at start-up, and no image layer may bake one in.
    dockerfile = (SOURCE / "docker" / "Dockerfile").read_text(encoding="utf-8")
    compose = (SOURCE / "docker-compose.yml").read_text(encoding="utf-8")
    for name in _CLAUDE_SECRETS:
        assert name not in dockerfile
        assert f"{name}: ${{" not in compose
        assert f"{name}:?" not in compose


def test_claude_token_shapes_are_caught_in_graphs() -> None:
    assert _TOKEN.search("sk-ant-oat01-" + "A" * 40)
    assert _TOKEN.search("sk-ant-api03-" + "b" * 40)


def test_no_graph_parameter_is_a_secret() -> None:
    catalog = declared_secret_names(NODES)
    for directory in sorted(set(_node_dirs().values())):
        for name in load_parameter_names(directory):
            assert name not in catalog and not looks_like_credential(name), (
                f"{directory.relative_to(ROOT)} declares {name} as a graph parameter"
            )


def test_tracked_graphs_hold_no_credentials_or_host_paths() -> None:
    # Recursive: saved modules (graphs/modules/*.json) are tracked graphs too.
    graphs = sorted(GRAPHS.rglob("*.json"))
    assert graphs
    for path in graphs:
        label = path.relative_to(GRAPHS).as_posix()
        text = path.read_text(encoding="utf-8")
        assert not _TOKEN.search(text), f"{label} contains a credential"
        members = json.loads(text).get("members") or {}
        for member in members.values():
            for key, value in (member.get("parameters") or {}).items():
                assert not _HOST_PATH.match(str(value)), (
                    f"{label}: {key} holds a host path; name a folder grant instead"
                )
