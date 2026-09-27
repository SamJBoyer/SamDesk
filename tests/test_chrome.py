"""Node costume tokens — no DPG required."""

from megadesk_contracts.chrome import (
    CHERRY,
    COLOR,
    GATE,
    GREEN,
    INK,
    SIGNAL,
    STATUS_FAIL,
    STATUS_LIVE,
    STATUS_OK,
    STATUS_WARN,
    WORK,
    costume_for,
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


def test_outcome_colors_are_the_success_and_failure_lamps() -> None:
    """Cherry and green sit in the gaps between the cable accents."""
    assert STATUS_OK is GREEN
    assert STATUS_FAIL is CHERRY
    assert STATUS_LIVE is SIGNAL
    assert STATUS_WARN is GATE
    assert GREEN != SIGNAL
    assert CHERRY not in {SIGNAL, COLOR, GATE, WORK}
    assert GREEN not in {SIGNAL, COLOR, GATE, WORK}
    assert GREEN[1] > GREEN[0] and GREEN[1] > GREEN[2]
    assert CHERRY[0] > CHERRY[1] and CHERRY[0] > CHERRY[2]
