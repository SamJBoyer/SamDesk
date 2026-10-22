"""Node discovery reads the worktree manifest. It does not require pip install."""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path
from types import ModuleType

from samdesk_contracts import FeSpec
from samdesk_contracts import discovery


def _fe(name: str, description: str) -> FeSpec:
    return FeSpec(
        name=name,
        description=description,
        icon=None,
        default_width=32,
        default_height=32,
        build=lambda *_args, **_kwargs: None,
    )


def _write_node(root: Path, entry: str, module: str, description: str) -> None:
    package = root / entry
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        textwrap.dedent(
            f"""
            [project]
            name = "{entry}"
            version = "0.0.0"

            [project.entry-points."SamDesk.nodes"]
            {entry} = "{module}"
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    (package / f"{module}.py").write_text(
        textwrap.dedent(
            f"""
            def get_fe_spec(parameters=None):
                from samdesk_contracts import FeSpec
                return FeSpec(
                    name={entry!r},
                    description={description!r},
                    icon=None,
                    default_width=32,
                    default_height=32,
                    build=lambda *_a, **_k: None,
                )

            def get_be_spec():
                return None

            def get_tool_spec():
                return type("Tool", (), {{"name": {entry!r}}})()
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )


def test_tree_manifest_lists_in_repo_nodes() -> None:
    names = {name for name, _module, _directory in discovery.iter_node_manifests()}
    assert {
        "git",
        "pulse",
        "cloud_factory",
        "cloud_remote",
        "agent",
        "squad",
        "work_dispatcher",
        "scheduler",
        "auto_integrate",
        "pr_manager",
        "oscillator",
        "chroma",
        "stage",
    } <= names


def test_tree_node_is_discovered_without_an_install(tmp_path: Path, monkeypatch) -> None:
    nodes = tmp_path / "Nodes"
    _write_node(nodes, "widget", "widget_node", "from the tree")
    monkeypatch.setenv("SAMDESK_NODES_ROOT", str(nodes))

    class _Empty:
        def select(self, group):
            return []

    monkeypatch.setattr(discovery, "entry_points", lambda: _Empty())
    before = list(sys.path)
    try:
        found = discovery.discover_frontends()
        tools = discovery.discover_tools()
        path_value = discovery.apply_import_path()
    finally:
        sys.path[:] = before
        sys.modules.pop("widget_node", None)
    assert found["widget"].description == "from the tree"
    assert tools["widget"].name == "widget"
    assert str((nodes / "widget").resolve()) in path_value


def test_tree_entry_wins_over_an_installed_entry_point(tmp_path: Path, monkeypatch) -> None:
    nodes = tmp_path / "Nodes"
    _write_node(nodes, "widget", "widget_node", "from the tree")
    monkeypatch.setenv("SAMDESK_NODES_ROOT", str(nodes))

    installed = ModuleType("installed_widget_node")

    def get_fe_spec():
        return _fe("widget", "from pip")

    installed.get_fe_spec = get_fe_spec
    installed.get_be_spec = lambda: None

    class _Entry:
        name = "widget"

        def load(self):
            return installed

    class _Catalog:
        def select(self, group):
            assert group == discovery.ENTRY_POINT_GROUP
            return [_Entry()]

    monkeypatch.setattr(discovery, "entry_points", lambda: _Catalog())
    before = list(sys.path)
    try:
        found = discovery.discover_frontends()
    finally:
        sys.path[:] = before
        sys.modules.pop("widget_node", None)
    assert found["widget"].description == "from the tree"


def test_installed_entry_point_fills_a_name_the_tree_does_not_have(
    tmp_path: Path, monkeypatch
) -> None:
    nodes = tmp_path / "Nodes"
    nodes.mkdir()
    monkeypatch.setenv("SAMDESK_NODES_ROOT", str(nodes))

    installed = ModuleType("remote_node")

    def get_fe_spec():
        return _fe("remote", "installed only")

    installed.get_fe_spec = get_fe_spec
    installed.get_be_spec = lambda: None

    class _Entry:
        name = "remote"

        def load(self):
            return installed

    class _Catalog:
        def select(self, group):
            return [_Entry()]

    monkeypatch.setattr(discovery, "entry_points", lambda: _Catalog())
    before = list(sys.path)
    try:
        found = discovery.discover_frontends()
    finally:
        sys.path[:] = before
    assert found["remote"].description == "installed only"


def test_load_be_spec_reads_cloud_factory_from_the_tree() -> None:
    spec = discovery.load_be_spec("cloud_factory")
    assert spec is not None
    assert spec.name == "cloud_factory"
    assert spec.argv
