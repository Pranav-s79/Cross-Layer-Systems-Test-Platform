"""The shared style: contrast by calculation, and parts that never rely on color or on an inline style."""

from __future__ import annotations

import re

import pytest

from crosslayer.core.artifacts import web

TEXT = {  # every text color with every background it is used on
    "ink": ("page", "surface", "sunken", "good-bg", "bad-bg", "warn-bg", "err-bg"),
    "soft": ("page", "surface", "sunken", "good-bg", "bad-bg", "warn-bg", "err-bg"),
    "link": ("page", "surface", "sunken", "good-bg", "bad-bg", "warn-bg", "err-bg"),
    "good": ("surface", "good-bg"), "bad": ("page", "surface", "bad-bg"), "warn": ("surface", "warn-bg"), "err": ("surface", "err-bg"),
    "surface": ("link", "ink"),  # text on a button and on a pressed filter
}
MARKS = {"edge": ("surface", "sunken"), "m-pass": ("surface",), "m-fail": ("surface",), "m-error": ("surface",), "m-inconclusive": ("surface",),
         "d3": ("surface", "sunken")}  # field borders, arrows and bars


def contrast(a: str, b: str) -> float:
    """WCAG 2 contrast ratio of two #rrggbb colors."""
    def luminance(color: str) -> float:
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("colors", [web.LIGHT, web.DARK], ids=["light", "dark"])
def test_text_has_4_5_to_1_and_marks_3_to_1(colors):
    assert contrast("#000000", "#ffffff") == pytest.approx(21)
    low = [(fg, bg, round(contrast(colors[fg], colors[bg]), 2)) for need, pairs in ((4.5, TEXT), (3.0, MARKS))
           for fg, bgs in pairs.items() for bg in bgs if contrast(colors[fg], colors[bg]) < need]
    assert low == []


def test_every_color_the_sheet_uses_is_defined_in_both_schemes():
    used = set(re.findall(r"var\(--([\w-]+)", web.CSS)) - {"tone", "tint", "mono"}
    assert used <= set(web.LIGHT) and set(web.LIGHT) == set(web.DARK)


def test_a_verdict_is_always_a_word_and_an_unknown_one_is_not_dropped():
    assert "Fail" in web.badge("fail") and "<b>" not in web.badge("<b>") and "&lt;b&gt;" in web.badge("<b>")
    assert re.sub(r"<[^>]+>", " ", web.strip(["pass", "fail"])).split() == ["✓", "pass", "✕", "fail"]


def test_a_table_is_a_named_group_with_row_and_group_headers():
    page = web.table("Runs", ("Run", "#Events"), ["Team <a>".replace("<", "&lt;"), ("r1", "5")], "None.", )
    assert 'role="group" aria-label="Runs" tabindex="0"' in page and "<tbody></tbody>" not in page
    assert '<th scope="rowgroup" colspan="2">Team &lt;a></th>' in page and '<th scope="row">r1</th><td class="num">5</td>' in page
    assert web.table("Runs", ("Run",), [], "None.") == '<p class="empty">None.</p>'


def test_bars_cover_the_whole_and_no_part_needs_an_inline_style():
    bar = web.segments({"pass": 1, "fail": 3, "error": 0})
    assert [float(w) for w in re.findall(r'width="([\d.]+)%"', bar)] == [25.0, 75.0]
    everything = bar + web.meter(2) + web.legend({"pass": "ok"}) + web.document("t", "", script="1")
    assert "style=" not in everything and 'width="100.0%"' in web.meter(2)
