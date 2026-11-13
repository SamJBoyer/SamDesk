"""Font-bind policy used when zooming hosted nodes."""

from samdesk_canvas.board.fonts import skips_font_bind


def test_draw_and_plot_items_are_skipped() -> None:
    assert skips_font_bind("mvAppItemType::mvDrawlist")
    assert skips_font_bind("mvAppItemType::mvDrawRect")
    assert skips_font_bind("mvAppItemType::mvDrawCircle")
    assert skips_font_bind("mvAppItemType::mvPlot")
    assert skips_font_bind("mvAppItemType::mvPlotAxis")
    assert skips_font_bind("mvAppItemType::mvLineSeries")
    assert skips_font_bind("mvAppItemType::mvTheme")


def test_text_widgets_are_not_skipped() -> None:
    assert not skips_font_bind("mvAppItemType::mvText")
    assert not skips_font_bind("mvAppItemType::mvNode")
    assert not skips_font_bind("mvAppItemType::mvNodeAttribute")
    assert not skips_font_bind("mvAppItemType::mvGroup")
    assert not skips_font_bind("mvAppItemType::mvCombo")
    assert not skips_font_bind("mvAppItemType::mvSliderFloat")
