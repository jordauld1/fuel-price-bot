"""Tests for the SQLite store (temporary database)."""

from datetime import datetime, timedelta

import pytest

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
