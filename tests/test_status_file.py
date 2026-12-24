"""Tests for the status file, which other programs on the same machine can read."""

import asyncio
import json
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import fuel_bot
import status_file
from analysis import CycleStatus, DayStat
from conftest import price

NOW = datetime(2026, 12, 24, 5, 15, tzinfo=timezone.utc)
CENTRE = (-27.40, 153.03)


def cycle(phase, reason="", **facts):
    return CycleStatus(phase=phase, reason=reason, latest=DayStat(date(2026, 12, 24), 30, 170.0, 160.0), **facts)


@pytest.mark.parametrize("status, action", [
    (cycle("hike"), "fill"), (cycle("low"), "fill"), (cycle("falling"), "wait"),
    (cycle("falling", early_warning=True), "fill"),  # an early sign overrules advice to wait
    (cycle("unclear", "suspended", early_warning=True), "fill"),
    (cycle("unclear", "suspended"), "none"), (cycle("unclear", "volatile"), "none"), (cycle("unclear", "no-wholesale"), "none"),
    (cycle("unclear", "suspended", outlook="easing"), "wait"),
    (cycle("unclear", "suspended", outlook="rising"), "none"),  # only "reasonable" to fill up, not a reason to hurry
    (cycle("unknown", "no-trend"), "none"), (cycle("unknown", "no-data"), "none"),
])
def test_action(status, action):
    assert status_file.cycle_facts(status)["action"] == action


def test_a_regular_cycle_has_its_day():
    facts = status_file.cycle_facts(cycle("falling", days_since_hike=20, days_without_hike=20, typical_length=42, est_low_in_days=6))
    assert facts == {"action": "wait", "phase": "falling", "reason": "", "outlook": None, "earlySign": False,
                     "lowInDays": 6, "day": 20, "typicalDays": 42, "quietDays": 20}


@pytest.mark.parametrize("status", [
    cycle("unclear", "suspended", days_since_hike=222, days_without_hike=222, typical_length=42),
    cycle("unknown", "no-trend", days_since_hike=3, days_without_hike=3, typical_length=42),
    cycle("falling", days_since_hike=None, days_without_hike=20, typical_length=42),  # a gap may hide a hike
    cycle("falling", days_since_hike=20, days_without_hike=20, typical_length=None),
])
def test_no_day_without_a_cycle_to_count_in(status):
    facts = status_file.cycle_facts(status)
    assert facts["day"] is None and facts["typicalDays"] is None
    assert facts["quietDays"] == status.days_without_hike


def test_write_replaces_the_file_and_leaves_nothing_behind(tmp_path):
    path = tmp_path / "public" / "status.json"  # the folder is made if it isn't there
    status_file.write(str(path), {"n": 1})
    status_file.write(str(path), {"n": 2, "area": "Mount Ömega"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"n": 2, "area": "Mount Ömega"}
    assert os.listdir(path.parent) == ["status.json"]


def test_a_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "status.json"
    status_file.write(str(path), {"n": 1})
    monkeypatch.setattr(status_file.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        status_file.write(str(path), {"n": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"n": 1}
    assert os.listdir(tmp_path) == ["status.json"]


# ---- what the bot puts in it ----

def site(site_id, name, km_north=0.0, suburb=7, brand=5):
    return {"S": site_id, "N": name, "A": f"{site_id} Some St", "B": brand, "G1": suburb,
            "Lat": CENTRE[0] + km_north / 111.2, "Lng": CENTRE[1]}


SITES = [site(1, "Near"), site(2, "Far", km_north=30, suburb=8), site(3, "Dear"), site(4, "Close", km_north=2)]


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """The bot with a set cycle, a stopped clock, and the file in a temp folder."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    path = tmp_path / "public" / "status.json"
    monkeypatch.setattr(fuel_bot, "datetime", Clock)
    monkeypatch.setattr(fuel_bot, "STATUS_FILE", str(path))
    monkeypatch.setattr(fuel_bot, "STATUS_SUBURB", "")
    monkeypatch.setattr(fuel_bot, "STATUS_RADIUS_KM", 5)
    monkeypatch.setattr(fuel_bot, "ALL_FUEL_TYPES", {2: "Unleaded", 3: "Diesel"})
    monkeypatch.setattr(fuel_bot, "ALL_BRANDS", {5: "BP"})
    monkeypatch.setattr(fuel_bot, "SUBURB_NAMES", {7: "Middleton", 8: "Farville"})
    monkeypatch.setattr(fuel_bot, "build_cycle", lambda fuel_id: (cycle("unclear", "suspended", days_without_hike=222), None))
    key = (fuel_bot.DEFAULT_REGION_LEVEL, fuel_bot.DEFAULT_REGION_ID)
    monkeypatch.setattr(fuel_bot, "_price_cache", {key: (0, (SITES, []))})
    changed = "2026-12-23T01:00:00"
    prices = [price(1, 165.9, changed=changed), price(2, 160.0, changed=changed), price(3, 179.9, changed=changed),
              price(4, 164.5, changed=changed), price(1, 150.0, fuel=3, changed=changed)]

    def write(prices=prices):
        asyncio.run(fuel_bot.write_status(SITES, prices))
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    return SimpleNamespace(write=write, path=path, prices=prices)


def test_the_whole_region_when_no_suburb_is_set(bot):
    data = bot.write()
    assert data["updated"] == "2026-12-24T05:15:00Z"
    assert (data["fuel"], data["area"], data["radiusKm"]) == ("Unleaded", fuel_bot.DEFAULT_REGION_NAME, None)
    assert data["cheapest"][0] == {"price": 160.0, "brand": "BP", "station": "Far", "address": "2 Some St", "km": None}
    assert [s["price"] for s in data["cheapest"]] == [160.0, 164.5, 165.9]
    assert data["cycle"]["quietDays"] == 222


def test_only_stations_near_the_suburb_when_one_is_set(bot, monkeypatch):
    monkeypatch.setattr(fuel_bot, "STATUS_SUBURB", "middleton")
    data = bot.write()
    assert (data["area"], data["radiusKm"]) == ("Middleton", 5)
    assert [s["station"] for s in data["cheapest"]] == ["Close", "Near", "Dear"]
    assert 0 < data["cheapest"][0]["km"] < 5


def test_an_unknown_suburb_falls_back_to_the_region_and_is_logged(bot, monkeypatch, caplog):
    monkeypatch.setattr(fuel_bot, "STATUS_SUBURB", "Atlantis")
    data = bot.write()
    assert (data["area"], data["radiusKm"]) == (fuel_bot.DEFAULT_REGION_NAME, None)
    assert "STATUS_SUBURB" in caplog.text


def test_another_fuel_can_be_listed(bot, monkeypatch):
    monkeypatch.setattr(fuel_bot, "STATUS_FUEL_ID", 3)
    data = bot.write()
    assert data["fuel"] == "Diesel" and [s["price"] for s in data["cheapest"]] == [150.0]


def test_more_fuels_are_listed_after_the_main_one(bot, monkeypatch):
    assert bot.write()["more"] == []
    monkeypatch.setattr(fuel_bot, "STATUS_SUBURB", "middleton")
    monkeypatch.setattr(fuel_bot, "STATUS_MORE_FUEL_IDS", [3, 2, 14])  # the main fuel again is left out
    data = bot.write()
    assert data["fuel"] == "Unleaded" and [s["price"] for s in data["cheapest"]] == [164.5, 165.9, 179.9]
    diesel, nobody_sells = data["more"]
    assert (diesel["fuel"], diesel["area"], diesel["radiusKm"]) == ("Diesel", "Middleton", 5)
    assert [(s["price"], s["station"]) for s in diesel["cheapest"]] == [(150.0, "Near")]
    assert nobody_sells["cheapest"] == []


@pytest.mark.parametrize("fuel_id, has_cycle", [(2, True), (12, True), (5, True), (8, True), (3, False), (14, False), (4, False)])
def test_petrol_prices_never_give_advice_about_another_kind_of_fuel(bot, monkeypatch, fuel_id, has_cycle):
    monkeypatch.setattr(fuel_bot, "STATUS_FUEL_ID", fuel_id)
    assert (bot.write()["cycle"] is not None) == has_cycle


def test_a_diesel_cycle_is_for_diesel(bot, monkeypatch):
    monkeypatch.setattr(fuel_bot, "CYCLE_FUEL_ID", 3)
    assert bot.write()["cycle"] is None
    monkeypatch.setattr(fuel_bot, "STATUS_FUEL_ID", 3)
    assert bot.write()["cycle"] is not None


def test_a_price_that_has_not_moved_for_a_month_is_not_the_cheapest(bot):
    stale = price(2, 120.0, changed="2026-11-20T01:00:00")
    assert bot.write([stale, bot.prices[0]])["cheapest"][0]["price"] == 165.9
    undated = price(2, 120.0, changed=None)
    assert bot.write([undated, bot.prices[0]])["cheapest"][0]["price"] == 165.9


def test_no_prices_leaves_the_last_file_to_grow_old(bot):
    before = bot.write()
    assert bot.write([]) == before


def test_trouble_with_the_file_never_stops_the_snapshot_or_the_alert(bot, monkeypatch, caplog):
    alert, record = AsyncMock(), AsyncMock(return_value=0)
    monkeypatch.setattr(fuel_bot, "fetch_prices", AsyncMock(return_value=(SITES, bot.prices)))
    monkeypatch.setattr(fuel_bot, "record_snapshot", record)
    monkeypatch.setattr(fuel_bot, "maybe_send_cycle_alert", alert)
    monkeypatch.setattr(fuel_bot.status_file, "write", lambda *_: (_ for _ in ()).throw(PermissionError("read-only")))
    asyncio.run(fuel_bot.snapshot_loop())
    assert record.await_count == 1 and alert.await_count == 1
    assert "Status file" in caplog.text


def test_trouble_with_the_alert_does_not_stop_the_file(bot, monkeypatch):
    monkeypatch.setattr(fuel_bot, "fetch_prices", AsyncMock(return_value=(SITES, bot.prices)))
    monkeypatch.setattr(fuel_bot, "record_snapshot", AsyncMock(return_value=0))
    monkeypatch.setattr(fuel_bot, "maybe_send_cycle_alert", AsyncMock(side_effect=RuntimeError("Discord is down")))
    asyncio.run(fuel_bot.snapshot_loop())
    assert bot.path.exists()
