"""Tests for the price charts."""

import math
from datetime import date, timedelta

import pytest

import charts
from analysis import DayStat

START = date(2026, 10, 1)


def day(n, tgp=187.0):
    median = 190.0 + n % 40
    return DayStat(START + timedelta(days=n), median, median - 8, 400, tgp)


NORMAL = [day(n) for n in range(90)]
GAPPY = [day(n) for n in range(90) if not 30 <= n < 60]


@pytest.mark.parametrize("stats", [
    NORMAL,
    GAPPY,
    [day(n, tgp=None) for n in range(90)],
    [day(n, tgp=None if n > 80 else 187.0) for n in range(90)],  # wholesale stops partway
    [day(n) for n in range(400)],
    NORMAL[:1],
], ids=["normal", "gappy", "no wholesale", "wholesale stops", "long", "one day"])
@pytest.mark.parametrize("options", [{}, {"buy_margin": 9.0, "hike_days": [START]}], ids=["plain", "cycle"])
def test_render_gives_a_png(stats, options):
    png = charts.render(stats, title="Unleaded", **options).read()
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and png.endswith(b"IEND\xaeB`\x82")
    assert len(png) > 5000 and charts.plt.get_fignums() == []  # and doesn't keep the figure in memory


def test_wholesale_and_the_buy_zone_are_drawn_when_known():
    no_wholesale = [day(n, tgp=None) for n in range(90)]
    images = [
        charts.render(stats, title="Unleaded", buy_margin=buy).read()
        for stats, buy in ((no_wholesale, None), (no_wholesale, 9.0), (NORMAL, None), (NORMAL, 9.0))
    ]
    assert images[0] == images[1] and len(set(images)) == 3


def test_lines_break_at_a_gap():
    x, y = charts._with_gaps(GAPPY, "median")
    assert [d for d, v in zip(x, y) if math.isnan(v)] == [START + timedelta(days=30)]
    x, y = charts._with_gaps(NORMAL, "median")
    assert x == [s.day for s in NORMAL] and y == [s.median for s in NORMAL]
