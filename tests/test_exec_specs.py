"""FE/BE spec split: get_fe_spec lists the Redis launch endpoints."""

from __future__ import annotations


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
    assert wd_fe().parameters == ("ISSUE_LABEL", "MAX_DEPTH")
    assert wd_fe().read_parameters is not None
    assert wd_fe().default_width == DEFAULT_WIDTH
    assert wd_fe().default_height == DEFAULT_HEIGHT
    assert wd_fe().native_graph is True
    assert wd_be() is None
    assert git_fe().backends == ()
    assert git_fe().parameters == ("GIT_URL",)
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


def test_remaining_nodes_do_not_declare_tools() -> None:
    import cloud_factory_node
    import cloud_remote_node
    import gh_access_node
    import merge_resolver_node
    import pulse_node
    import ticket_dispatcher_node

    for mod in (
        cloud_factory_node,
        cloud_remote_node,
        gh_access_node,
        merge_resolver_node,
        pulse_node,
        ticket_dispatcher_node,
    ):
        fn = getattr(mod, "get_tool_spec", None)
        assert fn is None or fn() is None
