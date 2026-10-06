"""Tests for the price-cycle analysis (no network, no Discord)."""

import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

import analysis  # noqa: E402
from analysis import DayStat  # noqa: E402

START = date(2025, 1, 1)


def synthetic_cycle(n_cycles=4, length=40, trough=5.0, peak=50.0, tgp=160.0):
    """Margins that jump to `peak` then slide linearly to `trough`."""
    stats = []
    for c in range(n_cycles):
        for i in range(length):
            d = START + timedelta(days=c * length + i)
            margin = peak - (peak - trough) * i / (length - 1)
            stats.append(DayStat(d, round(tgp + margin, 1), round(tgp + margin - 8, 1), 400, tgp))
    return stats


def test_daily_stats_forward_fills_and_skips_uncovered_days():
    changes = [(s, "2025-01-01 08:00", 180.0 + s) for s in range(30)]
    changes += [(s, "2025-01-03 09:00", 150.0) for s in range(4)]
    days = [date(2025, 1, d) for d in (1, 2, 3, 4)]
    covered = {date(2025, 1, 1), date(2025, 1, 3), date(2025, 1, 4)}
    out = analysis.daily_stats(changes, days, covered)
    assert [s.day for s in out] == [date(2025, 1, 1), date(2025, 1, 3), date(2025, 1, 4)]
    assert out[0].n == 30
    # four sites dropped to 150 on the 3rd; still in effect on the 4th
    assert out[0].p10 == 183.0 and out[2].p10 == 150.0


def test_daily_stats_drops_stale_prices():
    changes = [(s, "2025-01-01 08:00", 180.0) for s in range(25)]
    days = [date(2025, 1, 1), date(2025, 4, 1)]
    out = analysis.daily_stats(changes, days, set(days), stale_days=60)
    assert [s.day for s in out] == [date(2025, 1, 1)]


def test_attach_tgp_carries_over_weekends_only():
    stats = [DayStat(date(2025, 1, d), 200, 190, 100) for d in (3, 4, 5, 6, 20)]
    analysis.attach_tgp(stats, {date(2025, 1, 3): 180.0, date(2025, 1, 6): 181.0}, carry_days=7)
    assert [s.tgp for s in stats] == [180.0, 180.0, 180.0, 181.0, None]


def test_find_hikes_on_regular_cycle():
    stats = synthetic_cycle(n_cycles=4, length=40)
    hikes = analysis.find_hikes(stats)
    assert [stats[i].day for i in hikes] == [START + timedelta(days=40 * k) for k in (1, 2, 3)]


def test_find_hikes_ignores_jump_across_gap():
    stats = synthetic_cycle(n_cycles=1, length=40)
    after_gap = DayStat(stats[-1].day + timedelta(days=30), 260.0, 250.0, 400, 160.0)
    assert analysis.find_hikes(stats + [after_gap]) == []


def test_status_low_near_trough():
    stats = synthetic_cycle(n_cycles=4, length=40)
    st = analysis.cycle_status(stats, stats[-1].day, buy_margin=10)
    # Still sliding at ~1.15c/day at the end, so it's "falling" until it flattens
    assert st.phase == "falling"
    flat = stats + [
        DayStat(stats[-1].day + timedelta(days=k), 165.0, 158.0, 400, 160.0) for k in range(1, 5)
    ]
    st = analysis.cycle_status(flat, flat[-1].day, buy_margin=10)
    assert st.phase == "low"
    assert st.typical_length == 40


def test_status_hike_right_after_restoration():
    stats = synthetic_cycle(n_cycles=3, length=40)[:81]  # one day into cycle 3
    st = analysis.cycle_status(stats, stats[-1].day)
    assert st.phase == "hike"
    assert st.days_since_hike == 0


def test_status_falling_estimates_days_to_low():
    stats = synthetic_cycle(n_cycles=3, length=40)[:100]  # 20 days into cycle 3
    st = analysis.cycle_status(stats, stats[-1].day, buy_margin=10)
    assert st.phase == "falling"
    assert st.est_low_in_days and 10 <= st.est_low_in_days <= 20


def test_status_unknown_when_data_is_stale():
    stats = synthetic_cycle(n_cycles=2)
    st = analysis.cycle_status(stats, stats[-1].day + timedelta(days=10))
    assert st.phase == "unknown"


def test_gap_after_last_hike_hides_days_since():
    stats = synthetic_cycle(n_cycles=3, length=40)
    later = DayStat(stats[-1].day + timedelta(days=30), 230.0, 220.0, 400, 225.0)
    st = analysis.cycle_status(stats + [later], later.day)
    assert st.last_hike is None and st.days_since_hike is None
    assert st.phase == "low"


def test_hike_in_progress_counts_jumped_stations():
    now = datetime(2025, 3, 2, 12, 0)
    changes = []
    for s in range(10):
        changes.append((s, "2025-02-20 08:00", 170.0))
        if s < 4:
            changes.append((s, "2025-03-02 07:00", 215.0))
    share, n = analysis.hike_in_progress(changes, now)
    assert n == 10 and share == 0.4
