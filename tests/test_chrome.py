"""Node costume tokens — no DPG required."""

from samdesk_contracts.chrome import (
    BLUE,
    CHERRY,
    CONNECTION_LAMP_TIP,
    LAMP_OFF,
    COLOR,
    GATE,
    GREEN,
    INK,
    NODE_BG,
    NODE_SELECTED,
    ORANGE,
    SIGNAL,
    STATUS_COLORS,
    STATUS_FAIL,
    STATUS_FAILURE,
    STATUS_LIVE,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_SUCCESS,
    STATUS_WARN,
    STATUS_WARNING,
    WORK,
    costume_for,
    selected_title_color,
)


def test_known_nodes_have_caps_titles_and_captions() -> None:
    pulse = costume_for("IssueSelector")
    assert pulse.title.startswith("  ")
    assert pulse.title.strip() == "ISSUE SELECTOR"
    assert "gate" in pulse.caption
    factory = costume_for("CursorCloudFactory")
    assert factory.title.strip() == "CURSOR CLOUD FACTORY"
    remote = costume_for("CursorRemoteFactory")
    assert remote.title.strip() == "CURSOR REMOTE FACTORY"
    merge = costume_for("MergeResolver")
    assert merge.title.strip() == "MERGE RESOLVER"
    assert "merge" in merge.caption
    git = costume_for("GhAccessNode")
    assert git.title.strip() == "GH ACCESS NODE"
    assert "remote" in git.caption
    pulse = costume_for("Pulse")
    assert pulse.title.strip() == "PULSE"
    assert "timer" in pulse.caption
    test = costume_for("BranchSelector")
    assert test.title.strip() == "BRANCH SELECTOR"
    assert "branch" in test.caption
    assert costume_for("TestDispatcher").title.strip() == "BRANCH SELECTOR"


def test_node_classes_share_one_hue() -> None:
    """Cloud is purple, dispatch and merge are orange, git is blue, pulse is red."""
    pairs = (
        ("CursorCloudFactory", "CursorRemoteFactory"),
        ("IssueSelector", "MergeResolver"),
        ("IssueSelector", "BranchSelector"),
        ("GhAccessNode", "IssueBuilder"),
    )
    for left_name, right_name in pairs:
        left, right = costume_for(left_name), costume_for(right_name)
        assert left.title_color == right.title_color
        assert left.hover_color == right.hover_color
    cloud = costume_for("CursorCloudFactory").hover_color
    gate = costume_for("IssueSelector").hover_color
    git = costume_for("GhAccessNode").hover_color
    pulse = costume_for("Pulse").hover_color
    assert cloud[2] > cloud[0] > cloud[1]
    assert gate[0] > gate[1] > gate[2]
    assert git[2] > git[0] and git[2] > git[1]
    assert pulse[0] > pulse[1] and pulse[0] > pulse[2]
    assert costume_for("Pulse").title_color != costume_for("IssueSelector").title_color
    assert costume_for("Folder").hover_color != git


def test_connecting_lamp_pulses_blue() -> None:
    """A remote that is still opening is blue, never grey or orange."""
    from samdesk_contracts.chrome import connecting_lamp

    assert LAMP_OFF == (0, 0, 0, 0)
    assert CONNECTION_LAMP_TIP == "green: connected · blue: connecting · red: error"
    assert "git sink" not in CONNECTION_LAMP_TIP
    seen = set()
    for step in range(12):
        color = connecting_lamp(step * 0.1)
        assert color[2] > color[0] and color[2] > color[1]
        assert color[3] == 255
        assert color[2] >= int(BLUE[2] * 0.35)
        seen.add(color)
    assert len(seen) > 1


def test_unknown_node_still_gets_a_costume() -> None:
    other = costume_for("ralph")
    assert "RALPH" in other.title
    assert other.title_color != SIGNAL
    assert INK[0] < 20


def test_selected_node_reads_lighter_than_the_idle_body() -> None:
    assert NODE_SELECTED[1] >= NODE_BG[1] + 24
    assert NODE_SELECTED[2] >= NODE_BG[2] + 24
    hover = costume_for("GhAccessNode").hover_color
    lit = selected_title_color(hover)
    assert lit[0] > hover[0] and lit[1] > hover[1] and lit[2] > hover[2]


def test_outcome_colors_are_the_success_and_failure_lamps() -> None:
    """One palette: success green, failure red, pending blue, warning orange."""
    assert STATUS_SUCCESS is GREEN
    assert STATUS_FAILURE is CHERRY
    assert STATUS_PENDING is BLUE
    assert STATUS_WARNING is ORANGE
    assert STATUS_OK is STATUS_SUCCESS
    assert STATUS_FAIL is STATUS_FAILURE
    assert STATUS_LIVE is STATUS_PENDING
    assert STATUS_WARN is STATUS_WARNING
    assert STATUS_COLORS == {
        "success": GREEN,
        "failure": CHERRY,
        "pending": BLUE,
        "warning": ORANGE,
    }
    cables = {SIGNAL, COLOR, GATE, WORK}
    assert GREEN not in cables
    assert CHERRY not in cables
    assert BLUE not in cables
    assert ORANGE not in cables
    assert GREEN[1] > GREEN[0] and GREEN[1] > GREEN[2]
    assert CHERRY[0] > CHERRY[1] and CHERRY[0] > CHERRY[2]
    assert BLUE[2] > BLUE[0] and BLUE[2] > BLUE[1]
    assert ORANGE[0] > ORANGE[1] > ORANGE[2]
