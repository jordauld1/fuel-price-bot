"""Tests for the bot's own logic (no network, no Discord)."""

import asyncio
import io
import os
import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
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
    before, _ = fuel_bot.build_cycle(2)
    assert before.hike_share == 0 and before.hike_sites == []
    clock(NOW)
    status, _ = fuel_bot.build_cycle(2)
    assert status.hike_share == 1 and status.phase == "hike" and status.hike_sites == list(SITES)


def test_site_refresh_is_not_a_snapshot():
    asyncio.run(fuel_bot.record_snapshot([{"S": 1, "N": "Somewhere"}], []))
    assert store.observing_since() is None


@pytest.mark.parametrize("raw, value, warns", [
    (None, 7, False), ("", 7, False), ("  ", 7, False), ("12", 12, False), (" 12 ", 12, False),
    ("your-discord-channel-id", 7, True), ("7.5", 7, True),
])
def test_env_int(monkeypatch, caplog, raw, value, warns):
    monkeypatch.delenv("SOME_SETTING", raising=False)
    if raw is not None:
        monkeypatch.setenv("SOME_SETTING", raw)
    assert fuel_bot._env_int("SOME_SETTING", 7) == value
    assert ("SOME_SETTING" in caplog.text) == warns
    assert not warns or raw not in caplog.text


@pytest.mark.parametrize("raw, on", [("", True), (" ", True), ("yes", True), ("false", False), ("0", False)])
def test_blank_cycle_alerts_means_on(raw, on):
    run = subprocess.run(
        [sys.executable, "-c", "import fuel_bot; print(fuel_bot.CYCLE_ALERTS)"],
        cwd=os.path.dirname(fuel_bot.__file__), env=os.environ | {"CYCLE_ALERTS": raw},
        capture_output=True, text=True,
    )
    assert run.stdout.strip() == str(on)


INT_SETTINGS = (
    "FPQ_GEO_REGION_LEVEL", "FPQ_GEO_REGION_ID", "DISCORD_CHANNEL_ID", "DAILY_ALERT_HOUR",
    "SNAPSHOT_MINUTES", "HISTORY_MONTHS", "CYCLE_FUEL_ID", "DAILY_CHART_DAYS",
)
DEFAULTS = "2 1 0 7 30 18 2 90 0.12"


@pytest.mark.parametrize("settings, expected, warned", [
    (dict.fromkeys((*INT_SETTINGS, "CYCLE_BUY_SLACK"), ""), DEFAULTS, ()),
    (dict.fromkeys((*INT_SETTINGS, "CYCLE_BUY_SLACK"), "oops"), DEFAULTS, (*INT_SETTINGS, "CYCLE_BUY_SLACK")),
    ({"DAILY_ALERT_HOUR": "24", "SNAPSHOT_MINUTES": "1"}, "2 1 0 7 5 18 2 90 0.12", ("DAILY_ALERT_HOUR",)),
    ({"DAILY_ALERT_HOUR": "0", "CYCLE_BUY_SLACK": "0.2"}, "2 1 0 0 30 18 2 90 0.2", ()),
])
def test_bot_starts_with_blank_or_bad_settings(settings, expected, warned):
    """Settings are read on import, so each case needs its own process."""
    names = "DEFAULT_REGION_LEVEL DEFAULT_REGION_ID DAILY_CHANNEL_ID DAILY_ALERT_HOUR SNAPSHOT_MINUTES " \
            "HISTORY_MONTHS CYCLE_FUEL_ID DAILY_CHART_DAYS analysis.BUY_SLACK"
    show = ", ".join(f"b.{n}" for n in names.split())
    env = {k: v for k, v in os.environ.items() if k not in (*INT_SETTINGS, "CYCLE_BUY_SLACK")}
    run = subprocess.run(
        [sys.executable, "-c", f"import fuel_bot as b; print({show})"],
        cwd=os.path.dirname(fuel_bot.__file__), env=env | settings, capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.split() == expected.split()
    warnings = [line for line in run.stderr.splitlines() if " fuelbot: " in line]
    assert len(warnings) == len(warned) and all(any(n in w for w in warnings) for n in warned)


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


@pytest.mark.parametrize("early", [False, True])
def test_daily_post_and_fuel_cycle_mention_an_early_sign(monkeypatch, early):
    status = CycleStatus(
        "falling", latest=DayStat(NOW.date(), 192.0, 185.0, 400, 187.5), early_warning=early, hike_share=0.07
    )
    monkeypatch.setattr(fuel_bot, "build_cycle", lambda fuel_id, chart_days: (status, None))
    monkeypatch.setattr(fuel_bot, "fetch_prices", AsyncMock(return_value=([], [])))
    channel, interaction = SimpleNamespace(send=AsyncMock()), fake_interaction()
    asyncio.run(fuel_bot.send_daily_alert(channel))
    asyncio.run(fuel_bot.fuel_cycle_command.callback(interaction))
    daily = channel.send.call_args.kwargs["embed"].fields[-1].value
    command = interaction.followup.send.call_args.kwargs["embed"].description
    for text in (daily, command):
        assert "Top up only what you need." in text
        assert ("🟠 7% of stations have jumped" in text) == early


def test_last_price_hike_is_shown_in_plain_words(monkeypatch):
    status = CycleStatus(
        "low", latest=DayStat(NOW.date(), 192.0, 185.0, 400, 187.5),
        last_hike=NOW.date() - timedelta(days=41), days_since_hike=41, typical_length=40,
    )
    daily = fuel_bot.cycle_field_text(status)
    assert daily.endswith("-# Day 41 since the last price hike · typical cycle ~40 days")
    monkeypatch.setattr(fuel_bot, "build_cycle", lambda fuel_id, chart_days: (status, None))
    monkeypatch.setattr(status, "calibration", fuel_bot.analysis.Calibration(5.0, 45.0, 6))
    interaction = fake_interaction()
    asyncio.run(fuel_bot.fuel_cycle_command.callback(interaction))
    embed = interaction.followup.send.call_args.kwargs["embed"]
    assert ("Last price hike", "28 Aug (41 days ago)") in [(f.name, f.value) for f in embed.fields]
    assert "A price hike is overdue" in embed.description
    assert "restoration" not in (daily + str(embed.to_dict())).lower()


@pytest.mark.parametrize("reason, outlook, early", [("suspended", "easing", False), ("suspended", None, True)])
def test_longest_daily_cycle_texts_fit_a_discord_field(reason, outlook, early):
    latest = DayStat(NOW.date(), 292.9, 284.5, 400, 287.3, NOW.date() - timedelta(days=6))
    status = CycleStatus("unclear", reason, latest=latest, days_without_hike=399, outlook=outlook,
                         early_warning=early, hike_share=0.09)
    assert "as of 02 Oct" in status.advice()
    assert len(fuel_bot.cycle_field_text(status)) < fuel_bot.FIELD_LIMIT / 2


@pytest.fixture
def alerts(monkeypatch):
    """Runs the alert check for a given cycle status; returns the embeds it posted."""
    channel = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr(fuel_bot, "CYCLE_ALERTS", True)
    monkeypatch.setattr(fuel_bot, "DAILY_CHANNEL_ID", 1)
    monkeypatch.setattr(fuel_bot.bot, "get_channel", lambda channel_id: channel)

    def check(phase, reason="", *, sites=(), prices=(), **status):
        channel.send.reset_mock()
        latest = DayStat(NOW.date(), 192.0, 185.0, 400, 187.5)
        cycle = CycleStatus(phase, reason, latest=latest, **status)
        monkeypatch.setattr(fuel_bot, "build_cycle", lambda fuel_id: (cycle, None))
        asyncio.run(fuel_bot.maybe_send_cycle_alert(sites, prices))
        return [call.kwargs["embed"] for call in channel.send.call_args_list]

    return check


@pytest.mark.parametrize("reason, again", [("no-wholesale", 0), ("suspended", 1), ("volatile", 1)])
def test_low_is_announced_again_only_after_a_disrupted_cycle(alerts, reason, again):
    assert len(alerts("low")) == 1
    assert alerts("low") == []
    assert alerts("unclear", reason) == []
    assert len(alerts("low")) == again


EARLY = {"early_warning": True, "hike_share": 0.07}


def test_early_alert_posts_once_in_14_days_and_the_hike_still_posts(clock, alerts):
    assert len(alerts("low")) == 1
    (early,) = alerts("low", **EARLY)
    assert early.title == "🟠 Early sign of a price hike" and early.description.startswith("7% of stations have")
    for days in (0, 1, 13):
        clock(NOW + timedelta(days=days))
        assert alerts("low", **EARLY) == []  # also shows alerted_phase is still "low"
    assert store.kv_get("alerted_phase") == "low"
    clock(NOW + timedelta(days=14))
    assert len(alerts("low", **EARLY)) == 1
    (hike,) = alerts("hike", hike_share=0.12)
    assert hike.title.startswith("🚨")


@pytest.mark.parametrize("between", [("low", ""), ("unclear", "suspended"), ("unclear", "volatile")])
def test_nothing_flips_for_10_days_after_a_hike_alert(clock, alerts, between):
    """The share of stations jumping can hover around 10% for days while a hike spreads."""
    assert len(alerts("hike")) == 1
    for days in (0, 4, 9):
        clock(NOW + timedelta(days=days))
        assert alerts(*between) == [] and alerts("low") == [] and alerts("hike") == []
    clock(NOW + timedelta(days=10))
    assert alerts("hike") == []  # still the same one: it can take a week to show in the median
    assert len(alerts("low")) == 1
    assert len(alerts("hike")) == 1


@pytest.mark.parametrize("then", ["low", "hike"])
def test_alerts_resume_after_a_hike_that_came_to_nothing(clock, alerts, then):
    assert len(alerts("hike")) == 1
    clock(NOW + timedelta(days=5))
    assert alerts("low") == []
    clock(NOW + timedelta(days=12))
    assert alerts("falling") == [] and len(alerts(then)) == 1


MEDIAN_JUMPED = {"days_since_hike": 0}


def test_next_hike_is_announced_without_a_low_in_between(clock, alerts):
    assert len(alerts("hike")) == 1
    clock(NOW + timedelta(days=9))
    assert alerts("falling") == []
    clock(NOW + timedelta(days=10))
    assert alerts("hike", **MEDIAN_JUMPED) == []  # not seen falling yet since the 10 days were over
    assert alerts("falling") == [] and len(alerts("hike", **MEDIAN_JUMPED)) == 1
    assert alerts("falling") == [] and alerts("hike", **MEDIAN_JUMPED) == []  # the 10 days start again


@pytest.mark.parametrize("days_since_hike, posts", [(None, 0), (40, 0), (3, 0), (2, 1), (0, 1)])
def test_without_a_low_a_hike_has_to_show_in_the_median(clock, alerts, days_since_hike, posts):
    """In Aug, Oct and Nov 2025, 10% of stations jumped 2-4 days before the others, with the low yet to come."""
    assert len(alerts("hike")) == 1
    clock(NOW + timedelta(days=40))
    assert alerts("falling") == []
    assert len(alerts("hike", days_since_hike=days_since_hike)) == posts
    assert len(alerts("low")) == 1 - posts  # the low, and the hike after it, are announced as usual
    assert len(alerts("hike")) == 1 - posts


def test_low_is_announced_once_while_prices_go_back_and_forth_near_the_bottom(clock, alerts):
    assert len(alerts("hike")) == 1
    clock(NOW + timedelta(days=30))
    assert alerts("falling") == [] and len(alerts("low")) == 1
    for days in range(31, 50):
        clock(NOW + timedelta(days=days))
        assert alerts("falling") == [] and alerts("low") == []
    assert len(alerts("hike")) == 1


@pytest.mark.parametrize("phase, reason", [
    ("falling", ""), ("unknown", "no-trend"), ("unclear", "suspended"), ("unclear", "no-wholesale"),
])
def test_early_alert_posts_in_any_other_phase(clock, alerts, phase, reason):
    assert alerts(phase, reason) == []
    assert len(alerts(phase, reason, **EARLY)) == 1
    assert store.kv_get("alerted_phase") == ("unclear" if reason == "suspended" else None)


def test_early_alert_does_not_follow_a_hike_alert(clock, alerts):
    """After an outage the hike may be missing from the data, and look like it's yet to come."""
    assert len(alerts("hike")) == 1
    for days in (0, 5, 9):
        clock(NOW + timedelta(days=days))
        assert alerts("falling", **EARLY) == []
    clock(NOW + timedelta(days=10))
    assert len(alerts("falling", **EARLY)) == 1


def test_early_alert_names_brands_and_the_cheapest_stations(clock, alerts, names):
    brands = {1: 5, 2: 113, 3: 113, 4: 5, 5: 113, 6: 23}
    sites = [station(s, brand=b, name=f"Station {s}") for s, b in brands.items()]
    prices = [price(1, 199.9), price(6, 189.9)]
    (embed,) = alerts("falling", sites=sites, prices=prices, hike_sites=[1, 2, 3, 4, 5, 6], **EARLY)
    assert "in the last 24 hours, led by 7-Eleven and BP. When" in embed.description
    (cheapest,) = embed.fields
    assert cheapest.name == "Cheapest Unleaded right now"
    assert cheapest.value.splitlines()[0] == "**189.9¢** — United, Station 6"


@pytest.mark.parametrize("moved, text", [
    ({}, ""),
    ({5: 1, 23: 1}, ""),  # one station each
    ({5: 2, 23: 1}, "BP"),
    ({5: 2, 23: 3}, "United and BP"),
    ({5: 2, 23: 3, 7: 4, 113: 5}, "7-Eleven, BP Connect and United"),
    ({12: 9, 888: 9, None: 9, 23: 2}, "United"),  # not a brand, and two that can't be named
])
def test_leading_brands(names, moved, text):
    fuel_bot.ALL_BRANDS[12] = "Independent"
    brands = [b for b, n in moved.items() for _ in range(n)]
    sites = [station(i, brand=b) for i, b in enumerate(brands)]
    assert fuel_bot.leading_brands(range(len(brands)), sites) == text


def http_error(status):
    return aiohttp.ClientResponseError(None, (), status=status, message="refused")


@pytest.mark.parametrize("status, tries", [(401, 1), (403, 1), (500, 3)])
def test_api_get_does_not_retry_a_refused_token(monkeypatch, caplog, status, tries):
    requested = []

    class Session:
        def get(self, url, **kwargs):
            requested.append(url)
            raise http_error(status)

    monkeypatch.setattr(fuel_bot, "get_session", AsyncMock(return_value=Session()))
    monkeypatch.setattr(fuel_bot.asyncio, "sleep", AsyncMock())
    with pytest.raises(aiohttp.ClientResponseError):
        asyncio.run(fuel_bot.api_get("/Subscriber/GetCountryBrands"))
    assert len(requested) == tries
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == (1 if tries == 1 else 0) and all("FPQ_SUBSCRIBER_TOKEN" in e for e in errors)


def test_reference_data_is_retried_soon_then_less_often(monkeypatch):
    monkeypatch.setattr(fuel_bot, "_reference_pace", fuel_bot.RetryPace(24 * 60, 5))
    waits = []
    for error in [aiohttp.ClientError("down")] * 9 + [None, asyncio.TimeoutError()]:
        monkeypatch.setattr(fuel_bot, "api_get", AsyncMock(side_effect=error, return_value={}))
        asyncio.run(fuel_bot.reference_loop())
        waits.append(fuel_bot.reference_loop.minutes)
    assert waits == [5, 10, 20, 40, 80, 160, 320, 640, 720, 24 * 60, 5]


@pytest.mark.parametrize("status, tracebacks", [(401, 0), (500, 1)])
def test_refused_token_is_logged_as_one_line(monkeypatch, caplog, status, tracebacks):
    session = SimpleNamespace(get=Mock(side_effect=http_error(status)))
    monkeypatch.setattr(fuel_bot, "get_session", AsyncMock(return_value=session))
    monkeypatch.setattr(fuel_bot.asyncio, "sleep", AsyncMock())
    asyncio.run(fuel_bot.reference_loop())
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1 and sum(bool(r.exc_info) for r in errors) == tracebacks


class FakeLoop:
    def __init__(self):
        self.starts = 0

    def is_running(self):
        return self.starts > 0

    def start(self):
        self.starts += 1


@pytest.fixture
def ready(monkeypatch):
    """on_ready with Discord, the loops and the fuel API faked (the API is down)."""
    bot = SimpleNamespace(user=SimpleNamespace(id=1), tree=SimpleNamespace(sync=AsyncMock(return_value=[])))
    loops = [FakeLoop() for _ in range(3)]
    monkeypatch.setattr(fuel_bot, "bot", bot)
    monkeypatch.setattr(fuel_bot, "DAILY_CHANNEL_ID", 1)
    monkeypatch.setattr(fuel_bot, "_commands_synced", False)
    monkeypatch.setattr(fuel_bot, "api_get", AsyncMock(side_effect=aiohttp.ClientError("down")))
    for name, loop in zip(("reference_loop", "daily_fuel_alert", "history_sync_loop"), loops):
        monkeypatch.setattr(fuel_bot, name, loop)
    return SimpleNamespace(run=lambda: asyncio.run(fuel_bot.on_ready()), sync=bot.tree.sync, loops=loops)


def test_on_ready_twice_starts_and_syncs_once(ready):
    ready.run()
    ready.run()
    assert [loop.starts for loop in ready.loops] == [1, 1, 1]
    assert ready.sync.await_count == 1


def test_on_ready_syncs_again_after_a_failed_sync(ready):
    ready.sync.side_effect = [RuntimeError("Discord hiccup"), [], []]
    for _ in range(3):
        ready.run()
    assert ready.sync.await_count == 2


@pytest.mark.parametrize("broken", [None, "sites", "wholesale", "open data"])
def test_sync_reports_whether_everything_worked(monkeypatch, broken):
    def part(name, result=None):
        return AsyncMock(side_effect=RuntimeError("down") if name == broken else None, return_value=result)

    parts = [part("sites", {"S": []}), part("wholesale"), part("open data")]
    monkeypatch.setattr(fuel_bot, "api_get", parts[0])
    monkeypatch.setattr(fuel_bot.sources, "refresh_tgp", parts[1])
    monkeypatch.setattr(fuel_bot.sources, "ingest_open_data", parts[2])
    monkeypatch.setattr(fuel_bot, "get_public_session", AsyncMock())
    assert asyncio.run(fuel_bot.sync_reference_history()) is (broken is None)
    assert all(p.await_count == 1 for p in parts)  # one failing doesn't stop the others


def test_failed_sync_is_retried_soon_then_less_often(monkeypatch):
    snapshots = FakeLoop()
    monkeypatch.setattr(fuel_bot, "snapshot_loop", snapshots)
    monkeypatch.setattr(fuel_bot, "_sync_pace", fuel_bot.RetryPace(12 * 60, 30))
    results = [False] * 7 + [True, False]
    monkeypatch.setattr(fuel_bot, "sync_reference_history", AsyncMock(side_effect=results))
    waits = []
    for _ in results:
        asyncio.run(fuel_bot.history_sync_loop())
        waits.append(fuel_bot.history_sync_loop.minutes)
        assert snapshots.starts == 1  # from the first attempt on, even a failed one
    assert waits == [30, 60, 120, 240, 480, 720, 720, 720, 30]


def station(site_id, brand=5, name="Station", address="1 Some St"):
    return {"S": site_id, "B": brand, "N": name, "A": address}


def price(site_id, cents, fuel=2, changed="2026-10-07T01:00:00"):
    return {"SiteId": site_id, "FuelId": fuel, "Price": cents * 10, "TransactionDateUtc": changed}


def test_only_real_prices_are_listed():
    sites = [station(s) for s in range(1, 6)]
    prices = [price(1, 999.9), price(2, 189.9), price(3, 0.1), price(4, 600), price(5, 50)]
    (entries,) = fuel_bot.find_best_prices(sites, prices, top_n=5).values()
    assert [e["price"] for e in entries] == [50, 189.9, 600]
    assert fuel_bot.find_best_prices(sites, [price(1, 999.9)]) == {}


def test_reddy_express_is_a_major_brand():
    sites = [station(1, brand=3421193), station(2, brand=111)]  # 111 is the brand Reddy replaced
    (entries,) = fuel_bot.find_best_prices(
        sites, [price(1, 190), price(2, 180)], brand_ids=fuel_bot.MAJOR_BRAND_IDS
    ).values()
    assert [e["price"] for e in entries] == [190]


@pytest.mark.parametrize("changed, note", [
    ((NOW - timedelta(days=29)).isoformat(), ""),
    ((NOW - timedelta(days=31)).isoformat(), " (unchanged since 7 Sep)"),
    ("2026-09-03T20:00:00.123", " (unchanged since 4 Sep)"),  # already the 4th in Brisbane
    ("2025-09-03T01:00:00", " (unchanged since 3 Sep 2025)"),
    ("", ""), ("not a date", ""), (None, ""),
])
def test_old_prices_say_since_when(clock, changed, note):
    best = fuel_bot.find_best_prices([station(1)], [price(1, 189.9, changed=changed)])
    embed = fuel_bot.build_price_embed(best, region_name="Brisbane", brands_label="All", top_n=1)
    assert embed.fields[0].value.splitlines()[0].strip() == f"**189.9 ¢/L** — Brand 5{note}"


def test_missing_date_is_not_noted_or_stored(clock):
    undated = {"SiteId": 1, "FuelId": 2, "Price": 1899}
    (entries,) = fuel_bot.find_best_prices([station(1)], [undated]).values()
    assert fuel_bot.age_note(entries[0]["changed"]) == ""
    assert asyncio.run(fuel_bot.record_snapshot([], [undated, price(2, 189.9, changed=None), price(3, 189.9)])) == 1


def price_list(stations, fuels, address):
    sites = [station(s, address=address) for s in range(1, stations + 1)]
    prices = [price(s, 180 + s, fuel=f) for s in range(1, stations + 1) for f in fuels]
    best = fuel_bot.find_best_prices(sites, prices, top_n=stations)
    return fuel_bot.build_price_embed(best, region_name="Brisbane", brands_label="All", top_n=stations)


def test_oversized_price_list_is_cut_to_fit_discord():
    fuels = fuel_bot.FUEL_SORT_ORDER[:12]
    embed = price_list(10, fuels, address="x" * 120)
    assert len(embed) <= 6000 and all(len(f.value) <= 1024 for f in embed.fields)
    # The cheapest stations and the most common fuels are the ones that stay.
    assert [f.name for f in embed.fields] == [f"{fuel_bot.FUEL_EMOJI[i]} Fuel {i}" for i in fuels[:len(embed.fields)]]
    assert len(embed.fields) >= 5 and all("**181.0" in f.value and "**190.0" not in f.value for f in embed.fields)
    assert "shortened" in embed.footer.text


def test_normal_price_list_is_complete():
    embed = price_list(5, [2, 12, 5], address="1 Some St")
    assert len(embed.fields) == 3 and all(f.value.count("¢/L") == 5 for f in embed.fields)
    assert "shortened" not in embed.footer.text


def uses_until_cooldown(command, users=(1,), channels=(1,)):
    """How often `command` runs before its checks refuse, taking turns between users and channels."""
    now = datetime.now().astimezone()
    for n in range(100):
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=users[n % len(users)]), channel_id=channels[n % len(channels)], created_at=now
        )
        try:
            for check in command.checks:
                asyncio.run(check(interaction))
        except fuel_bot.app_commands.CommandOnCooldown as e:
            return n, e.cooldown.per
    return None


@pytest.mark.parametrize("name", ["fuel_command", "fuel_search_command", "fuel_cycle_command", "fuel_chart_command"])
def test_five_uses_a_minute_per_user(name):
    command = getattr(fuel_bot, name)  # the same users throughout: each command counts on its own
    assert uses_until_cooldown(command, users=["a"], channels=(1, 2)) == (5, 60)
    assert uses_until_cooldown(command, users=["b", "c"]) == (10, 60)


def test_fuel_now_once_per_five_minutes_per_channel():
    assert uses_until_cooldown(fuel_bot.fuel_now_command, users=(1, 2), channels=["a"]) == (1, 300)
    assert uses_until_cooldown(fuel_bot.fuel_now_command, channels=["b", "c"]) == (2, 300)


def test_cooldown_is_answered_privately_and_other_errors_are_logged(caplog):
    interaction = SimpleNamespace(
        response=SimpleNamespace(send_message=AsyncMock()), command=SimpleNamespace(name="fuel")
    )
    cooldown = fuel_bot.app_commands.CommandOnCooldown(fuel_bot.app_commands.Cooldown(5, 60), 41.2)
    asyncio.run(fuel_bot.on_command_error(interaction, cooldown))
    (text,), kwargs = interaction.response.send_message.call_args
    assert "42 seconds" in text and kwargs == {"ephemeral": True} and not caplog.records

    asyncio.run(fuel_bot.on_command_error(interaction, fuel_bot.app_commands.AppCommandError("boom")))
    assert interaction.response.send_message.await_count == 1
    assert "Error in /fuel" in caplog.text and "boom" in caplog.text


@pytest.mark.parametrize("error", [None, RuntimeError("API down")])
def test_fuel_now_replies_privately(monkeypatch, error):
    monkeypatch.setattr(fuel_bot, "send_daily_alert", AsyncMock(side_effect=error))
    interaction = fake_interaction()
    interaction.channel = object()
    asyncio.run(fuel_bot.fuel_now_command.callback(interaction))
    assert interaction.response.defer.call_args.kwargs["ephemeral"] is True
    assert interaction.followup.send.await_count == 1


@pytest.fixture
def names(monkeypatch):
    monkeypatch.setattr(fuel_bot, "ALL_BRANDS", {5: "BP", 7: "BP Connect", 113: "7-Eleven", 23: "United"})
    monkeypatch.setattr(fuel_bot, "ALL_FUEL_TYPES", {
        2: "Unleaded", 3: "Diesel", 14: "Premium Diesel", 5: "PULP 95/96 RON", 8: "PULP 98 RON",
        999: "E10/Unleaded", 1000: "Diesel/Premium Diesel",
    })
    monkeypatch.setattr(fuel_bot, "ALL_REGIONS", [
        {"GeoRegionId": 1, "Name": "Brisbane"}, {"GeoRegionId": 8, "Name": "Gold Coast"},
        {"GeoRegionId": 9, "Name": "Sunshine Coast"},
    ])


@pytest.mark.parametrize("text, expected", [
    ("5", 5), (" 113 ", 113),  # a picked suggestion
    ("bp", 5), ("BP Connect", 7),  # exact, also when it's part of another name
    ("elev", 113), ("connect", 7),  # part of one name only
    ("b", None), ("", None),  # part of several
    ("Mobil", None), ("999999", None), ("-5", None), ("²", None),
])
def test_resolve_option(names, text, expected):
    if expected is None:
        with pytest.raises(fuel_bot.UnknownOption, match="/fuel-brands"):
            fuel_bot.resolve_option("brand", text, fuel_bot.ALL_BRANDS, "/fuel-brands")
    else:
        found = fuel_bot.resolve_option("brand", text, fuel_bot.ALL_BRANDS, "/fuel-brands")
        assert found == (expected, fuel_bot.ALL_BRANDS[expected])


def test_only_ids_work_until_the_names_have_loaded():
    assert fuel_bot.resolve_option("brand", "5", {}, "/fuel-brands") == (5, "Brand 5")
    with pytest.raises(fuel_bot.UnknownOption):
        fuel_bot.resolve_option("brand", "BP", {}, "/fuel-brands")


def test_fuel_options_leave_out_composite_types(names):
    assert fuel_bot.resolve_fuel("98") == ({8}, " • PULP 98 RON")
    assert fuel_bot.resolve_fuel("diesel") == ({3}, " • Diesel")
    assert fuel_bot.resolve_fuel(None) == (None, "")
    with pytest.raises(fuel_bot.UnknownOption):
        fuel_bot.resolve_fuel("999")
    shown = asyncio.run(fuel_bot.fuel_type_autocomplete(None, "unleaded"))
    assert [c.value for c in shown] == ["2"]


@pytest.mark.parametrize("command, options", [
    ("fuel_command", {}), ("fuel_search_command", {"brand": "7-eleven"}),
])
def test_commands_accept_typed_names(names, monkeypatch, command, options):
    fetch = AsyncMock(return_value=([station(1, brand=113)], [price(1, 180, fuel=2), price(1, 190, fuel=8)]))
    monkeypatch.setattr(fuel_bot, "fetch_prices", fetch)
    interaction = fake_interaction()
    callback = getattr(fuel_bot, command).callback
    asyncio.run(callback(interaction, region="gold", fuel_type="98", **options))
    assert fetch.call_args.args == (2, 8)
    embed = interaction.followup.send.call_args.kwargs["embed"]
    assert "Gold Coast" in embed.title and "PULP 98 RON" in embed.description
    assert [f.name for f in embed.fields] == ["💎 PULP 98 RON"]


@pytest.mark.parametrize("command, options, see", [
    ("fuel_command", {"region": "Atlantis"}, "/fuel-regions"),
    ("fuel_command", {"fuel_type": "Atlantis"}, "/fuel-types"),
    ("fuel_search_command", {"brand": "BP", "region": "Atlantis"}, "/fuel-regions"),
    ("fuel_search_command", {"brand": "Atlantis"}, "/fuel-brands"),
    ("fuel_search_command", {"brand": "BP", "fuel_type": "Atlantis"}, "/fuel-types"),
])
def test_unknown_option_is_answered_privately(names, command, options, see):
    interaction = fake_interaction()
    interaction.response.send_message = AsyncMock()
    with pytest.raises(fuel_bot.UnknownOption) as caught:
        asyncio.run(getattr(fuel_bot, command).callback(interaction, **options))
    interaction.response.defer.assert_not_awaited()  # it would make the reply public
    asyncio.run(fuel_bot.on_command_error(interaction, caught.value))
    (text,), kwargs = interaction.response.send_message.call_args
    assert "Atlantis" in text and see in text and kwargs == {"ephemeral": True}


@pytest.fixture
def api(monkeypatch):
    """A fuel API that numbers its answers, an empty cache, and a clock to move."""
    api = SimpleNamespace(calls=[], now=1000.0, error=None)

    async def api_get(path, params):
        api.calls.append((path, params["geoRegionId"]))
        await asyncio.sleep(0)  # lets simultaneous callers overlap, as real requests do
        if api.error:
            raise api.error
        return {"S": [station(1)], "SitePrices": [price(1, 100 + len(api.calls))]}

    monkeypatch.setattr(fuel_bot, "api_get", api_get)
    monkeypatch.setattr(fuel_bot, "monotonic", lambda: api.now)
    monkeypatch.setattr(fuel_bot, "_price_cache", {})
    monkeypatch.setattr(fuel_bot, "_price_fetches", {})
    return api


def test_prices_are_cached_for_five_minutes_per_region(api):
    first = asyncio.run(fuel_bot.fetch_prices(2, 1))
    api.now += 299
    assert asyncio.run(fuel_bot.fetch_prices(2, 1)) == first and len(api.calls) == 2  # sites and prices
    asyncio.run(fuel_bot.fetch_prices(2, 8))
    assert len(api.calls) == 4
    api.now += 1
    assert asyncio.run(fuel_bot.fetch_prices(2, 1)) != first and len(api.calls) == 6


def test_snapshots_skip_the_cache_and_refill_it(api, monkeypatch):
    monkeypatch.setattr(fuel_bot, "maybe_send_cycle_alert", AsyncMock())
    first = asyncio.run(fuel_bot.fetch_prices(fuel_bot.DEFAULT_REGION_LEVEL, fuel_bot.DEFAULT_REGION_ID))
    asyncio.run(fuel_bot.snapshot_loop())
    assert len(api.calls) == 4
    cached = asyncio.run(fuel_bot.fetch_prices(fuel_bot.DEFAULT_REGION_LEVEL, fuel_bot.DEFAULT_REGION_ID))
    assert cached != first and len(api.calls) == 4


def test_simultaneous_calls_share_one_fetch(api):
    async def calls():
        impatient = asyncio.create_task(fuel_bot.fetch_prices(2, 1))
        others = [asyncio.create_task(fuel_bot.fetch_prices(2, 1, fresh=f)) for f in (False, True)]
        await asyncio.sleep(0)
        impatient.cancel()
        return await asyncio.gather(*others)

    a, b = asyncio.run(calls())
    assert a == b and len(api.calls) == 2


def test_failed_fetch_is_not_cached(api):
    async def both():
        return await asyncio.gather(*(fuel_bot.fetch_prices(2, 1) for _ in range(2)), return_exceptions=True)

    api.error = aiohttp.ClientError("down")
    assert asyncio.run(both()) == [api.error, api.error] and len(api.calls) == 1
    api.error = None
    assert asyncio.run(fuel_bot.fetch_prices(2, 1))[0] == [station(1)]
