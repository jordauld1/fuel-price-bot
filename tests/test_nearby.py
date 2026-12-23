"""Tests for finding stations around a suburb (no network, no Discord)."""

import pytest

import nearby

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
