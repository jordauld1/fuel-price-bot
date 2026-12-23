"""Tests for finding stations around a suburb, and /fuel-near (no network, no Discord)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import fuel_bot
import nearby
from test_fuel_bot import fake_interaction, price, uses_until_cooldown

CBD = (-27.4705, 153.0260)
AIRPORT = (-27.3842, 153.1175)
KM_NORTH = 1 / 111.195  # degrees of latitude in a kilometre


def north(km, start=CBD):
    return start[0] + km * KM_NORTH, start[1]


def site(site_id, suburb, point):
    return {"S": site_id, "G1": suburb, "Lat": point[0], "Lng": point[1]}


def test_distance():
    assert 12 < nearby.distance_km(CBD, AIRPORT) < 14
    assert nearby.distance_km(CBD, AIRPORT) == nearby.distance_km(AIRPORT, CBD)
    assert nearby.distance_km(CBD, CBD) == 0
    assert nearby.distance_km(CBD, (-33.8688, 151.2093)) == pytest.approx(732, abs=3)  # Sydney
    assert nearby.distance_km(CBD, north(5)) == pytest.approx(5, abs=0.001)


def test_suburb_centre_is_amid_its_stations():
    sites = [
        site(1, 10, (-27.40, 153.00)), site(2, 10, (-27.42, 153.02)), site(3, 10, (-27.44, 153.10)),
        site(4, 20, CBD),
        site(5, 20, (None, None)), site(6, 20, (0, 0)), {"S": 7, "G1": 20},  # don't say where they are
        site(8, 30, (None, None)), site(9, None, CBD),
    ]
    centres = nearby.suburb_centres(sites)
    assert list(centres) == [10, 20]
    assert centres[10] == pytest.approx((-27.42, 153.04)) and centres[20] == CBD


def station(name, price, km):
    return {"name": name, "price": price, "position": None if km is None else north(km)}


def test_cheapest_first_and_then_nearest():
    stations = [
        station("near", 189.9, 0.5), station("far", 179.9, 4), station("cheapest", 178.9, 3),
        station("closer", 179.9, 1), station("too far", 150.0, 6), station("unknown", 150.0, None),
    ]
    found = nearby.within(stations, CBD, 5)
    assert [s["name"] for s in found] == ["cheapest", "closer", "far", "near"]
    assert [round(s["km"], 2) for s in found] == [3, 1, 4, 0.5]
    assert "km" not in stations[0]


def test_radius_includes_its_edge():
    stations = [station("edge", 180.0, 5)]
    km = nearby.distance_km(CBD, north(5))
    assert len(nearby.within(stations, CBD, km)) == 1
    assert nearby.within(stations, CBD, km - 0.001) == []


def test_nothing_in_range():
    assert nearby.within([], CBD, 5) == []
    assert nearby.within([station("far", 180.0, 30)], CBD, 25) == []


REGIONS = [
    {"GeoRegionLevel": level, "GeoRegionId": i, "Name": name} for level, i, name in (
        (1, 10, "Paddington"), (1, 11, "Red Hill"), (1, 12, "Ashgrove"), (1, 900, "Paddington"),  # 900: in Sydney
        (2, 1, "Brisbane"), (3, 10, "Queensland"),
    )
]


def api_site(site_id, suburb, km):
    return site(site_id, suburb, north(km)) | {"N": f"Station {site_id}", "A": f"{site_id} Some St", "B": 5}


@pytest.fixture
def api(monkeypatch):
    """A fuel API with stations 1-7 at 0-6 km north of the CBD, 1 cent cheaper with each km."""
    api = SimpleNamespace(
        sites=[api_site(1, 10, 0)] + [api_site(s, 11, s - 1) for s in range(2, 8)],
        prices=[price(s, 191 - s, changed="2020-01-05T01:00:00" if s == 6 else None) for s in range(1, 8)],
    )

    async def api_get(path, params=None):
        return {
            "Brands": [{"BrandId": 5, "Name": "BP"}],
            "Fuels": [{"FuelId": 2, "Name": "Unleaded"}, {"FuelId": 3, "Name": "Diesel"}],
            "GeographicRegions": REGIONS, "S": api.sites, "SitePrices": api.prices,
        }

    monkeypatch.setattr(fuel_bot, "api_get", api_get)
    for name in ("ALL_BRANDS", "ALL_FUEL_TYPES", "SUBURB_NAMES", "_price_cache", "_price_fetches"):
        monkeypatch.setattr(fuel_bot, name, {})
    monkeypatch.setattr(fuel_bot, "ALL_REGIONS", [])
    return api


def refresh(names=True, stations=True):
    if names:
        asyncio.run(fuel_bot.load_reference_data())
    if stations:
        asyncio.run(fuel_bot.fetch_prices(fuel_bot.DEFAULT_REGION_LEVEL, fuel_bot.DEFAULT_REGION_ID, fresh=True))


def fuel_near(*args, **options):
    interaction = fake_interaction()
    asyncio.run(fuel_bot.fuel_near_command.callback(interaction, *args, **options))
    return interaction.followup.send.call_args.kwargs["embed"]


def test_suburbs_are_those_with_a_station_in_the_region(api):
    refresh()
    assert fuel_bot.region_suburbs() == {10: "Paddington", 11: "Red Hill"}
    shown = asyncio.run(fuel_bot.suburb_autocomplete(None, "ed"))
    assert [(c.name, c.value) for c in shown] == [("Red Hill", "11")]
    api.sites = [api_site(1, 12, 0)]  # stations and names refresh on their own
    refresh(names=False)
    assert fuel_bot.region_suburbs() == {12: "Ashgrove"}
    assert [r["Name"] for r in fuel_bot.ALL_REGIONS] == ["Brisbane"]


@pytest.mark.parametrize("suburb", ["10", "Paddington", "padd"])
def test_fuel_near_lists_the_cheapest_with_distances(api, suburb):
    refresh()
    embed = fuel_near(suburb)
    assert embed.title == "📍 Unleaded near Paddington"
    summary, _, *lines = embed.description.splitlines()
    assert summary == (
        "Cheapest of 6 stations within 5 km: 185.0¢ (unchanged since 5 Jan 2020), "
        "2.0¢ under the Brisbane median of 187.0¢."
    )
    assert lines[:3] == [
        "🥇 **185.0 ¢/L** — BP, 5.0 km (unchanged since 5 Jan 2020)", "  Station 6, 6 Some St",
        "🥈 **186.0 ¢/L** — BP, 4.0 km",
    ]
    assert [line.strip() for line in lines[1::2]] == [f"Station {s}, {s} Some St" for s in (6, 5, 4, 3, 2)]


def test_fuel_near_uses_the_chosen_fuel_and_radius_and_real_prices_only(api):
    api.prices = [
        price(s, cents, fuel=fuel, changed=None)
        for s, cents, fuel in ((1, 180.0, 2), (1, 199.9, 3), (2, 999.9, 3), (4, 189.9, 3), (7, 150.0, 3))
    ]
    refresh()
    embed = fuel_near("Paddington", fuel_type="diesel", radius=2)
    assert embed.title == "📍 Diesel near Paddington"
    assert embed.description.splitlines()[0] == (
        "The only station within 2 km: 199.9¢, 10.0¢ over the Brisbane median of 189.9¢."
    )
    embed = fuel_near("Paddington", fuel_type="diesel", radius=3)
    assert "Cheapest of 2 stations within 3 km: 189.9¢, the same as the Brisbane median" in embed.description


def test_fuel_near_says_when_nothing_is_in_range(api):
    api.prices = [price(7, 180.0)]
    refresh()
    assert "within 5 km of Paddington has a price for Unleaded. Try a bigger radius." in fuel_near("10").description
    api.prices = []
    refresh()
    assert "Try another suburb." in fuel_near("10", radius=25).description


@pytest.mark.parametrize("loaded, suburb, says", [
    (True, "Ashgrove", "“Ashgrove” is. Pick one of the suggestions, or try a neighbouring one: only those with a"),
    (True, "900", "neighbouring"), (True, "4064", "neighbouring"),
    (False, "Paddington", "still loading"), (False, "10", "still loading"),
])
def test_unknown_suburb_is_answered_privately(api, loaded, suburb, says):
    if loaded:
        refresh()
    interaction = fake_interaction()
    with pytest.raises(fuel_bot.UnknownOption, match=says):
        asyncio.run(fuel_bot.fuel_near_command.callback(interaction, suburb))
    interaction.response.defer.assert_not_awaited()  # it would make the reply public


def test_fuel_near_reports_a_failed_fetch(api, monkeypatch):
    refresh()
    monkeypatch.setattr(fuel_bot, "fetch_prices", AsyncMock(side_effect=RuntimeError("down")))
    assert fuel_near("Paddington").title == "❌ Error"


def test_fuel_near_has_the_same_limit_as_the_other_commands():
    assert uses_until_cooldown(fuel_bot.fuel_near_command) == (5, 60)
