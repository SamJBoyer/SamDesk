"""FE/BE spec split: get_fe_spec lists the Redis launch endpoints."""

from __future__ import annotations

from pathlib import Path


def test_be_nodes_declare_their_launch_endpoints() -> None:
    from samdesk_contracts import KIND_MACHINE
    from cloud_factory_node import get_be_spec as cloud_be
    from cloud_factory_node import get_fe_spec as cloud_fe

    assert cloud_fe().backends == ("CursorCloudFactory",)
    assert cloud_fe().parameters == ("MAX_DEPTH",)
    assert cloud_fe().read_parameters is not None
    assert cloud_be().name == "CursorCloudFactory"
    assert cloud_fe().kind == KIND_MACHINE

    from cloud_remote_node import get_be_spec as remote_be
    from cloud_remote_node import get_fe_spec as remote_fe

    assert remote_fe().backends == ("CursorRemoteFactory",)
    assert remote_fe().parameters == ("MACHINE", "MAX_DEPTH")
    assert remote_fe().read_parameters is not None
    assert remote_be().name == "CursorRemoteFactory"
    assert remote_fe().kind == KIND_MACHINE


def test_fe_only_nodes_do_not_launch_a_backend() -> None:
    from gh_access_node import get_be_spec as git_be
    from gh_access_node import get_fe_spec as git_fe
    from merge_resolver_node import get_be_spec as mm_be
    from merge_resolver_node import get_fe_spec as mm_fe
    from pulse_node import get_be_spec as pulse_be
    from pulse_node import get_fe_spec as pulse_fe
    from ticket_dispatcher_app import DEFAULT_HEIGHT, DEFAULT_WIDTH
    from ticket_dispatcher_node import get_be_spec as wd_be
    from ticket_dispatcher_node import get_fe_spec as wd_fe

    assert wd_fe().backends == ()
    assert wd_fe().parameters == ("ISSUE_LABEL", "MAX_DEPTH", "MUX")
    assert wd_fe().read_parameters is not None
    assert wd_fe().default_width == DEFAULT_WIDTH
    assert wd_fe().default_height == DEFAULT_HEIGHT
    assert wd_fe().native_graph is True
    assert wd_be() is None
    assert git_fe().backends == ()
    assert git_fe().parameters == ("GIT_URL", "BRANCH")
    assert git_fe().read_parameters is not None
    assert git_fe().native_graph is True
    assert git_be() is None
    assert mm_fe().backends == ()
    assert mm_fe().parameters == ("MAX_DEPTH",)
    assert mm_fe().read_parameters is not None
    assert mm_be() is None
    assert pulse_fe().native_graph is True
    assert pulse_fe().backends == ()
    assert pulse_fe().parameters == ("TIMER_SEC", "TIMER_ON")
    assert pulse_fe().read_parameters is not None
    assert pulse_be() is None


def test_repo_nodes_declare_no_tools() -> None:
    """Discovery runs every node's ``get_tool_spec`` (when it has one) and keeps non-None."""
    from samdesk_contracts import discovery

    assert discovery.discover_tools() == {}


def _manifest_dirs() -> dict[str, Path]:
    from samdesk_contracts import discovery

    return {name: directory for name, _module, directory in discovery.iter_node_manifests()}


def test_every_node_spec_is_consistent_with_its_folder() -> None:
    """FE/BE specs line up with ``parameters.yaml`` and each other, for every node."""
    from samdesk_contracts import discover_backends, discover_frontends
    from samdesk_contracts.exec_spec import NODE_KINDS
    from samdesk_contracts.parameters import load_parameter_names

    dirs = _manifest_dirs()
    frontends = discover_frontends()
    backends = discover_backends()
    assert set(frontends) == set(dirs)
    # A back-end with no front-end to launch it would never start.
    assert set(backends) <= set(frontends)

    for name, spec in sorted(frontends.items()):
        assert spec.name == name
        assert spec.description.strip(), name
        assert spec.default_width > 0 and spec.default_height > 0, name
        assert spec.kind in NODE_KINDS, name
        assert spec.native_graph is True, name
        # The declared parameter names are the node's own parameters.yaml.
        assert spec.parameters == tuple(load_parameter_names(dirs[name])), name
        if spec.parameters:
            assert spec.read_parameters is not None, name
        # The FE launches exactly the BE this node ships, or none.
        shipped = (backends[name].name,) if name in backends else ()
        assert spec.backends == shipped, name
        if name in backends:
            assert backends[name].argv, name
