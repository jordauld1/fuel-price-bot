"""
Price-cycle analysis. Pure functions: no I/O, no Discord, easy to test.

Brisbane unleaded runs a retail price cycle: a sharp "restoration" of roughly
40-50 c/L over a day or two, then a slow slide over ~5-6 weeks back toward
wholesale, then another restoration. Diesel generally doesn't cycle.

Raw prices make a poor yardstick for "is this the bottom?" because the whole
cycle moves with wholesale costs (they ranged over ~100c/L in 2026). So it is
measured on the *margin*: the median street price minus the Brisbane terminal
gate price (TGP), the wholesale price published daily by AIP.

No threshold here is a fixed number of cents. Each is either a share of the
price level or calibrated from the cycles in the data itself (typical trough
margin, typical peak-to-trough swing), so the rules keep working as prices
inflate or the market changes shape.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

# A jump of at least this share of the price level, within LOOKBACK days and in
# both the median and the margin, is a restoration. (The nine from May 2025 to
# Dec 2026 were at least 8% within those days. All but the last, a small one,
# came to 22-37% in the end.)
HIKE_JUMP_PCT = 0.06
HIKE_LOOKBACK_DAYS = 3
# After a hike, skip this many days before looking for the next one.
HIKE_REFRACTORY_DAYS = 10
# This share of stations jumping in 24 hours is an early sign of a hike, which
# takes six to nine days to spread from 10% to 50% of them. The alerts replayed
# from May 2025 to Dec 2026 came up 11 times: 8 were 5-9 days before a hike, and
# the median rose 11-20c within 10 days of the other three.
EARLY_SHARE = 0.05

# Buy zone = typical trough margin + this share of the typical cycle swing.
BUY_SLACK = 0.12
# Wholesale is "unsettled" when its 14-day range exceeds this share of the
# typical cycle swing. Calm 2025 peaked at 0.24. In Mar-Aug 2026 every month but
# May peaked at 0.45-1.5.
VOLATILITY_RATIO = 0.33
VOLATILITY_WINDOW_DAYS = 14
# No restoration for this many typical cycle lengths = cycle suspended.
SUSPENDED_FACTOR = 1.6
# Brisbane's usual cycle length, used until two restorations have been seen.
FALLBACK_LENGTH_DAYS = 42
# Calibration uses up to this many recent complete cycles; needs at least MIN.
CALIBRATION_CYCLES = 6
MIN_CALIBRATION_CYCLES = 3
# Fallbacks before enough cycles have been observed, as shares of wholesale.
FALLBACK_TROUGH_PCT = 0.02
FALLBACK_SWING_PCT = 0.28
# Wholesale data older than this (calendar days) is flagged as stale.
TGP_STALE_DAYS = 4

# With no cycle to go by, today's margin is compared with those of the previous
# OUTLOOK_DAYS: a high one has tended to be followed by a fall in pump prices, a
# low one by a rise. Checked against what prices did over the next 14 days, on
# non-overlapping days without a cycle in 2026, that was right 10 times out of 12.
# It's a small sample, so it's told as an observation and not as a forecast.
OUTLOOK_DAYS = 90
OUTLOOK_MIN_DAYS = 60
OUTLOOK_HIGH = 0.80  # share of those days with a lower margin than today's
OUTLOOK_LOW = 0.20

MIN_SITES = 20
STALE_DAYS = 60


@dataclass
class DayStat:
    day: date
    median: float
    p10: float           # price at the cheapest-10% mark across stations
    n: int               # stations with a valid price that day
    tgp: float | None = None
    tgp_day: date | None = None  # publication date of the TGP used

    @property
    def margin(self) -> float | None:
        return None if self.tgp is None else round(self.median - self.tgp, 1)


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%d %H:%M")


def daily_stats(
    changes: list[tuple[int, str, float]],
    days: list[date],
    covered: set[date],
    *,
    min_sites: int = MIN_SITES,
    stale_days: int = STALE_DAYS,
) -> list[DayStat]:
    """
    Reconstruct each station's price at the end of each day from a change log,
    then summarise across stations.

    changes: (site_id, 'YYYY-MM-DD HH:MM', cents), any order.
    days: the days to evaluate, ascending.
    covered: days we have complete observations for; others are skipped.
    """
    by_site: dict[int, list[tuple[datetime, float]]] = {}
    for site, ts, cents in changes:
        by_site.setdefault(site, []).append((_parse_ts(ts), cents))
    for v in by_site.values():
        v.sort()

    cursor = {s: 0 for s in by_site}
    out: list[DayStat] = []
    for d in days:
        end = datetime(d.year, d.month, d.day, 23, 59)
        # Advance cursors even on uncovered days so they stay in step.
        prices = []
        for s, series in by_site.items():
            i = cursor[s]
            while i < len(series) and series[i][0] <= end:
                i += 1
            cursor[s] = i
            if i and (end - series[i - 1][0]).days <= stale_days:
                prices.append(series[i - 1][1])
        if d not in covered or len(prices) < min_sites:
            continue
        prices.sort()
        out.append(
            DayStat(
                day=d,
                median=round(statistics.median(prices), 1),
                p10=round(prices[len(prices) // 10], 1),
                n=len(prices),
            )
        )
    return out


def attach_tgp(stats: list[DayStat], tgp: dict[date, float], carry_days: int = 7) -> None:
    """Fill DayStat.tgp, carrying the last published value over weekends,
    public holidays and AIP's publishing lag (up to carry_days)."""
    known = sorted(tgp)
    j, last = 0, None
    for s in stats:
        while j < len(known) and known[j] <= s.day:
            last = known[j]
            j += 1
        if last is not None and (s.day - last).days <= carry_days:
            s.tgp = tgp[last]
            s.tgp_day = last


def _rise(a: DayStat, b: DayStat) -> float:
    """Rise from day `a` to day `b` in both median and margin: the smaller of the
    two. A drop in wholesale raises only the margin, and a rise in wholesale that
    stations pass on raises only the median. Without a margin on both days it's
    the median's, as margin against median would look like a jump of the whole TGP."""
    rise = b.median - a.median
    if a.margin is not None and b.margin is not None:
        rise = min(rise, b.margin - a.margin)
    return rise


def _level(s: DayStat) -> float:
    return s.tgp if s.tgp is not None else s.median


def find_hikes(stats: list[DayStat], jump_pct: float | None = None) -> list[int]:
    """Indices into `stats` where a price restoration happened."""
    jump_pct = HIKE_JUMP_PCT if jump_pct is None else jump_pct
    hikes: list[int] = []
    i = 0
    while i < len(stats):
        today = stats[i]
        rises = [
            _rise(p, today)
            for p in stats[max(0, i - HIKE_LOOKBACK_DAYS) : i]
            if 1 <= (today.day - p.day).days <= HIKE_LOOKBACK_DAYS
        ]
        if rises and max(rises) >= jump_pct * _level(today):
            hikes.append(i)
            skip_until = today.day + timedelta(days=HIKE_REFRACTORY_DAYS)
            while i < len(stats) and stats[i].day < skip_until:
                i += 1
        else:
            i += 1
    return hikes


def hike_in_progress(
    changes: list[tuple[int, str, float]], now: datetime, *, jump_pct: float | None = None
) -> tuple[float, int, list[int]]:
    """
    Early warning from the raw change log: the share of stations whose price
    now is up by at least `jump_pct` on what it was 24h ago. Restorations roll
    across the city over several days, so this fires before the daily median
    moves. Returns (fraction_up, stations_compared, site_ids_up).
    """
    jump_pct = HIKE_JUMP_PCT if jump_pct is None else jump_pct
    cutoff = now - timedelta(hours=24)
    by_site: dict[int, list[tuple[datetime, float]]] = {}
    for site, ts, cents in changes:
        by_site.setdefault(site, []).append((_parse_ts(ts), cents))
    up, total = [], 0
    for site, series in by_site.items():
        series.sort()
        then = [c for t, c in series if t <= cutoff]
        if not then:
            continue
        total += 1
        if series[-1][1] - then[-1] >= jump_pct * then[-1]:
            up.append(site)
    return (len(up) / total if total else 0.0), total, up


@dataclass
class Calibration:
    """What a 'normal' cycle looks like, measured from recent cycles."""
    trough: float          # typical lowest margin in a cycle, c/L
    swing: float           # typical peak-to-trough margin swing, c/L
    cycles: int            # complete cycles measured (0 = fallback values)
    buy_slack: float = BUY_SLACK

    @property
    def buy_threshold(self) -> float:
        return round(self.trough + self.buy_slack * self.swing, 1)


def calibrate(stats: list[DayStat], hikes: list[int], *, buy_slack: float | None = None) -> Calibration:
    buy_slack = BUY_SLACK if buy_slack is None else buy_slack
    troughs, swings = [], []
    for a, b in zip(hikes, hikes[1:]):
        seg = [s for s in stats[a:b] if s.margin is not None]
        if len(seg) < 10 or (stats[b].day - stats[a].day).days > 70:
            continue  # gappy or not really a cycle
        peak = max(s.margin for s in seg[:7])
        trough = min(s.margin for s in seg)
        troughs.append(trough)
        swings.append(peak - trough)
    troughs, swings = troughs[-CALIBRATION_CYCLES:], swings[-CALIBRATION_CYCLES:]
    if len(troughs) >= MIN_CALIBRATION_CYCLES:
        return Calibration(statistics.median(troughs), statistics.median(swings), len(troughs), buy_slack)
    level = next((s.tgp for s in reversed(stats) if s.tgp is not None), None)
    level = level if level is not None else (stats[-1].median if stats else 0.0)
    return Calibration(FALLBACK_TROUGH_PCT * level, FALLBACK_SWING_PCT * level, 0, buy_slack)


@dataclass
class CycleStatus:
    phase: str                    # hike | low | falling | unclear | unknown
    reason: str = ""              # for unclear: suspended | volatile | no-wholesale; for unknown: no-data | no-trend
    latest: DayStat | None = None
    margin_trend: float | None = None   # c/L per day over recent days (negative = falling)
    last_hike: date | None = None
    days_since_hike: int | None = None
    days_without_hike: int | None = None  # longest observed stretch with no hike since the last
    cycle_lengths: list[int] = field(default_factory=list)
    typical_length: int | None = None
    est_low_in_days: int | None = None
    hike_share: float = 0.0       # share of stations that jumped in the last 24h
    hike_sites: list[int] = field(default_factory=list)  # those stations' ids, set by the caller
    early_warning: bool = False   # a hike seems to be starting (never true in phase hike)
    calibration: Calibration | None = None
    wholesale_range: float | None = None  # 14-day TGP range, c/L
    wholesale_change: float | None = None  # from the first to the last TGP in those 14 days, c/L
    outlook: str | None = None    # for unclear: easing | rising, or None if it could go either way

    @property
    def buy_threshold(self) -> float | None:
        """Top of the buy zone, as a margin. None when there's no cycle to judge it by."""
        if self.calibration is None or self.phase == "unclear":
            return None
        return self.calibration.buy_threshold

    @property
    def median_jumped(self) -> bool:
        """Whether the median has just jumped, not only the price at some stations."""
        return self.days_since_hike is not None and self.days_since_hike <= 2

    @property
    def tgp_stale(self) -> bool:
        s = self.latest
        return bool(s and s.tgp_day and (s.day - s.tgp_day).days > TGP_STALE_DAYS)

    @property
    def emoji(self) -> str:
        return {"hike": "🚨", "low": "🟢", "falling": "🟡", "unclear": "⚪"}.get(self.phase, "❔")

    @property
    def headline(self) -> str:
        if self.phase == "unknown" and self.reason == "no-trend":
            return "Still learning the current trend"
        if self.phase == "unclear" and self.reason == "no-wholesale":
            return "Can't read the cycle right now"
        return {
            "hike": "Prices are going up — fill up now",
            "low": "Near the bottom of the cycle — good time to buy",
            "falling": "Prices still falling — wait if you can",
            "unclear": "No regular cycle right now",
            "unknown": "Not enough recent data yet",
        }[self.phase]

    @property
    def early_note(self) -> str:
        """A line to add to the advice while a hike seems to be starting, else "".
        It has to read well after advice to wait, which it overrules."""
        if not self.early_warning:
            return ""
        return (
            f"🟠 {self.hike_share:.0%} of stations have jumped in the last 24 hours, which is often how "
            "a price hike starts. Filling up soon is a safer bet than waiting."
        )

    def advice(self) -> str:
        s = self.latest
        if s is None:
            return "Price history is still being collected."
        m = s.margin
        if m is None:
            mtxt = "wholesale price unavailable"
        else:
            mtxt = f"{abs(m):.1f}¢ {'over' if m >= 0 else 'under'} wholesale"
            if self.tgp_stale:
                mtxt += f" as of {s.tgp_day:%d %b}"
        if self.phase == "hike":
            pct = f"{self.hike_share:.0%} of stations jumped in the last 24h. " if self.hike_share else ""
            return (
                f"{pct}Median is {s.median:.1f}¢ ({mtxt}). Stations that haven't "
                f"raised yet are your best bet — cheapest 10% are at or below {s.p10:.1f}¢."
            )
        if self.phase == "low":
            if self.typical_length and (self.days_since_hike or 0) > self.typical_length:
                expect = (
                    f"A price hike is overdue: a typical cycle is ~{self.typical_length} days "
                    f"and this is day {self.days_since_hike}."
                )
            else:
                expect = "A price hike usually follows within days."
            only = "only " if m >= 0 else ""
            return f"Median {s.median:.1f}¢ is {only}{mtxt}, around where past cycles bottomed. {expect}"
        if self.phase == "falling":
            when = f" Likely low in ~{self.est_low_in_days} days." if self.est_low_in_days else ""
            rate = (
                f" Falling ~{-self.margin_trend:.1f}¢/day."
                if self.margin_trend is not None and self.margin_trend < -0.2
                else ""
            )
            return f"Median {s.median:.1f}¢ ({mtxt}).{rate}{when} Top up only what you need."
        if self.phase == "unclear":
            return self._unclear_advice(mtxt)
        if self.reason == "no-trend":
            return (
                f"Median {s.median:.1f}¢ ({mtxt}). Need a few more days of live prices "
                f"to tell whether prices are still falling."
            )
        return "Price history is still being collected."

    def _unclear_advice(self, mtxt: str) -> str:
        """At most four short sentences: why there's no cycle to go by, today's
        prices, and which way they may go or that it's hard to tell."""
        s = self.latest
        gap = f" ({mtxt})"
        if self.reason == "no-wholesale":
            why = "The wholesale price hasn't updated, so I can't tell where in the cycle prices are."
            gap = ""
        elif self.reason == "volatile":
            if abs(self.wholesale_change) < self.wholesale_range / 2:
                moved = f"swung by {self.wholesale_range:.0f}¢"
            else:
                moved = f"{'risen' if self.wholesale_change > 0 else 'fallen'} {abs(self.wholesale_change):.0f}¢"
            why = f"Wholesale has {moved} in the last two weeks, so the usual price cycle isn't a reliable guide."
        else:
            # Exact only if we've watched without a break since the last one.
            plus = "+" if self.days_since_hike is None else ""
            why = (
                f"Prices haven't made their usual sudden jump for {self.days_without_hike}{plus} days; "
                "they've mostly been following wholesale."
            )
        prices = (
            f"The median is {s.median:.1f}¢{gap}, and the cheapest 10% of stations are at or below "
            f"{s.p10:.1f}¢, {s.median - s.p10:.3g}¢ under that."
        )
        if self.early_warning:
            return f"{why} {prices}"  # early_note says what to do, and it isn't waiting
        if self.outlook == "easing":
            call = (
                "Pump prices are high against wholesale compared with the last three months, which has "
                "usually been followed by a fall. If you can wait, top up only what you need."
            )
        elif self.outlook == "rising":
            call = (
                "Pump prices are low against wholesale compared with the last three months, which has "
                "usually been followed by a rise. Filling up now is reasonable."
            )
        elif self.reason == "suspended":
            call = "Buy as needed: where you buy matters more than when."
        else:
            # A fast wholesale move, or a normal cycle we can't see, changes
            # prices by far more than the gap between stations.
            call = "Buy as needed."
        return f"{why} {prices} {call}"


def price_outlook(stats: list[DayStat]) -> str | None:
    """Which way prices have tended to go from a margin like the latest one."""
    latest = stats[-1]
    past = [
        s.margin for s in stats
        if 1 <= (latest.day - s.day).days <= OUTLOOK_DAYS and s.margin is not None
    ]
    if latest.margin is None or len(past) < OUTLOOK_MIN_DAYS:
        return None
    lower = sum(m < latest.margin for m in past) / len(past)
    if lower >= OUTLOOK_HIGH:
        return "easing"
    return "rising" if lower <= OUTLOOK_LOW else None


def _slope(points: list[tuple[date, float]]) -> float | None:
    """Least-squares slope in value per day."""
    if len(points) < 2:
        return None
    xs = [(d - points[0][0]).days for d, _ in points]
    ys = [v for _, v in points]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def cycle_status(
    stats: list[DayStat],
    today: date,
    *,
    hike_share: float = 0.0,
    buy_slack: float | None = None,
    hike_alert_share: float = 0.10,
    tgp_history: dict[date, float] | None = None,
) -> CycleStatus:
    """Classify where we are in the cycle as of `today`.

    tgp_history: raw wholesale series. Used for volatility so that a gap in
    retail data doesn't hide what wholesale did; falls back to `stats`.
    """
    st = CycleStatus(phase="unknown", reason="no-data", hike_share=hike_share)
    if not stats or (today - stats[-1].day).days > 2:
        return st
    latest = stats[-1]
    st.latest = latest

    hikes = find_hikes(stats)
    hike_days = [stats[i].day for i in hikes]
    st.calibration = cal = calibrate(stats, hikes, buy_slack=buy_slack)
    st.cycle_lengths = [(b - a).days for a, b in zip(hike_days, hike_days[1:])]
    recent = [n for n in st.cycle_lengths[-CALIBRATION_CYCLES:] if 20 <= n <= 70]
    if recent:
        st.typical_length = round(statistics.median(recent))

    # The longest stretch without a restoration that we actually observed, since
    # the last one or since the data starts. A hole in the data may hide one, so
    # no stretch spans a hole, and after one "days since" is unknown.
    start = stretch = hike_days[-1] if hike_days else stats[0].day
    observed = [s.day for s in stats if s.day >= start]
    longest = 0
    for a, b in zip(observed, observed[1:]):
        if (b - a).days > 3:
            longest = max(longest, (a - stretch).days)
            stretch = b
    st.days_without_hike = max(longest, (today - stretch).days)
    if hike_days and stretch == start:
        st.last_hike = start
        st.days_since_hike = st.days_without_hike

    if tgp_history:
        tgps = [v for d, v in sorted(tgp_history.items()) if 0 <= (latest.day - d).days <= VOLATILITY_WINDOW_DAYS]
    else:
        tgps = [s.tgp for s in stats if s.tgp is not None and (latest.day - s.day).days <= VOLATILITY_WINDOW_DAYS]
    if len(tgps) >= 3:
        st.wholesale_range = round(max(tgps) - min(tgps), 1)
        st.wholesale_change = round(tgps[-1] - tgps[0], 1)

    # Trend needs at least 3 daily points spanning 2+ days in the last 4 days.
    # All margins or all medians, never a mix.
    window = [s for s in stats if (latest.day - s.day).days <= 4]
    if latest.margin is None:
        window = [(s.day, s.median) for s in window]
    else:
        window = [(s.day, s.margin) for s in window if s.margin is not None]
    if len(window) >= 3 and (window[-1][0] - window[0][0]).days >= 2:
        st.margin_trend = _slope(window)
    falling = st.margin_trend is not None and st.margin_trend <= -0.5
    margin = latest.margin
    buy = cal.buy_threshold

    volatile = st.wholesale_range is not None and st.wholesale_range > VOLATILITY_RATIO * cal.swing
    suspended = st.days_without_hike > SUSPENDED_FACTOR * (st.typical_length or FALLBACK_LENGTH_DAYS)

    if hike_share >= hike_alert_share or st.median_jumped:
        st.phase, st.reason = "hike", ""
    elif suspended:
        st.phase, st.reason = "unclear", "suspended"
    elif volatile:
        st.phase, st.reason = "unclear", "volatile"
    elif margin is None:
        # Everything below is judged on margin.
        st.phase, st.reason = "unclear", "no-wholesale"
    elif st.margin_trend is None:
        st.phase, st.reason = "unknown", "no-trend"
    elif margin <= buy and not falling:
        st.phase, st.reason = "low", ""
    else:
        st.phase, st.reason = "falling", ""
        estimates = []
        if falling and margin > buy:
            estimates.append((margin - buy) / -st.margin_trend)
        if st.typical_length and st.days_since_hike is not None:
            remaining = st.typical_length - st.days_since_hike - 3
            if remaining > 0:
                estimates.append(remaining)
        if estimates:
            st.est_low_in_days = max(1, round(min(estimates)))

    if st.phase == "unclear":
        st.outlook = price_outlook(stats)

    # Uses the last hike in the data even if a gap follows it: days_since_hike is
    # None then, but stations still catching up with that hike aren't a new one.
    recent_hike = bool(hike_days) and (today - hike_days[-1]).days < HIKE_REFRACTORY_DAYS
    st.early_warning = hike_share >= EARLY_SHARE and st.phase != "hike" and not recent_hike
    return st
