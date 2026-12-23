"""Tests for the SQLite store (temporary database)."""

from datetime import datetime, timedelta

import pytest

import analysis
import store

pytestmark = pytest.mark.usefixtures("db")

START = datetime(2026, 10, 7, 21, 30)


def test_observing_run_starts_continues_and_restarts_after_a_gap():
    assert store.observing_since() is None
    now = START
    for _ in range(60):  # 30 hours of snapshots
        store.note_snapshot(now)
        assert store.observing_since() == START
        now += timedelta(minutes=30)

    last = now - timedelta(minutes=30)
    store.note_snapshot(last + timedelta(hours=12))  # a short outage doesn't break the run
    assert store.observing_since() == START

    back = last + timedelta(hours=12 + 13)
    store.note_snapshot(back)
    assert store.observing_since() == back


def row(days, cents, site=1, fuel=2):
    """A price row `days` after START."""
    return site, fuel, (START + timedelta(days=days)).strftime(store.TS_FORMAT), cents


def stored():
    with store.connect() as c:
        return c.execute("SELECT site_id, fuel_id, ts, cents FROM price_changes ORDER BY 1, 2, 3").fetchall()


A_MINUTE = 1 / 24 / 60


def test_repeated_price_is_stored_once_a_week():
    for days, added in ((0, 1), (0, 0), (1, 0), (7 - A_MINUTE, 0), (7, 1), (8, 0), (13, 0), (14, 1)):
        assert store.add_changes([row(days, 189.9)], "api") == added, days
    assert stored() == [row(0, 189.9), row(7, 189.9), row(14, 189.9)]


def test_every_change_is_stored():
    """Also from A to B and back to A, in one call and in any order."""
    rows = [row(0, 189.9), row(1, 179.9), row(2, 189.9)]
    assert store.add_changes(rows[::-1] + [row(1.5, 179.9)], "api") == 3
    assert stored() == rows


def test_only_the_same_station_and_fuel_can_repeat_a_price():
    rows = [row(0, 189.9), row(1, 189.9, fuel=12), row(2, 189.9, site=2)]
    assert store.add_changes(rows, "api") == 3


def test_csv_rows_are_all_stored_and_can_be_repeated():
    assert store.add_changes([row(0, 189.9), row(1, 189.9)], "csv") == 2
    assert store.add_changes([row(2, 189.9), row(9, 179.9)], "api") == 1
    assert stored() == [row(0, 189.9), row(1, 189.9), row(9, 179.9)]


def test_a_price_that_never_changes_still_counts():
    for day in range(201):
        store.add_changes([row(day, 189.9, site=s) for s in range(30)], "api")
    assert len(stored()) == 30 * 29  # once a week
    days = [START.date() + timedelta(days=d) for d in range(201)]
    stats = analysis.daily_stats(store.load_changes(2, START), days, set(days))
    assert [s.n for s in stats] == [30] * 201
