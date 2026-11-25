import pytest
from samdesk_ui.cables import (
    kinds_compatible,
    member_id_from_node,
    member_id_from_pin,
    orient_ends,
    pin_meta,
    pin_tag,
    split_pin_tag,
)


def test_orient_requires_an_output_into_an_input() -> None:
    src = pin_meta(node="oscillator", name="signal", role="out", kind="signal")
    dst = pin_meta(node="chroma", name="signal", role="in", kind="signal")
    forward = orient_ends("a", "b", src, dst)
    assert forward is not None
    assert forward[0] == "a" and forward[1] == "b"
    flipped = orient_ends("a", "b", dst, src)
    assert flipped is not None
    assert flipped[0] == "b" and flipped[1] == "a"
    assert orient_ends("a", "b", src, src) is None
    assert orient_ends("a", "b", None, dst) is None


def test_mismatched_kinds_cannot_patch() -> None:
    src = pin_meta(node="oscillator", name="signal", role="out", kind="signal")
    gate = pin_meta(node="chroma", name="flash", role="in", kind="gate")
    color = pin_meta(node="chroma", name="tint", role="in", kind="color")
    assert kinds_compatible(src, src) is True
    assert kinds_compatible(src, gate) is False
    assert kinds_compatible(src, color) is False


def test_pin_tags_are_stable_under_the_hosted_node() -> None:
    assert pin_tag("samdesk::abc", "signal", "out") == "samdesk::abc::signal.out"


def test_work_order_pins_only_patch_work_order() -> None:
    src = pin_meta(node="IssueSelector", name="work_order", role="out", kind="work_order")
    dst = pin_meta(node="TaskStage", name="work_order", role="in", kind="work_order")
    signal = pin_meta(node="oscillator", name="signal", role="in", kind="signal")
    task = pin_meta(node="CursorCloudFactory", name="task", role="in", kind="task")
    why = pin_meta(node="TaskStage", name="why", role="in", kind="why")
    repo = pin_meta(node="GhAccessNode", name="repo", role="out", kind="repo")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, signal) is False
    assert kinds_compatible(src, task) is False
    assert kinds_compatible(src, why) is False
    assert kinds_compatible(src, repo) is False


def test_model_pins_only_patch_model() -> None:
    src = pin_meta(node="Model", name="model", role="out", kind="model")
    dst = pin_meta(node="TaskStage", name="model", role="in", kind="model")
    git = pin_meta(node="GhAccessNode", name="repo", role="in", kind="repo")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, git) is False


def test_gh_is_retired_and_repo_pins_only_patch_repo() -> None:
    from samdesk_ui.cables import PIN_KINDS

    src = pin_meta(node="GhAccessNode", name="repo", role="out", kind="repo")
    dst = pin_meta(node="IssueSelector", name="repo", role="in", kind="repo")
    work = pin_meta(node="CursorCloudFactory", name="task", role="in", kind="task")
    retired = pin_meta(node="GhAccessNode", name="gh", role="out", kind="gh")
    assert "repo" in PIN_KINDS
    assert "gh" not in PIN_KINDS
    assert "git" not in PIN_KINDS
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, work) is False
    assert kinds_compatible(retired, dst) is False


def test_member_id_parses_from_hosted_tags() -> None:
    assert member_id_from_node("samdesk::abc-123") == "abc-123"
    assert member_id_from_pin("samdesk::abc-123::work.in") == "abc-123"


def test_split_pin_tag_reads_member_name_and_role() -> None:
    assert split_pin_tag("samdesk::abc-123::git.out") == ("abc-123", "git", "out")
    assert split_pin_tag("samdesk::abc-123::work.in") == ("abc-123", "work", "in")
    assert split_pin_tag("samdesk::abc-123") is None
    assert split_pin_tag("signal.out") is None


def test_when_pins_only_patch_when() -> None:
    from samdesk_ui.cables import PIN_KINDS

    src = pin_meta(node="Pulse", name="when", role="out", kind="when")
    dst = pin_meta(node="IssueSelector", name="when", role="in", kind="when")
    stage = pin_meta(node="TaskStage", name="when", role="in", kind="when")
    git = pin_meta(node="GhAccessNode", name="repo", role="in", kind="repo")
    signal = pin_meta(node="oscillator", name="signal", role="in", kind="signal")
    work = pin_meta(node="IssueSelector", name="work_order", role="out", kind="work_order")
    wildcard = pin_meta(node="Pulse", name="wildcard", role="out", kind="wildcard")
    poll = pin_meta(node="IssueSelector", name="poll", role="in", kind="poll")
    assert "when" in PIN_KINDS
    assert "wildcard" not in PIN_KINDS
    assert "poll" not in PIN_KINDS
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, stage) is True
    assert kinds_compatible(src, git) is False
    assert kinds_compatible(src, signal) is False
    assert kinds_compatible(src, work) is False
    assert kinds_compatible(wildcard, dst) is False
    assert kinds_compatible(src, poll) is False
    assert kinds_compatible(poll, dst) is False


def test_work_labels_are_purple_and_git_stays_cyan() -> None:
    from samdesk_contracts.chrome import COLOR, COMMAND, GATE, REPO, SIGNAL, TARGET, WORK
    from samdesk_ui.cables import pin_label_color

    assert WORK == (176, 96, 255, 255)
    assert pin_label_color("work") == WORK
    assert pin_label_color("why") == WORK
    assert pin_label_color("work_order") == WORK
    assert pin_label_color("task") == WORK
    assert pin_label_color("model") == COLOR
    assert pin_label_color("repo") == REPO
    assert pin_label_color("target") == TARGET
    assert pin_label_color("command") == COMMAND
    assert len({REPO, TARGET, COMMAND, SIGNAL, COLOR, GATE, WORK}) == 7
    assert pin_label_color("json") == COLOR
    assert pin_label_color("signal") == SIGNAL
    assert pin_label_color("when") == GATE
    assert WORK != SIGNAL


def test_repo_target_and_command_connect_only_to_themselves() -> None:
    from samdesk_ui.cables import PIN_KINDS

    kinds = ("repo", "target", "command", "work_order", "task")
    for kind in kinds:
        assert kind in PIN_KINDS
    for kind in kinds:
        own = pin_meta(node="n", name=kind, role="out", kind=kind)
        for other in PIN_KINDS:
            other_pin = pin_meta(node="m", name=other, role="in", kind=other)
            assert kinds_compatible(own, other_pin) is (other == kind)


def test_string_cables_broadcast_the_latest_value_and_read_none_when_open() -> None:
    from samdesk_ui import cables
    from samdesk_ui.cables import (
        broadcast_command,
        broadcast_repo,
        broadcast_target,
        connected_command,
        connected_repo,
        connected_target,
        pin_tag,
    )

    class _Bus:
        zoom = 1.0

        def __init__(self) -> None:
            self.values: dict[str, object] = {}
            self.links: dict[str, str] = {}

        def write(self, pin: str, value: object) -> None:
            self.values[pin] = value

        def read(self, dst: str, default: object) -> object:
            src = self.links.get(dst)
            if src is None:
                return default
            return self.values.get(src, default)

        def connected(self, dst: str) -> bool:
            return dst in self.links

    bus = _Bus()
    cables.bind_graph(bus)
    try:
        assert connected_repo("input") is None
        assert connected_target("input") is None
        assert connected_command("input") is None
        broadcast_repo("output", " https://github.com/acme/widgets ")
        broadcast_target("output", " #12 ")
        broadcast_command("output", " fix the gate ")
        assert bus.values[pin_tag("output", "repo", "out")] == {
            "repo_url": "https://github.com/acme/widgets"
        }
        bus.links[pin_tag("input", "repo", "in")] = pin_tag("output", "repo", "out")
        bus.links[pin_tag("input", "target", "in")] = pin_tag("output", "target", "out")
        bus.links[pin_tag("input", "command", "in")] = pin_tag("output", "command", "out")
        assert connected_repo("input") == {"repo_url": "https://github.com/acme/widgets"}
        assert connected_target("input") == {"ref": "#12"}
        assert connected_command("input") == {
            "instructions": "fix the gate",
            "title": "fix the gate",
        }
    finally:
        cables.bind_graph(None)



@pytest.mark.canvas
def test_a_worker_sees_an_addressing_cable_before_the_next_frame(harness) -> None:
    """A TASK cable seated after the last tick is already in the worker copy.

    TaskStage reads inputs off the frame thread. The copy used to update only
    at the end of ``tick``, so an order that arrived in that gap was consumed
    and dropped (``no TASK input``).
    """
    import threading

    from conftest import wire_pins

    stage = harness.drop("TaskStage")
    factory = harness.drop("CursorCloudFactory")
    wire_pins(harness, stage, "task", factory, "task")
    pin = pin_tag(stage.tag_prefix, "task", "out")
    seen: list[list[dict[str, str]]] = []

    def read() -> None:
        seen.append(harness.board.cables.addressed_inputs(pin))

    worker = threading.Thread(target=read, name="listener")
    worker.start()
    worker.join(5)
    assert seen == [
        [{"input_id": factory.member_id, "graphtype": "CursorCloudFactory"}]
    ]

    item = next(iter(harness.board.cables.links))
    harness.board.cables.on_delink(None, item)
    seen.clear()
    worker = threading.Thread(target=read, name="listener")
    worker.start()
    worker.join(5)
    assert seen == [[]]


def test_forgetting_a_node_drops_its_pulse_handlers_and_values() -> None:
    from samdesk_canvas.board.cables import CableGraph

    graph = CableGraph()
    graph.pulse_handlers.update({"samdesk::gone::when.in": print, "samdesk::stay::when.in": print})
    graph.values.update(
        {
            "samdesk::gone::json.out": {"delivery": "1"},
            "samdesk::stay::x.out": {"name": "stay"},
        }
    )

    graph.forget_node("samdesk::gone")

    assert list(graph.pulse_handlers) == ["samdesk::stay::when.in"]
    assert list(graph.values) == ["samdesk::stay::x.out"]
