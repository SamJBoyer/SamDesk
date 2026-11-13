from samdesk_contracts.cables import (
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


def test_whatwhy_pins_only_patch_whatwhy() -> None:
    src = pin_meta(node="TicketDispatcher", name="whatwhy", role="out", kind="whatwhy")
    dst = pin_meta(node="WorkStage", name="whatwhy", role="in", kind="whatwhy")
    signal = pin_meta(node="oscillator", name="signal", role="in", kind="signal")
    where = pin_meta(node="CursorCloudFactory", name="where", role="in", kind="where")
    why = pin_meta(node="WorkStage", name="why", role="in", kind="why")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, signal) is False
    assert kinds_compatible(src, where) is False
    assert kinds_compatible(src, why) is False


def test_model_pins_only_patch_model() -> None:
    src = pin_meta(node="Model", name="model", role="out", kind="model")
    dst = pin_meta(node="WorkStage", name="model", role="in", kind="model")
    git = pin_meta(node="GhAccessNode", name="gh", role="in", kind="gh")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, git) is False


def test_gh_pins_only_patch_gh() -> None:
    from samdesk_contracts.cables import PIN_KINDS

    src = pin_meta(node="GhAccessNode", name="gh", role="out", kind="gh")
    dst = pin_meta(node="TicketDispatcher", name="gh", role="in", kind="gh")
    work = pin_meta(node="CursorCloudFactory", name="where", role="in", kind="where")
    assert "gh" in PIN_KINDS
    assert "git" not in PIN_KINDS
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, work) is False


def test_member_id_parses_from_hosted_tags() -> None:
    assert member_id_from_node("samdesk::abc-123") == "abc-123"
    assert member_id_from_pin("samdesk::abc-123::work.in") == "abc-123"


def test_split_pin_tag_reads_member_name_and_role() -> None:
    assert split_pin_tag("samdesk::abc-123::git.out") == ("abc-123", "git", "out")
    assert split_pin_tag("samdesk::abc-123::work.in") == ("abc-123", "work", "in")
    assert split_pin_tag("samdesk::abc-123") is None
    assert split_pin_tag("signal.out") is None


def test_when_pins_only_patch_when() -> None:
    from samdesk_contracts.cables import PIN_KINDS

    src = pin_meta(node="Pulse", name="when", role="out", kind="when")
    dst = pin_meta(node="TicketDispatcher", name="when", role="in", kind="when")
    stage = pin_meta(node="WorkStage", name="when", role="in", kind="when")
    git = pin_meta(node="GhAccessNode", name="gh", role="in", kind="gh")
    signal = pin_meta(node="oscillator", name="signal", role="in", kind="signal")
    work = pin_meta(node="TicketDispatcher", name="whatwhy", role="out", kind="whatwhy")
    wildcard = pin_meta(node="Pulse", name="wildcard", role="out", kind="wildcard")
    poll = pin_meta(node="TicketDispatcher", name="poll", role="in", kind="poll")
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
    from samdesk_contracts.chrome import COLOR, GATE, SIGNAL, WORK
    from samdesk_contracts.cables import pin_label_color

    assert WORK == (176, 96, 255, 255)
    assert pin_label_color("work") == WORK
    assert pin_label_color("why") == WORK
    assert pin_label_color("whatwhy") == WORK
    assert pin_label_color("where") == WORK
    assert pin_label_color("model") == COLOR
    assert pin_label_color("gh") == SIGNAL
    assert pin_label_color("json") == COLOR
    assert pin_label_color("signal") == SIGNAL
    assert pin_label_color("when") == GATE
    assert WORK != SIGNAL



def test_forgetting_a_node_drops_its_json_and_pulse_handlers_too() -> None:
    from engine.cables import CableGraph

    graph = CableGraph()
    graph.pulse_handlers.update({"samdesk::gone::when.in": print, "samdesk::stay::when.in": print})
    graph.json_handlers.update({"samdesk::gone::json.in": print, "samdesk::stay::json.in": print})
    graph.values.update({"samdesk::gone::json.out": {"delivery": "1"}, "samdesk::stay::x.out": 1})

    graph.forget_node("samdesk::gone")

    assert list(graph.pulse_handlers) == ["samdesk::stay::when.in"]
    assert list(graph.json_handlers) == ["samdesk::stay::json.in"]
    assert list(graph.values) == ["samdesk::stay::x.out"]
