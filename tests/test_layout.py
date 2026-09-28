from megadesk_engine.display import BOTTOM_CHROME, TOP_CHROME, editor_host_height


def test_editor_host_reserves_room_for_bottom_status_bar() -> None:
    viewport = 1080
    height = editor_host_height(viewport)
    assert height == viewport - TOP_CHROME - BOTTOM_CHROME
    assert BOTTOM_CHROME > 0
    assert height < viewport


def test_tiny_viewport_still_gets_a_canvas() -> None:
    assert editor_host_height(50) == 120
