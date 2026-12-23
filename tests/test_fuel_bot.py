"""Tests for the bot's own logic (no network, no Discord)."""

import asyncio
import io
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import fuel_bot
import store
from analysis import CycleStatus, DayStat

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


def fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock())
    )


@pytest.mark.parametrize("quiet_days, phase", [(30, "low"), (100, "unclear")])
def test_buy_zone_is_shown_only_when_there_is_a_cycle(clock, monkeypatch, quiet_days, phase):
    days = [NOW.date() - timedelta(days=k) for k in range(quiet_days)]
    store.add_changes([(s, 2, f"{d} 00:10", 192.0) for s in SITES for d in days], "csv")
    store.mark_coverage(days, "csv")
    store.upsert_tgp([(d.isoformat(), "ULP", 190.0) for d in days])
    assert fuel_bot.build_cycle(2)[0].phase == phase

    zones = []

    def render(stats, *, buy_margin=None, **kwargs):
        zones.append(buy_margin)
        return io.BytesIO(b"png")

    monkeypatch.setattr(fuel_bot.charts, "render", render)
    cycle, chart = fake_interaction(), fake_interaction()
    asyncio.run(fuel_bot.fuel_cycle_command.callback(cycle))
    asyncio.run(fuel_bot.fuel_chart_command.callback(chart))
    footer = cycle.followup.send.call_args.kwargs["embed"].footer.text
    assert len(zones) == 2
    if phase == "low":
        assert None not in zones and "buy zone" in footer
    else:
        assert zones == [None, None] and "buy zone" not in footer


def test_fuel_cycle_answers_before_there_is_any_history():
    interaction = fake_interaction()
    asyncio.run(fuel_bot.fuel_cycle_command.callback(interaction))
    assert interaction.followup.send.call_args.kwargs["embed"].title == "❔ Not enough recent data yet"


@pytest.mark.parametrize("reason, alerts", [("no-wholesale", 1), ("suspended", 2), ("volatile", 2)])
def test_low_is_announced_again_only_after_a_disrupted_cycle(monkeypatch, reason, alerts):
    channel = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr(fuel_bot, "CYCLE_ALERTS", True)
    monkeypatch.setattr(fuel_bot, "DAILY_CHANNEL_ID", 1)
    monkeypatch.setattr(fuel_bot.bot, "get_channel", lambda channel_id: channel)

    def check(phase, reason=""):
        status = CycleStatus(phase, reason, latest=DayStat(NOW.date(), 192.0, 185.0, 400, 187.5))
        monkeypatch.setattr(fuel_bot, "build_cycle", lambda fuel_id: (status, None))
        asyncio.run(fuel_bot.maybe_send_cycle_alert([], []))

    check("low")
    check("low")
    assert channel.send.await_count == 1
    check("unclear", reason)
    assert channel.send.await_count == 1
    check("low")
    assert channel.send.await_count == alerts
