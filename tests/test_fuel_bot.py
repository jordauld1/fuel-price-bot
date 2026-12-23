"""Tests for the bot's own logic (no network, no Discord)."""

import asyncio
from datetime import datetime, timedelta

import pytest

import fuel_bot
import store

pytestmark = pytest.mark.usefixtures("db")

SITES = range(1, 31)
NOW = datetime(2026, 10, 8, 0, 30)


@pytest.fixture
def clock(monkeypatch):
    """Stops the bot's clock at NOW; returns a function that moves it."""
    class Clock(datetime):
        current = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.current.replace(tzinfo=tz)

    monkeypatch.setattr(fuel_bot, "datetime", Clock)
    return lambda t: setattr(Clock, "current", t)


def snapshot(cents, changed):
    """Store a live snapshot with every station at `cents` since `changed` (Brisbane local)."""
    utc = (changed - timedelta(hours=10)).isoformat()
    prices = [
        {"SiteId": s, "FuelId": 2, "Price": cents * 10, "TransactionDateUtc": utc} for s in SITES
    ]
    asyncio.run(fuel_bot.record_snapshot([], prices))


def month_old_history(cents):
    """30 days of history ending a month before NOW, and wholesale up to date."""
    days = [NOW.date() - timedelta(days=k) for k in range(60, 30, -1)]
    store.add_changes([(s, 2, f"{days[0]} 08:00", cents) for s in SITES], "csv")
    store.mark_coverage(days, "csv")
    store.upsert_tgp([((NOW.date() - timedelta(days=k)).isoformat(), "ULP", 190.0) for k in range(61)])


def test_first_night_after_a_gap_is_not_a_hike(clock):
    """7 Oct 2026: current prices against month-old ones looked like a jump in 24h."""
    month_old_history(200.0)
    clock(NOW - timedelta(hours=2))  # one late snapshot marks all of yesterday as covered
    snapshot(240.0, changed=NOW - timedelta(hours=5))
    clock(NOW)
    status, _ = fuel_bot.build_cycle(2)
    assert status.hike_share == 0 and status.phase != "hike"


def test_24h_share_counts_once_watching_for_24h(clock):
    month_old_history(200.0)
    start = NOW - timedelta(hours=24)
    for hours in range(24):
        clock(start + timedelta(hours=hours))
        snapshot(200.0, changed=start - timedelta(days=2))
    snapshot(240.0, changed=NOW - timedelta(hours=1))

    clock(NOW - timedelta(minutes=30))
    assert fuel_bot.build_cycle(2)[0].hike_share == 0
    clock(NOW)
    status, _ = fuel_bot.build_cycle(2)
    assert status.hike_share == 1 and status.phase == "hike"


def test_site_refresh_is_not_a_snapshot():
    asyncio.run(fuel_bot.record_snapshot([{"S": 1, "N": "Somewhere"}], []))
    assert store.observing_since() is None
