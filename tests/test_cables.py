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
    src = pin_meta(node="work_dispatcher", name="whatwhy", role="out", kind="whatwhy")
    dst = pin_meta(node="work_stage", name="whatwhy", role="in", kind="whatwhy")
    signal = pin_meta(node="oscillator", name="signal", role="in", kind="signal")
    where = pin_meta(node="cloud_factory", name="where", role="in", kind="where")
    why = pin_meta(node="work_stage", name="why", role="in", kind="why")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, signal) is False
    assert kinds_compatible(src, where) is False
    assert kinds_compatible(src, why) is False


def test_model_pins_only_patch_model() -> None:
    src = pin_meta(node="model", name="model", role="out", kind="model")
    dst = pin_meta(node="work_stage", name="model", role="in", kind="model")
    git = pin_meta(node="git", name="git", role="in", kind="git")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, git) is False


def test_git_pins_only_patch_git() -> None:
    src = pin_meta(node="git", name="git", role="out", kind="git")
    dst = pin_meta(node="work_dispatcher", name="git", role="in", kind="git")
    work = pin_meta(node="cloud_factory", name="where", role="in", kind="where")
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


def test_poll_sink_accepts_poll_and_wildcard() -> None:
    src = pin_meta(node="pulse", name="poll", role="out", kind="poll")
    dst = pin_meta(node="work_dispatcher", name="poll", role="in", kind="poll")
    git = pin_meta(node="git", name="git", role="out", kind="git")
    work = pin_meta(node="work_dispatcher", name="whatwhy", role="out", kind="whatwhy")
    wildcard = pin_meta(node="pulse", name="wildcard", role="out", kind="wildcard")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(git, dst) is False
    assert kinds_compatible(work, dst) is False
    assert kinds_compatible(wildcard, dst) is True
    assert kinds_compatible(dst, wildcard) is False


def test_wildcard_pins_only_patch_wildcard() -> None:
    src = pin_meta(node="pulse", name="wildcard", role="out", kind="wildcard")
    dst = pin_meta(node="pulse", name="wildcard", role="in", kind="wildcard")
    git = pin_meta(node="git", name="git", role="in", kind="git")
    signal = pin_meta(node="oscillator", name="signal", role="in", kind="signal")
    poll = pin_meta(node="work_dispatcher", name="poll", role="in", kind="poll")
    assert kinds_compatible(src, dst) is True
    assert kinds_compatible(src, poll) is True
    assert kinds_compatible(src, git) is False
    assert kinds_compatible(src, signal) is False


def test_work_labels_are_purple_and_git_stays_cyan() -> None:
    from samdesk_contracts.chrome import COLOR, SIGNAL, WORK
    from samdesk_contracts.cables import pin_label_color

    assert WORK == (176, 96, 255, 255)
    assert pin_label_color("work") == WORK
    assert pin_label_color("why") == WORK
    assert pin_label_color("whatwhy") == WORK
    assert pin_label_color("where") == WORK
    assert pin_label_color("model") == COLOR
    assert pin_label_color("git") == SIGNAL
    assert pin_label_color("json") == COLOR
    assert pin_label_color("signal") == SIGNAL
    assert pin_label_color("wildcard") == pin_label_color("poll")
    assert WORK != SIGNAL

