"""Node costume tokens — no DPG required."""

from megadesk_contracts.chrome import (
    BLUE,
    CHERRY,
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
    pulse = costume_for("work_dispatcher")
    assert pulse.title.startswith("  ")
    assert pulse.title.strip() == "WORKDISPATCHER"
    assert "gate" in pulse.caption
    factory = costume_for("cloud_factory")
    assert "FACTORY" in factory.title
    review = costume_for("pr_manager")
    assert "review" in review.caption
    git = costume_for("git")
    assert git.title.strip() == "GIT"
    assert "remote" in git.caption
    pulse = costume_for("pulse")
    assert pulse.title.strip() == "PULSE"
    assert "timer" in pulse.caption
    oscillator = costume_for("oscillator")
    assert oscillator.title.strip() == "OSCILLATOR"
    assert "source" in oscillator.caption
    chroma = costume_for("chroma")
    assert "alchemy" in chroma.caption
    stage = costume_for("stage")
    assert stage.title.strip() == "STAGE"


def test_unknown_node_still_gets_a_costume() -> None:
    other = costume_for("ralph")
    assert "RALPH" in other.title
    assert other.title_color != SIGNAL
    assert INK[0] < 20


def test_selected_node_reads_lighter_than_the_idle_body() -> None:
    assert NODE_SELECTED[1] >= NODE_BG[1] + 24
    assert NODE_SELECTED[2] >= NODE_BG[2] + 24
    hover = costume_for("git").hover_color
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
