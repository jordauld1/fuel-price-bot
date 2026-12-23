"""Tests for the price-cycle analysis (no network, no Discord)."""

import re
from datetime import date, datetime, timedelta

import pytest

import analysis
from analysis import CycleStatus, DayStat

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


def flat_stretch(tgps, median=165.0):
    """Four cycles, then a flat day for each wholesale price given (None = missing)."""
    stats = synthetic_cycle(n_cycles=4, length=40)
    last = stats[-1].day
    return stats + [
        DayStat(last + timedelta(days=k), median, median - 7, 400, tgp) for k, tgp in enumerate(tgps, 1)
    ]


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


def test_missing_wholesale_is_not_a_hike():
    regular = analysis.find_hikes(synthetic_cycle(n_cycles=4, length=40))
    for missing in (1, 2, 3, 5):
        stats = flat_stretch([160.0] * 5 + [None] * missing)
        assert analysis.find_hikes(stats) == regular, missing


def test_real_jump_is_a_hike_without_wholesale():
    for tgps in ([None], [None, None], [None, 160.0]):  # the last: wholesale returns on the day of the jump
        stats = flat_stretch([160.0] * 5 + tgps)
        stats[-1].median += 30
        assert analysis.find_hikes(stats)[-1] == len(stats) - 1
        assert analysis.cycle_status(stats, stats[-1].day).phase == "hike"


def test_a_hike_shows_in_the_pump_price_and_in_the_margin():
    """31 Mar 2026: wholesale dropped 12c in a day, and the margin jumped with nobody raising prices."""
    regular = analysis.find_hikes(synthetic_cycle(n_cycles=4, length=40))
    for wholesale, pump, hike in ((-20, 0, False), (-20, 5, False), (20, 20, False), (-20, 20, True), (0, 20, True)):
        stats = flat_stretch([160.0] * 5 + [160.0 + wholesale])
        stats[-1].median += pump
        found = analysis.find_hikes(stats)
        assert found == regular + ([len(stats) - 1] if hike else []), (wholesale, pump)
        assert (analysis.cycle_status(stats, stats[-1].day).phase == "hike") == hike, (wholesale, pump)


def test_trend_does_not_mix_margin_and_median():
    for tgps in ([160.0, 160.0, 160.0, None, None], [160.0, None, None, 160.0, 160.0], [None] * 5):
        stats = flat_stretch(tgps)
        assert analysis.cycle_status(stats, stats[-1].day).margin_trend == 0, tgps


def test_status_low_near_trough():
    stats = synthetic_cycle(n_cycles=4, length=40)
    st = analysis.cycle_status(stats, stats[-1].day)
    # Still sliding at ~1.15c/day at the end, so it's "falling" until it flattens
    assert st.phase == "falling"
    flat = stats + [
        DayStat(stats[-1].day + timedelta(days=k), 165.0, 158.0, 400, 160.0) for k in range(1, 5)
    ]
    st = analysis.cycle_status(flat, flat[-1].day)
    assert st.phase == "low"
    assert st.typical_length == 40


def test_status_hike_right_after_restoration():
    stats = synthetic_cycle(n_cycles=3, length=40)[:81]  # one day into cycle 3
    st = analysis.cycle_status(stats, stats[-1].day)
    assert st.phase == "hike"
    assert st.days_since_hike == 0


def test_status_falling_estimates_days_to_low():
    stats = synthetic_cycle(n_cycles=3, length=40)[:100]  # 20 days into cycle 3
    st = analysis.cycle_status(stats, stats[-1].day)
    assert st.phase == "falling"
    assert st.est_low_in_days and 10 <= st.est_low_in_days <= 20


def test_reason_is_only_given_for_unclear_and_unknown():
    cycles = synthetic_cycle(n_cycles=3, length=40)
    for stats, phase in ((cycles[:81], "hike"), (cycles[:100], "falling"), (flat_stretch([160.0] * 5), "low")):
        st = analysis.cycle_status(stats, stats[-1].day)
        assert (st.phase, st.reason) == (phase, "")


def test_status_unknown_when_data_is_stale():
    stats = synthetic_cycle(n_cycles=2)
    st = analysis.cycle_status(stats, stats[-1].day + timedelta(days=10))
    assert st.phase == "unknown"


def test_gap_after_last_hike_hides_days_since():
    stats = synthetic_cycle(n_cycles=3, length=40)
    later = DayStat(stats[-1].day + timedelta(days=30), 230.0, 220.0, 400, 225.0)
    st = analysis.cycle_status(stats + [later], later.day)
    assert st.last_hike is None and st.days_since_hike is None
    # One live day after a gap: low margin alone must not trigger a buy call
    assert (st.phase, st.reason) == ("unknown", "no-trend")


def test_no_trend_is_not_treated_as_flat():
    stats = synthetic_cycle(n_cycles=4, length=40)
    # Only two recent points: margin is low but trend can't be measured
    tail = [DayStat(stats[-1].day + timedelta(days=10), 164.0, 158.0, 400, 160.0)]
    st = analysis.cycle_status(stats + tail, tail[-1].day)
    assert st.phase == "unknown" and st.margin_trend is None


def test_buy_threshold_calibrated_from_cycles():
    stats = synthetic_cycle(n_cycles=5, length=40, trough=5.0, peak=50.0)
    cal = analysis.calibrate(stats, analysis.find_hikes(stats))
    assert cal.cycles == 3  # complete cycles between the 4 detected hikes
    assert cal.trough == 5.0 and cal.swing == 45.0
    assert cal.buy_threshold == round(5.0 + analysis.BUY_SLACK * 45.0, 1)


def test_thresholds_scale_with_price_level():
    """Same cycle shape at double the price level gives the same verdicts."""
    a = synthetic_cycle(n_cycles=4, length=40, trough=5, peak=50, tgp=160)
    b = synthetic_cycle(n_cycles=4, length=40, trough=10, peak=100, tgp=320)
    assert analysis.find_hikes(a) == analysis.find_hikes(b)
    ca = analysis.calibrate(a, analysis.find_hikes(a))
    cb = analysis.calibrate(b, analysis.find_hikes(b))
    assert cb.buy_threshold == 2 * ca.buy_threshold


def test_calibration_falls_back_to_share_of_wholesale():
    stats = synthetic_cycle(n_cycles=1, length=40, tgp=200.0)
    cal = analysis.calibrate(stats, analysis.find_hikes(stats))
    assert cal.cycles == 0
    assert cal.trough == analysis.FALLBACK_TROUGH_PCT * 200.0


def test_volatile_wholesale_is_unclear():
    stats = synthetic_cycle(n_cycles=4, length=40)
    last = stats[-1].day
    tgp = {last - timedelta(days=k): 160.0 + 2.0 * (14 - k) for k in range(15)}  # +28c in 2 weeks
    st = analysis.cycle_status(stats, last, tgp_history=tgp)
    assert (st.phase, st.reason) == ("unclear", "volatile")


def test_normal_wholesale_noise_is_not_volatile():
    stats = synthetic_cycle(n_cycles=4, length=40)
    last = stats[-1].day
    tgp = {last - timedelta(days=k): 160.0 + (3.0 if k % 2 else 0.0) for k in range(15)}
    st = analysis.cycle_status(stats, last, tgp_history=tgp)
    assert st.phase != "unclear"


def test_long_stretch_without_hike_is_suspended_even_across_gap():
    stats = synthetic_cycle(n_cycles=4, length=40)
    # 80 more observed days with no restoration, then a gap, then today
    quiet = [DayStat(stats[-1].day + timedelta(days=k), 166.0, 160.0, 400, 160.0) for k in range(1, 81)]
    today = quiet[-1].day + timedelta(days=30)
    live = [DayStat(today - timedelta(days=k), 166.0, 160.0, 400, 160.0) for k in (2, 1, 0)]
    st = analysis.cycle_status(stats + quiet + live, today)
    assert (st.phase, st.reason) == ("unclear", "suspended")
    assert st.days_without_hike >= 80


def quiet_days(n, first=START):
    return [DayStat(first + timedelta(days=k), 166.0, 160.0, 400, 160.0) for k in range(n)]


def quiet_since_hike(days):
    """One restoration, then `days` flat days."""
    return [DayStat(START - timedelta(days=1), 120.0, 112.0, 400, 160.0)] + quiet_days(days + 1)


def test_suspended_without_two_hikes_in_the_data():
    """Old restorations drop out of the 400-day window; the verdict must not flip to "low"."""
    for stats, days in ((quiet_days(400), 399), (quiet_since_hike(300), 300)):
        st = analysis.cycle_status(stats, stats[-1].day)
        assert (st.phase, st.reason) == ("unclear", "suspended")
        assert st.days_without_hike == days
        assert st.typical_length is None  # shown to users, so never the fallback


def test_suspended_says_plus_only_when_the_count_is_not_exact():
    for stats, text in ((quiet_since_hike(300), "jump for 300 days"), (quiet_days(400), "jump for 399+ days")):
        assert text in analysis.cycle_status(stats, stats[-1].day).advice()


def no_cycle(reason, **status):
    """A day with no regular cycle: median 192.9, wholesale 187.3, cheapest 10% at 184.9."""
    tgp = None if reason == "no-wholesale" else 187.3
    latest = DayStat(START, 192.9, 184.9, 400, tgp, status.pop("tgp_day", START))
    defaults = {"days_without_hike": 126, "wholesale_range": 20.0, "wholesale_change": 18.0}
    return CycleStatus("unclear", reason, latest=latest, **defaults | status)


NO_CYCLE = [(r, o) for r in ("suspended", "volatile") for o in (None, "easing", "rising")] + [("no-wholesale", None)]


@pytest.mark.parametrize("reason, outlook", NO_CYCLE)
def test_no_cycle_advice(reason, outlook):
    says = {
        None: "Buy as needed", "easing": "top up only what you need", "rising": "Filling up now is reasonable",
    }[outlook]
    st = no_cycle(reason, outlook=outlook)
    text = st.advice()
    gap = "" if reason == "no-wholesale" else " (5.6¢ over wholesale)"
    assert f"192.9¢{gap}, and the cheapest 10% of stations are at or below 184.9¢, 8¢ under that." in text
    assert says in text and ("Buy as needed" in text) == (outlook is None)
    assert ("where you buy matters more" in text) == (reason == "suspended" and outlook is None)
    # An early sign of a hike comes with its own call, which must be the only one.
    st.early_warning = True
    assert says not in st.advice() and st.advice() in text


@pytest.mark.parametrize("wholesale, text", [
    ([160, 170, 180], "Wholesale has risen 20¢"), ([180, 170, 160], "Wholesale has fallen 20¢"),
    ([160, 180, 170], "Wholesale has risen 10¢"), ([160, 180, 169], "Wholesale has swung by 20¢"),
    ([170, 150, 170], "Wholesale has swung by 20¢"),
])
def test_volatile_says_which_way_wholesale_went(wholesale, text):
    stats = synthetic_cycle(n_cycles=4, length=40)
    last = stats[-1].day
    tgp = {last - timedelta(days=7 * k): float(v) for k, v in enumerate(reversed(wholesale))}
    st = analysis.cycle_status(stats, last, tgp_history=tgp | {last - timedelta(days=15): 300.0})
    assert st.reason == "volatile" and text in st.advice()


def test_median_can_be_under_wholesale():
    stats = quiet_days(200)
    stats[-1].median = 152.3
    assert "The median is 152.3¢ (7.7¢ under wholesale)" in analysis.cycle_status(stats, stats[-1].day).advice()


@pytest.mark.parametrize("phase, reason", [
    ("hike", ""), ("low", ""), ("falling", ""), ("unclear", "suspended"), ("unclear", "volatile"),
    ("unknown", "no-trend"),
])
def test_margin_reads_well_on_both_sides_of_wholesale(phase, reason):
    st = CycleStatus(phase, reason, days_without_hike=126, wholesale_range=20.0, wholesale_change=18.0)
    for tgp, text in ((187.3, "5.6¢ over wholesale"), (192.9, "0.0¢ over wholesale"), (201.9, "9.0¢ under wholesale")):
        st.latest = DayStat(START, 192.9, 184.9, 400, tgp, START)
        assert text in st.advice() and "-9.0" not in st.advice() and "only 9.0" not in st.advice()


def test_advice_is_short_in_every_phase():
    stale = START - timedelta(days=6)
    cases = [
        no_cycle(reason, outlook=outlook, early_warning=early, hike_share=0.09, tgp_day=stale)
        for reason, outlook in NO_CYCLE for early in (False, True)
    ]
    for st in cases:
        assert len(re.findall(r"[.!?](?= |$)", st.advice())) <= 4, st.advice()
    latest = cases[0].latest
    cases += [
        CycleStatus(phase, reason, latest=latest, hike_share=0.12, early_warning=early, margin_trend=-1.2,
                    typical_length=40, days_since_hike=days, est_low_in_days=12)
        for phase, reason in (("hike", ""), ("low", ""), ("falling", ""), ("unknown", "no-trend"))
        for early in (False, True) for days in (30, 50)
    ]
    for st in [*cases, CycleStatus("unknown", "no-data")]:
        assert st.advice() and len(st.advice()) < 600 and len(st.early_note) < 200


def test_low_says_when_a_restoration_is_overdue():
    on_time = synthetic_cycle(n_cycles=4, length=40)
    for s in on_time[-5:]:  # flat at the bottom on day 39 of a 40-day cycle
        s.median = 165.0
    overdue = flat_stretch([160.0] * 5)
    for stats, text in (
        (on_time, "usually follows within days"),
        (overdue, "overdue: a typical cycle is ~40 days and this is day 44"),
    ):
        st = analysis.cycle_status(stats, stats[-1].day)
        assert st.phase == "low" and text in st.advice()


def test_one_recent_hike_is_not_suspended():
    stats = quiet_since_hike(30)
    st = analysis.cycle_status(stats, stats[-1].day)
    assert st.days_since_hike == 30 and st.phase == "low"


def test_quiet_stretch_without_hikes_ends_at_a_gap():
    stats = quiet_days(50) + quiet_days(3, first=START + timedelta(days=80))
    st = analysis.cycle_status(stats, stats[-1].day)
    assert st.days_without_hike == 49 and st.days_since_hike is None
    assert st.phase == "low"  # 49 days isn't long enough to call it


def test_quiet_stretch_after_a_gap_counts():
    """20 quiet days, a 30-day hole, 300 quiet days: with and without a restoration before them."""
    after_hole = quiet_days(300, first=START + timedelta(days=50))
    for before in (quiet_days(20), quiet_since_hike(19)):
        stats = before + after_hole
        st = analysis.cycle_status(stats, stats[-1].day)
        assert (st.phase, st.reason) == ("unclear", "suspended")
        assert "for 299+ days" in st.advice()
        assert st.last_hike is None and st.days_since_hike is None


def test_suspended_wins_over_volatile():
    stats = flat_stretch([160.0] * 80)
    last = stats[-1].day
    tgp = {last - timedelta(days=k): 160.0 + 2.0 * (14 - k) for k in range(15)}
    st = analysis.cycle_status(stats, last, tgp_history=tgp)
    assert st.wholesale_range > analysis.VOLATILITY_RATIO * st.calibration.swing
    assert (st.phase, st.reason) == ("unclear", "suspended")


def test_missing_wholesale_is_unclear():
    for missing in (1, 2, 3, 5):
        stats = flat_stretch([160.0] * 5 + [None] * missing)
        st = analysis.cycle_status(stats, stats[-1].day)
        assert (st.phase, st.reason) == ("unclear", "no-wholesale"), missing
        assert "wholesale price hasn't updated" in st.advice() and "165.0" in st.advice()


def test_stale_wholesale_is_flagged():
    stats = synthetic_cycle(n_cycles=4, length=40)
    analysis.attach_tgp(stats[-1:], {stats[-1].day - timedelta(days=6): 160.0})
    st = analysis.cycle_status(stats, stats[-1].day)
    assert st.tgp_stale and "as of" in st.advice()


def test_hike_in_progress_counts_jumped_stations():
    now = datetime(2025, 3, 2, 12, 0)
    changes = []
    for s in range(10):
        changes.append((s, "2025-02-20 08:00", 170.0))
        if s < 4:
            changes.append((s, "2025-03-02 07:00", 215.0))
    share, n, up = analysis.hike_in_progress(changes, now)
    assert n == 10 and share == 0.4 and up == [0, 1, 2, 3]


@pytest.mark.parametrize("share, phase, early", [
    (0.0, "falling", False), (0.04, "falling", False), (0.05, "falling", True), (0.09, "falling", True),
    (0.10, "hike", False),
])
def test_early_warning_is_between_5_and_10_percent(share, phase, early):
    stats = synthetic_cycle(n_cycles=3, length=40)[:100]
    st = analysis.cycle_status(stats, stats[-1].day, hike_share=share)
    assert (st.phase, st.early_warning) == (phase, early)


def test_early_warning_comes_in_every_phase_but_hike():
    unsettled = [160.0] * 5 + [170.0, 180.0]
    for stats, phase, reason in (
        (flat_stretch([160.0] * 5), "low", ""),
        (quiet_days(400), "unclear", "suspended"),
        (flat_stretch(unsettled), "unclear", "volatile"),
        (flat_stretch([160.0] * 5 + [None]), "unclear", "no-wholesale"),
        (quiet_days(20) + quiet_days(1, first=START + timedelta(days=40)), "unknown", "no-trend"),
    ):
        st = analysis.cycle_status(stats, stats[-1].day, hike_share=0.07)
        assert (st.phase, st.reason, st.early_warning) == (phase, reason, True)


def test_no_early_warning_within_10_days_after_a_hike():
    stats = synthetic_cycle(n_cycles=3, length=40)
    hike = 80
    early = [analysis.cycle_status(stats[:hike + n + 1], stats[hike + n].day, hike_share=0.07).early_warning
             for n in range(13)]
    assert early == [False] * 10 + [True] * 3


def ranked_margin(lower, higher):
    """A day whose margin is above `lower` of the days before it and below `higher` of them."""
    margins = [5.0] * lower + [20.0] * higher + [10.0]
    return [DayStat(START + timedelta(days=k), 160.0 + m, 155.0 + m, 400, 160.0) for k, m in enumerate(margins)]


@pytest.mark.parametrize("lower, higher, outlook", [
    (72, 18, "easing"), (71, 19, None), (45, 45, None), (19, 71, None), (18, 72, "rising"),
    (48, 12, "easing"), (12, 48, "rising"),  # 60 days
    (59, 0, None), (0, 59, None),  # 59 days
])
def test_outlook_ranks_the_margin_among_the_last_90_days(lower, higher, outlook):
    stats = ranked_margin(lower, higher)
    assert analysis.price_outlook(stats) == outlook
    # Days further back don't count.
    older = [DayStat(START - timedelta(days=k), 170.0 + k, 160.0, 400, 160.0) for k in range(20, 0, -1)]
    if lower + higher == 90:
        assert analysis.price_outlook(older + stats) == outlook
    stats[-1].tgp = None
    assert analysis.price_outlook(stats) is None


def test_outlook_is_only_given_when_there_is_no_cycle():
    low = flat_stretch([160.0] * 5)
    assert analysis.price_outlook(low) == "rising"
    assert analysis.cycle_status(low, low[-1].day).outlook is None
    quiet = quiet_days(200)
    quiet[-1].median += 5
    st = analysis.cycle_status(quiet, quiet[-1].day)
    assert (st.phase, st.outlook) == ("unclear", "easing")


def test_gap_after_a_hike_does_not_let_an_early_warning_through():
    stats = synthetic_cycle(n_cycles=3, length=40)[:89]
    del stats[82:87]  # hike on day 80, nothing on days 82-86
    st = analysis.cycle_status(stats, stats[-1].day, hike_share=0.07)
    assert st.days_since_hike is None and not st.early_warning
