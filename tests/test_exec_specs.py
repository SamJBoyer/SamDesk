"""FE/BE spec split: get_fe_spec lists the Redis launch endpoints."""

from __future__ import annotations


def test_be_nodes_declare_their_launch_endpoints() -> None:
    from megadesk_contracts import KIND_MACHINE
    from cloud_factory_node import get_be_spec as cloud_be
    from cloud_factory_node import get_fe_spec as cloud_fe

    assert cloud_fe().backends == ("cloud_factory",)
    assert cloud_fe().parameters == ("MAX_DEPTH",)
    assert cloud_fe().read_parameters is not None
    assert cloud_be().name == "cloud_factory"
    assert cloud_fe().kind == KIND_MACHINE

    from cloud_remote_node import get_be_spec as remote_be
    from cloud_remote_node import get_fe_spec as remote_fe

    assert remote_fe().backends == ("cloud_remote",)
    assert remote_fe().parameters == ("MACHINE",)
    assert remote_fe().read_parameters is not None
    assert remote_be().name == "cloud_remote"
    assert remote_fe().kind == KIND_MACHINE


def test_fe_only_nodes_do_not_launch_a_backend() -> None:
    from auto_integrate_node import get_be_spec as ai_be
    from auto_integrate_node import get_fe_spec as ai_fe
    from git_node import get_be_spec as git_be
    from git_node import get_fe_spec as git_fe
    from pr_manager_node import get_be_spec as pm_be
    from pr_manager_node import get_fe_spec as pm_fe
    from oscillator_node import get_be_spec as osc_be
    from oscillator_node import get_fe_spec as osc_fe
    from pulse_node import get_be_spec as pulse_be
    from pulse_node import get_fe_spec as pulse_fe
    from chroma_node import get_be_spec as chroma_be
    from chroma_node import get_fe_spec as chroma_fe
    from stage_node import get_be_spec as stage_be
    from stage_node import get_fe_spec as stage_fe
    from work_dispatcher_app import DEFAULT_HEIGHT, DEFAULT_WIDTH
    from work_dispatcher_node import get_be_spec as wd_be
    from work_dispatcher_node import get_fe_spec as wd_fe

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
    assert ai_fe().backends == ()
    assert ai_fe().parameters == ("MAX_DEPTH",)
    assert ai_fe().read_parameters is not None
    assert ai_be() is None
    assert pm_fe().backends == ()
    assert pm_fe().parameters == ("MAX_DEPTH",)
    assert pm_fe().read_parameters is not None
    assert pm_be() is None
    assert pulse_fe().native_graph is True
    assert pulse_fe().backends == ()
    assert pulse_fe().parameters == ("TIMER_SEC", "TIMER_ON")
    assert pulse_fe().read_parameters is not None
    assert pulse_be() is None
    assert osc_fe().native_graph is True
    assert osc_fe().backends == ()
    assert osc_be() is None
    assert chroma_fe().native_graph is True
    assert chroma_be() is None
    assert stage_fe().native_graph is True
    assert stage_be() is None


def test_remaining_nodes_do_not_declare_tools() -> None:
    import auto_integrate_node
    import chroma_node
    import cloud_factory_node
    import cloud_remote_node
    import git_node
    import pr_manager_node
    import oscillator_node
    import pulse_node
    import stage_node
    import work_dispatcher_node

    for mod in (
        auto_integrate_node,
        chroma_node,
        cloud_factory_node,
        cloud_remote_node,
        git_node,
        pr_manager_node,
        oscillator_node,
        pulse_node,
        stage_node,
        work_dispatcher_node,
    ):
        fn = getattr(mod, "get_tool_spec", None)
        assert fn is None or fn() is None
