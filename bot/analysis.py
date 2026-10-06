"""
Price-cycle analysis. Pure functions: no I/O, no Discord, easy to test.

Brisbane unleaded runs a retail price cycle: a sharp "restoration" of roughly
40-50 c/L over a day or two, then a slow slide over ~5-6 weeks back toward
wholesale, then another restoration. Diesel generally doesn't cycle.

Raw prices make a poor yardstick for "is this the bottom?" because the whole
cycle moves with wholesale costs (it shifted ~70c/L in 2026). So the cycle is
measured on the *margin*: the median street price minus the Brisbane terminal
gate price (TGP), the wholesale price published daily by AIP. Troughs sit at
roughly 0-10 c/L over TGP regardless of where wholesale is.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

# A day-over-day jump in margin at least this large (within LOOKBACK days)
# is treated as a restoration.
HIKE_JUMP = 15.0
HIKE_LOOKBACK_DAYS = 3
# After a hike, skip this many days before looking for the next one.
HIKE_REFRACTORY_DAYS = 10

MIN_SITES = 20
STALE_DAYS = 60


@dataclass
class DayStat:
    day: date
    median: float
    p10: float           # price at the cheapest-10% mark across stations
    n: int               # stations with a valid price that day
    tgp: float | None = None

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


def _value(s: DayStat) -> float:
    m = s.margin
    return s.median if m is None else m


def find_hikes(stats: list[DayStat]) -> list[int]:
    """Indices into `stats` where a price restoration happened."""
    hikes: list[int] = []
    i = 0
    while i < len(stats):
        today = stats[i]
        prior = [
            _value(p)
            for p in stats[max(0, i - HIKE_LOOKBACK_DAYS) : i]
            if 1 <= (today.day - p.day).days <= HIKE_LOOKBACK_DAYS
        ]
        if prior and _value(today) - min(prior) >= HIKE_JUMP:
            hikes.append(i)
            skip_until = today.day + timedelta(days=HIKE_REFRACTORY_DAYS)
            while i < len(stats) and stats[i].day < skip_until:
                i += 1
        else:
            i += 1
    return hikes


def hike_in_progress(
    changes: list[tuple[int, str, float]], now: datetime, *, jump: float = HIKE_JUMP
) -> tuple[float, int]:
    """
    Early warning from the raw change log: the share of stations whose price
    now is at least `jump` above what it was 24h ago. Restorations roll across
    the city over a day or two, so this fires before the daily median moves.
    Returns (fraction_up, stations_compared).
    """
    cutoff = now - timedelta(hours=24)
    by_site: dict[int, list[tuple[datetime, float]]] = {}
    for site, ts, cents in changes:
        by_site.setdefault(site, []).append((_parse_ts(ts), cents))
    up = total = 0
    for series in by_site.values():
        series.sort()
        then = [c for t, c in series if t <= cutoff]
        if not then:
            continue
        total += 1
        if series[-1][1] - then[-1] >= jump:
            up += 1
    return (up / total if total else 0.0), total


@dataclass
class CycleStatus:
    phase: str                    # hike | low | falling | unclear | unknown
    latest: DayStat | None = None
    margin_trend: float | None = None   # c/L per day over recent days (negative = falling)
    last_hike: date | None = None
    days_since_hike: int | None = None
    cycle_lengths: list[int] = field(default_factory=list)
    typical_length: int | None = None
    est_low_in_days: int | None = None
    hike_share: float = 0.0
    buy_margin: float = 10.0

    @property
    def emoji(self) -> str:
        return {"hike": "🚨", "low": "🟢", "falling": "🟡", "unclear": "⚪"}.get(self.phase, "❔")

    @property
    def headline(self) -> str:
        return {
            "hike": "Prices are going up — fill up now",
            "low": "Near the bottom of the cycle — good time to buy",
            "falling": "Prices still falling — wait if you can",
            "unclear": "No regular cycle right now",
            "unknown": "Not enough recent data yet",
        }[self.phase]

    def advice(self) -> str:
        s = self.latest
        if s is None:
            return "Price history is still being collected."
        m = s.margin
        mtxt = f"{m:+.1f}¢ over wholesale" if m is not None else "wholesale price unavailable"
        if self.phase == "hike":
            pct = f"{self.hike_share:.0%} of stations jumped in the last 24h. " if self.hike_share else ""
            return (
                f"{pct}Median is {s.median:.1f}¢ ({mtxt}). Stations that haven't "
                f"raised yet are your best bet — cheapest 10% are at or below {s.p10:.1f}¢."
            )
        if self.phase == "low":
            return (
                f"Median {s.median:.1f}¢ is only {mtxt}, around where past cycles bottomed. "
                f"A restoration usually follows within days."
            )
        if self.phase == "falling":
            when = f" Likely low in ~{self.est_low_in_days} days." if self.est_low_in_days else ""
            rate = (
                f" Falling ~{-self.margin_trend:.1f}¢/day."
                if self.margin_trend is not None and self.margin_trend < -0.2
                else ""
            )
            return f"Median {s.median:.1f}¢ ({mtxt}).{rate}{when} Top up only what you need."
        if self.phase == "unclear":
            return (
                f"No restoration for {self.days_since_hike} days — prices are tracking wholesale. "
                f"Median {s.median:.1f}¢ ({mtxt}); buy as needed."
            )
        return "Price history is still being collected."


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
    buy_margin: float = 10.0,
    early_warning_share: float = 0.10,
) -> CycleStatus:
    """Classify where we are in the cycle as of `today`."""
    st = CycleStatus(phase="unknown", hike_share=hike_share, buy_margin=buy_margin)
    if not stats or (today - stats[-1].day).days > 2:
        return st
    latest = stats[-1]
    st.latest = latest

    hikes = find_hikes(stats)
    hike_days = [stats[i].day for i in hikes]
    st.cycle_lengths = [(b - a).days for a, b in zip(hike_days, hike_days[1:])]
    recent = [n for n in st.cycle_lengths[-6:] if 20 <= n <= 70]
    if recent:
        st.typical_length = round(statistics.median(recent))
    if hike_days:
        # If collection has a hole since the last restoration we may have
        # missed later ones, so "days since" would be fiction.
        after = [s.day for s in stats if s.day >= hike_days[-1]]
        if all((b - a).days <= 3 for a, b in zip(after, after[1:])):
            st.last_hike = hike_days[-1]
            st.days_since_hike = (today - st.last_hike).days

    window = [(s.day, _value(s)) for s in stats if (latest.day - s.day).days <= 4]
    st.margin_trend = _slope(window)
    falling = st.margin_trend is not None and st.margin_trend <= -0.5
    margin = latest.margin

    if hike_share >= early_warning_share or (
        st.days_since_hike is not None and st.days_since_hike <= 2
    ):
        st.phase = "hike"
    elif margin is not None and margin <= buy_margin and not falling:
        st.phase = "low"
    elif (
        st.days_since_hike is not None
        and st.typical_length
        and st.days_since_hike > 1.6 * st.typical_length
        and (margin is None or margin > buy_margin)
    ):
        st.phase = "unclear"
    else:
        st.phase = "falling"
        estimates = []
        if margin is not None and falling and margin > buy_margin:
            estimates.append((margin - buy_margin) / -st.margin_trend)
        if st.typical_length and st.days_since_hike is not None:
            remaining = st.typical_length - st.days_since_hike - 3
            if remaining > 0:
                estimates.append(remaining)
        if estimates:
            st.est_low_in_days = max(1, round(min(estimates)))
    return st
