"""
Finding stations around a suburb. Pure functions: no I/O, no Discord.

The API gives each station coordinates and the id of its suburb, but suburbs
have no position of their own, so a suburb is placed amid its stations.
"""

import math

Point = tuple[float, float]  # latitude, longitude in degrees

EARTH_RADIUS_KM = 6371.0


def position(site: dict) -> Point | None:
    """Where a site from the API is, or None if it doesn't say."""
    lat, lng = site.get("Lat"), site.get("Lng")
    return (lat, lng) if lat and lng else None  # 0 is no place in Queensland


def distance_km(a: Point, b: Point) -> float:
    """Distance in a straight line over the ground (haversine formula)."""
    lat_a, lng_a, lat_b, lng_b = map(math.radians, (*a, *b))
    h = (
        math.sin((lat_b - lat_a) / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin((lng_b - lng_a) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))


def suburb_centres(sites: list[dict]) -> dict[int, Point]:
    """The mean position of each suburb's stations, by suburb id."""
    points: dict[int, list[Point]] = {}
    for s in sites:
        point = position(s)
        if point and s.get("G1") is not None:
            points.setdefault(s["G1"], []).append(point)
    return {
        suburb: (sum(lat for lat, _ in ps) / len(ps), sum(lng for _, lng in ps) / len(ps))
        for suburb, ps in points.items()
    }


def within(stations: list[dict], centre: Point, radius_km: float) -> list[dict]:
    """The stations in range, cheapest first and then nearest, with the distance
    from `centre` added as "km". They need a "price" and a "position"."""
    found = [
        s | {"km": distance_km(centre, s["position"])}
        for s in stations if s["position"] is not None
    ]
    found = [s for s in found if s["km"] <= radius_km]
    return sorted(found, key=lambda s: (s["price"], s["km"]))
