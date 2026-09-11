"""Node costume tokens — no DPG required."""

from megadesk_contracts.chrome import INK, SIGNAL, costume_for


def test_known_nodes_have_caps_titles_and_captions() -> None:
    pulse = costume_for("work_dispatcher")
    assert pulse.title.startswith("  ")
    assert pulse.title.strip() == "WORKDISPATCHER"
    assert "gate" in pulse.caption
    factory = costume_for("cloud_factory")
    assert "FACTORY" in factory.title
    review = costume_for("pr_manager")
    assert "review" in review.caption


def test_unknown_node_still_gets_a_costume() -> None:
    other = costume_for("ralph")
    assert "RALPH" in other.title
    assert other.title_color != SIGNAL
    assert INK[0] < 20
