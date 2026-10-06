"""Price history charts rendered to PNG for Discord embeds."""

import io
from datetime import timedelta

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from analysis import DayStat  # noqa: E402

# Dark surface close to Discord's embed background; series hues from a
# colour-vision-deficiency-checked categorical palette.
SURFACE = "#1e1f22"
TEXT = "#f2f3f5"
TEXT_MUTED = "#a3a29c"
GRID = "#3a3b3f"
MEDIAN = "#3987e5"
CHEAPEST = "#199e70"
WHOLESALE = "#a3a29c"
BUY_ZONE = "#199e70"


def _with_gaps(stats: list[DayStat], attr: str):
    """x/y lists with None inserted at gaps so the line breaks instead of
    drawing a straight segment across missing days."""
    xs, ys, prev = [], [], None
    for s in stats:
        if prev is not None and (s.day - prev).days > 2:
            xs.append(prev + timedelta(days=1))
            ys.append(None)
        xs.append(s.day)
        ys.append(getattr(s, attr))
        prev = s.day
    return xs, [float("nan") if y is None else y for y in ys]


def render(
    stats: list[DayStat],
    *,
    title: str,
    hike_days=(),
    buy_margin: float | None = None,
) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(10, 4.6), dpi=110)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)

    has_tgp = any(s.tgp is not None for s in stats)
    if has_tgp:
        x, y = _with_gaps(stats, "tgp")
        if buy_margin is not None:
            ax.fill_between(
                x, y, [v + buy_margin for v in y],
                color=BUY_ZONE, alpha=0.13, linewidth=0,
                label=f"Buy zone (wholesale + {buy_margin:.0f}¢)",
            )
        ax.plot(x, y, color=WHOLESALE, linewidth=1.5, linestyle=(0, (4, 3)), label="Wholesale (TGP)")

    x, y = _with_gaps(stats, "p10")
    ax.plot(x, y, color=CHEAPEST, linewidth=1.6, label="Cheapest 10% of stations")
    x, y = _with_gaps(stats, "median")
    ax.plot(x, y, color=MEDIAN, linewidth=2.2, label="Median price")

    for d in hike_days:
        ax.axvline(d, color=TEXT_MUTED, linewidth=0.8, alpha=0.45, zorder=0)

    last = stats[-1]
    ax.scatter([last.day], [last.median], s=36, color=MEDIAN, edgecolor=SURFACE, linewidth=2, zorder=5)
    ax.annotate(
        f"{last.median:.1f}¢", (last.day, last.median),
        xytext=(8, 0), textcoords="offset points", va="center",
        color=TEXT, fontsize=10, fontweight="bold",
    )

    ax.set_title(title, color=TEXT, fontsize=13, loc="left", pad=12)
    ax.set_ylabel("¢/L", color=TEXT_MUTED)
    ax.tick_params(colors=TEXT_MUTED, labelsize=9, length=0)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)

    span = (stats[-1].day - stats[0].day).days
    ax.xaxis.set_major_locator(
        mdates.AutoDateLocator(minticks=4, maxticks=8) if span > 45 else mdates.WeekdayLocator(byweekday=0)
    )
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %y" if span > 200 else "%d %b"))
    ax.set_xlim(stats[0].day, stats[-1].day + timedelta(days=max(2, span // 14)))

    leg = ax.legend(loc="upper left", fontsize=8.5, frameon=False, ncol=2)
    for t in leg.get_texts():
        t.set_color(TEXT)
    notes = []
    if hike_days:
        notes.append("Vertical lines = price restorations")
    if any((b.day - a.day).days > 2 for a, b in zip(stats, stats[1:])):
        notes.append("Gaps = no data yet (QLD open data is published ~1 month behind)")
    if notes:
        fig.text(0.99, 0.01, " · ".join(notes), color=TEXT_MUTED, fontsize=8, ha="right", va="bottom")

    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=SURFACE)
    plt.close(fig)
    buf.seek(0)
    return buf
