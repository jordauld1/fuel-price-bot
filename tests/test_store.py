"""Tests for the SQLite store (temporary database)."""

import random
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


def test_everything_stored_comes_back():
    store.upsert_sites([(1, "BP Milton", 5, "1 Some St", -27.47, 153.0), (2, "Shell", 20, "", None, None)])
    store.upsert_sites([(2, "Reddy Express", 3421193, "", None, None)])
    assert store.site_ids() == {1, 2}
    with store.connect() as c:
        assert c.execute("SELECT name, brand_id FROM sites WHERE site_id=2").fetchone() == ("Reddy Express", 3421193)

    store.add_changes([row(1, 179.9), row(0, 189.9), row(0, 199.9, site=2), row(0, 209.9, fuel=3)], "csv")
    assert store.load_changes(2, START) == [(1, *row(0, 189.9)[2:]), (1, *row(1, 179.9)[2:]), (2, *row(0, 199.9)[2:])]
    assert store.load_changes(2, START + timedelta(days=1)) == [(1, *row(1, 179.9)[2:])]

    days = [START.date() + timedelta(days=d) for d in range(3)]
    store.mark_coverage(days, "csv")
    store.mark_coverage(days[:1], "api")
    assert store.covered_days(days[1]) == set(days[1:])

    store.upsert_tgp([(str(days[0]), "ULP", 187.0), (str(days[1]), "ULP", 188.0), (str(days[1]), "Diesel", 220.0)])
    store.upsert_tgp([(str(days[1]), "ULP", 188.5)])  # corrected
    assert store.load_tgp("ULP", days[0]) == {days[0]: 187.0, days[1]: 188.5}
    assert store.load_tgp("ULP", days[1]) == {days[1]: 188.5} and store.load_tgp("LPG", days[0]) == {}

    assert not store.is_ingested("october")
    store.mark_ingested("october", 30703)
    assert store.is_ingested("october")

    assert store.kv_get("alerted_phase") is None
    store.kv_set("alerted_phase", "low")
    store.kv_set("alerted_phase", "hike")
    assert store.kv_get("alerted_phase") == "hike"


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


def test_rows_are_compared_in_time_order():
    assert store.add_changes([row(6, 189.9), row(5, 189.9)], "api") == 1
    assert store.add_changes([row(3, 189.9)], "api") == 1  # a later row isn't what it repeats
    assert stored() == [row(3, 189.9), row(5, 189.9)]


def test_only_the_same_station_and_fuel_can_repeat_a_price():
    rows = [row(0, 189.9), row(1, 189.9, fuel=12), row(2, 189.9, site=2)]
    assert store.add_changes(rows, "api") == 3


def test_csv_rows_are_all_stored_and_can_be_repeated():
    assert store.add_changes([row(0, 189.9), row(1, 189.9)], "csv") == 2
    assert store.add_changes([row(2, 189.9), row(9, 179.9)], "api") == 1
    assert stored() == [row(0, 189.9), row(1, 189.9), row(9, 179.9)]


def store_raw(rows, source="api"):
    """Store every row, as add_changes did before it left out repeats."""
    with store.connect() as c:
        c.executemany(f"INSERT OR IGNORE INTO price_changes VALUES (?,?,?,?,'{source}')", rows)


def random_history(seed, days=150, sites=30):
    """Stations that confirm their price every day or two and seldom change it,
    some of them for months. The first weeks are from the CSVs."""
    rng = random.Random(seed)
    csv, api = [], []
    for site in range(sites):
        for fuel in (2, 12):
            day, cents, often = rng.random(), 180.0, rng.choice((0, 0.02, 0.2, 0.6))
            while day < days:
                (csv if day < 40 else api).append(row(day, cents, site, fuel))
                day += rng.uniform(0.01, 2)
                if rng.random() < often:
                    cents = rng.choice((170.0, 180.0, 190.0, 215.0))
    return csv, api


@pytest.mark.parametrize("seed", range(3))
def test_compact_changes_nothing_but_the_number_of_rows(seed):
    csv, api = random_history(seed)
    store_raw(csv, "csv")
    store_raw(api)
    days = [START.date() + timedelta(days=d) for d in range(1, 151)]
    times = [START + timedelta(days=d) for d in range(41, 151, 7)]

    def results():
        changes = store.load_changes(2, START)
        shares = [
            analysis.hike_in_progress([c for c in changes if c[1] <= t.strftime(store.TS_FORMAT)], t) for t in times
        ]
        return analysis.daily_stats(changes, days, set(days)), shares

    before, rows = results(), len(stored())
    removed = store.compact()
    assert removed > len(api) / 2 and len(stored()) == rows - removed
    assert results() == before
    assert len(before[0]) == 150 and any(share for share, _, _ in before[1])
    assert set(csv) <= set(stored())
    assert store.compact() == 0


def test_compact_keeps_the_same_rows_as_storing_them_now(tmp_path, monkeypatch):
    csv, api = random_history(1)
    store_raw(csv, "csv")
    store_raw(api)
    store.compact()
    compacted = stored()
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "fresh.db"))
    store.init()
    store.add_changes(csv, "csv")
    api.sort(key=lambda r: r[2])
    for i in range(0, len(api), 100):
        store.add_changes(api[i:i + 100], "api")
    assert stored() == compacted


def test_a_price_that_never_changes_still_counts():
    for day in range(201):
        store.add_changes([row(day, 189.9, site=s) for s in range(30)], "api")
    assert len(stored()) == 30 * 29  # once a week
    days = [START.date() + timedelta(days=d) for d in range(201)]
    stats = analysis.daily_stats(store.load_changes(2, START), days, set(days))
    assert [s.n for s in stats] == [30] * 201
