"""Click accuracy on any app (2026-11-29): raw points snap to the numbered control they aim at, and a control is
clicked where a hit test finds it (not under a sticky bar or pop-up, not on its hidden half)."""

from __future__ import annotations

import pytest

from app import uia
from app.capture import Frame
from app.tools import screen

E = uia.Element


class _Img:
    size = (1000, 800)


def frame():
    return Frame(_Img(), (1000, 800), (1000, 800), (0, 0))


def test_hit_point_is_the_centre_when_nothing_covers_it():
    el = E(1, "Save", "Button", (100, 100, 200, 140))
    x, y, note = screen.hit_point(el, at=lambda x, y: el)
    assert (x, y, note) == (150, 120, "")


def test_hit_point_moves_off_a_sticky_bar():
    el = E(1, "Like", "Button", (100, 100, 200, 200))
    bar = E(0, "Header", "Group", (0, 0, 1000, 160))  # covers the top 60 px of the button, centre included

    def at(x, y):
        return bar if y < 160 else el

    x, y, note = screen.hit_point(el, at=at)
    assert y >= 160 and "covered" in note


def test_fully_covered_control_is_refused():
    el = E(1, "Like", "Button", (100, 100, 200, 200))
    popup = E(0, "Cookie banner", "Pane", (50, 50, 400, 400))

    with pytest.raises(screen.OffScreen) as e:
        screen.hit_point(el, at=lambda x, y: E(0, "Cookie banner", "Menu", (50, 50, 400, 400)))
    assert "Cookie banner" in str(e.value)
    # A plain container around the control (an app answering with the row) still counts as reaching it.
    assert screen.hit_point(el, at=lambda x, y: popup)[:2] == (150, 150)


def test_a_child_of_the_control_counts():
    link = E(1, "Read more", "Hyperlink", (100, 100, 300, 140))
    text = E(0, "Read more", "Text", (110, 105, 200, 135))
    assert screen.hit_point(link, at=lambda x, y: text)[:2] == (200, 120)


def test_half_below_the_window_is_clicked_on_the_visible_half():
    el = E(1, "Post", "Button", (100, 700, 300, 900))
    x, y, _ = screen.hit_point(el, view=(0, 0, 1000, 800), at=lambda x, y: el)
    assert 700 <= y < 800


def test_without_a_hit_test_the_centre_is_kept():
    el = E(1, "Save", "Button", (100, 100, 200, 140))
    assert screen.hit_point(el, at=lambda x, y: None) == (150, 120, "")


def test_text_read_from_pixels_keeps_its_exact_centre():
    el = E(5, "Submit", "SeenText", (100, 100, 200, 140))
    assert screen.hit_point(el, at=lambda x, y: pytest.fail("no hit test for pixel text"))[:2] == (150, 120)
