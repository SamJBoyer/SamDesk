"""StickyNote text fitting and parameters."""

from __future__ import annotations

from sticky_note_text import fit_text

NOTE = 160.0


def test_empty_text_uses_max_font() -> None:
    size, lines = fit_text("", NOTE, NOTE)
    assert lines == []
    assert size > 0


def test_note_text_shrinks_until_it_fits_inside_the_square() -> None:
    long = "remember this " * 30
    long_size, long_lines = fit_text(long, NOTE, NOTE)
    short_size, _ = fit_text("hi", NOTE, NOTE)
    assert long_size < short_size
    assert len(long_lines) * long_size * 1.15 <= NOTE


def test_text_too_long_even_at_the_smallest_size_is_clipped() -> None:
    wall = "x" * 800
    size, lines = fit_text(wall, NOTE, NOTE)
    assert len(lines) * size * 1.15 <= NOTE


def test_wrap_preserves_paragraph_breaks() -> None:
    _, lines = fit_text("one line\n\ntwo words", NOTE, NOTE)
    assert "" in lines