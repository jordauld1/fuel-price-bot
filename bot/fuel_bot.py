"""
Brisbane Fuel Price Discord Bot
Slash commands for querying QLD fuel prices on demand,
plus a scheduled daily alert.

Commands:
  /fuel           - Best prices (default: Brisbane, major brands, top 3)
  /fuel-near      - Cheapest stations around a suburb
  /fuel-cycle     - Where we are in the price cycle, and whether to buy now
  /fuel-chart     - Price history chart
  /fuel-now       - Trigger the daily alert immediately
  /fuel-regions   - List available regions
  /fuel-types     - List available fuel types
  /fuel-brands    - List available brands
"""

import asyncio
import math
import os
import re
import logging
import statistics
from collections import Counter
from datetime import date, datetime, time, timezone, timedelta
from time import monotonic

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import analysis
import charts
import nearby
import sources
import status_file
import store

# Before the settings are read, so a bad one can be reported.
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("fuelbot")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _env_int(name: str, default: int) -> int:
    """A whole-number setting. Blank means the default: docker-compose passes
    variables that aren't set as blank."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        # The value isn't logged, in case a token was pasted on the wrong line.
        log.warning("%s isn't a whole number, using %d", name, default)
        return default


DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
FPQ_TOKEN = os.environ["FPQ_SUBSCRIBER_TOKEN"]
FPQ_BASE = os.environ.get(
    "FPQ_API_BASE", "https://fppdirectapi-prod.fuelpricesqld.com.au"
)
DEFAULT_REGION_LEVEL = _env_int("FPQ_GEO_REGION_LEVEL", 2)
DEFAULT_REGION_ID = _env_int("FPQ_GEO_REGION_ID", 1)
DEFAULT_REGION_NAME = os.environ.get("FPQ_DEFAULT_REGION_NAME", "Brisbane")

# Channel ID for the daily scheduled alert (right-click channel > Copy Channel ID)
DAILY_CHANNEL_ID = _env_int("DISCORD_CHANNEL_ID", 0)  # 0 = no scheduled posts

# Hour to send daily alert (in AEST, 24h format)
DAILY_ALERT_HOUR = _env_int("DAILY_ALERT_HOUR", 7)
if not 0 <= DAILY_ALERT_HOUR <= 23:
    log.warning("DAILY_ALERT_HOUR must be 0 to 23, using 7")
    DAILY_ALERT_HOUR = 7

# Default fuel types for the daily alert
DAILY_FUEL_IDS: set[int] = {2, 12, 5, 8, 3, 19}  # ULP, E10, P95, P98, Diesel, E85

COUNTRY_ID = 21  # Australia

# Price history & cycle tracking
SNAPSHOT_MINUTES = max(5, _env_int("SNAPSHOT_MINUTES", 30))  # go easy on the API
HISTORY_MONTHS = _env_int("HISTORY_MONTHS", 18)
CYCLE_FUEL_ID = _env_int("CYCLE_FUEL_ID", 2)  # Unleaded
# Optional tuning of the calibrated buy zone (share of the typical cycle swing
# above the typical trough margin); see analysis.py for how it's derived.
if os.environ.get("CYCLE_BUY_SLACK", "").strip():
    try:
        analysis.BUY_SLACK = float(os.environ["CYCLE_BUY_SLACK"])
    except ValueError:
        log.warning("CYCLE_BUY_SLACK isn't a number, using %s", analysis.BUY_SLACK)
CYCLE_ALERTS = (os.environ.get("CYCLE_ALERTS", "").strip() or "true").lower() in ("1", "true", "yes")
EARLY_ALERT_DAYS = 14  # at most one early hike alert in this many days
DAILY_CHART_DAYS = _env_int("DAILY_CHART_DAYS", 90)  # 0 disables

# The status file: the cheapest stations and the cycle, for other programs to read.
# It gets a folder of its own, so that can be shared without the database.
STATUS_FILE = os.environ.get("STATUS_FILE", "").strip() or os.path.join(
    os.path.dirname(store.DB_PATH), "public", "status.json"
)
STATUS_SUBURB = os.environ.get("STATUS_SUBURB", "").strip()  # blank = the whole default region
STATUS_RADIUS_KM = max(1, _env_int("STATUS_RADIUS_KM", 5))
STATUS_FUEL_ID = _env_int("STATUS_FUEL_ID", CYCLE_FUEL_ID)
STATUS_MORE_FUEL_IDS = [  # other fuels to list the cheapest stations for, in order
    int(i) for i in re.split(r"[,\s]+", os.environ.get("STATUS_MORE_FUEL_IDS", "")) if i.isdecimal()
]
# Petrol grades go up and down together, so the tracked fuel's cycle does for
# all of them. It says nothing about diesel or LPG.
PETROL_IDS = {2, 12, 5, 8}  # Unleaded, E10, Premium 95, Premium 98

# Which wholesale series each fuel is measured against. E10 is sold off the
# ULP terminal price; premium grades carry their own margins so get none.
TGP_PRODUCT = {2: "ULP", 12: "ULP", 3: "Diesel", 14: "Diesel"}
CYCLE_FUELS = {2: "Unleaded", 12: "E10"}
CHART_FUELS = {2: "Unleaded", 12: "E10", 5: "Premium 95", 8: "Premium 98", 3: "Diesel", 14: "Premium Diesel"}

AEST = timezone(timedelta(hours=10))

# ---------------------------------------------------------------------------
# Brand / Fuel lookups (loaded from API on startup, seeded with known IDs)
# ---------------------------------------------------------------------------

MAJOR_BRAND_IDS: set[int] = {
    5,        # BP
    20,       # Shell
    3421066,  # Ampol
    2,        # Caltex
    3421073,  # EG Ampol
    113,      # 7-Eleven
    23,       # United
    5094,     # Puma Energy
    3421193,  # Reddy Express
}

# Populated on startup from API
ALL_BRANDS: dict[int, str] = {}
ALL_FUEL_TYPES: dict[int, str] = {}
ALL_REGIONS: list[dict] = []  # level 2 QLD regions
# All of Australia's suburbs, by id. Names repeat, so go by a station's suburb id.
SUBURB_NAMES: dict[int, str] = {}

# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

_session: aiohttp.ClientSession | None = None


async def get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            headers={
                "Authorization": f"FPDAPI SubscriberToken={FPQ_TOKEN}",
                "Content-Type": "application/json",
            }
        )
    return _session


# Separate session for public data sources, so the FPQ subscriber token in
# the default headers is never sent to third parties.
_public_session: aiohttp.ClientSession | None = None


async def get_public_session() -> aiohttp.ClientSession:
    global _public_session
    if _public_session is None or _public_session.closed:
        _public_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
    return _public_session


def _token_refused(e: Exception) -> bool:
    return isinstance(e, aiohttp.ClientResponseError) and e.status in (401, 403)


async def api_get(path: str, params: dict | None = None, attempts: int = 3) -> dict:
    session = await get_session()
    params = params or {}
    params["countryId"] = str(COUNTRY_ID)
    for attempt in range(1, attempts + 1):
        try:
            async with session.get(
                f"{FPQ_BASE}{path}", params=params, timeout=aiohttp.ClientTimeout(total=60)
            ) as resp:
                resp.raise_for_status()
                return await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            if _token_refused(e):
                log.error("The fuel API refused access (HTTP %d): check FPQ_SUBSCRIBER_TOKEN", e.status)
                raise
            if attempt == attempts:
                raise
            log.warning("API %s failed (attempt %d/%d), retrying", path, attempt, attempts)
            await asyncio.sleep(5 * attempt)


class RetryPace:
    """Minutes until a loop should run again. After a failure it tries again
    soon, then less and less often: a source that has gone for good shouldn't
    be asked every few minutes forever."""

    LONGEST = 12 * 60

    def __init__(self, normal: int, first_retry: int):
        self.normal = normal
        self.first_retry = self._retry = first_retry

    def next_wait(self, ok: bool) -> int:
        if ok:
            self._retry = self.first_retry
            return self.normal
        wait, self._retry = self._retry, min(self._retry * 2, self.LONGEST)
        return wait


async def load_reference_data():
    """Load brands, fuel types, and regions from API."""
    global ALL_BRANDS, ALL_FUEL_TYPES, ALL_REGIONS

    brands_data = await api_get("/Subscriber/GetCountryBrands")
    ALL_BRANDS.clear()
    for b in brands_data.get("Brands", []):
        ALL_BRANDS[b["BrandId"]] = b["Name"]
    log.info("Loaded %d brands", len(ALL_BRANDS))

    fuels_data = await api_get("/Subscriber/GetCountryFuelTypes")
    ALL_FUEL_TYPES.clear()
    for f in fuels_data.get("Fuels", []):
        ALL_FUEL_TYPES[f["FuelId"]] = f["Name"]
    log.info("Loaded %d fuel types", len(ALL_FUEL_TYPES))

    regions_data = await api_get("/Subscriber/GetCountryGeographicRegions")
    ALL_REGIONS.clear()
    for r in regions_data.get("GeographicRegions", []):
        if r["GeoRegionLevel"] == 2 and r["GeoRegionId"] <= 60:
            ALL_REGIONS.append(r)
    ALL_REGIONS.sort(key=lambda x: x["Name"])
    SUBURB_NAMES.clear()
    for r in regions_data.get("GeographicRegions", []):
        if r["GeoRegionLevel"] == 1:
            SUBURB_NAMES[r["GeoRegionId"]] = r["Name"]
    log.info("Loaded %d QLD regions and %d suburb names", len(ALL_REGIONS), len(SUBURB_NAMES))


_reference_pace = RetryPace(normal=24 * 60, first_retry=5)


@tasks.loop(hours=24)
async def reference_loop():
    """Loads the names daily, sooner after a failure. Until they have loaded,
    prices show fallback names ("Brand 5")."""
    ok = False
    try:
        await load_reference_data()
        ok = True
    except Exception as e:
        if not _token_refused(e):  # api_get has already said so
            log.exception("Loading brands, fuel types and regions failed")
    reference_loop.change_interval(minutes=_reference_pace.next_wait(ok))


PRICE_CACHE_SECONDS = 5 * 60
# Both keyed by (region level, region id).
_price_cache: dict[tuple[int, int], tuple[float, tuple[list[dict], list[dict]]]] = {}
_price_fetches: dict[tuple[int, int], asyncio.Task] = {}


async def fetch_prices(
    region_level: int, region_id: int, *, fresh: bool = False
) -> tuple[list[dict], list[dict]]:
    """Site details and prices for a region, up to 5 minutes old unless `fresh`.
    The lists are shared between callers, so don't change them."""
    region = (region_level, region_id)
    if not fresh and region in _price_cache:
        fetched, result = _price_cache[region]
        if monotonic() - fetched < PRICE_CACHE_SECONDS:
            return result
    if region not in _price_fetches:
        _price_fetches[region] = asyncio.create_task(_fetch_prices(region))
    # Shielded, so one caller giving up doesn't cancel it for the others.
    return await asyncio.shield(_price_fetches[region])


async def _fetch_prices(region: tuple[int, int]) -> tuple[list[dict], list[dict]]:
    params = {"geoRegionLevel": str(region[0]), "geoRegionId": str(region[1])}
    try:
        sites_data = await api_get("/Subscriber/GetFullSiteDetails", params)
        prices_data = await api_get("/Price/GetSitesPrices", params)
        result = sites_data.get("S", []), prices_data.get("SitePrices", [])
        _price_cache[region] = (monotonic(), result)
        return result
    finally:
        del _price_fetches[region]


# ---------------------------------------------------------------------------
# Price processing
# ---------------------------------------------------------------------------


OLD_PRICE_DAYS = 30


def changed_at(price: dict) -> datetime | None:
    """When a price last changed (UTC), or None if the API's date can't be read."""
    try:
        return datetime.fromisoformat(price["TransactionDateUtc"][:19])
    except (KeyError, TypeError, ValueError):
        return None


def age_note(changed: datetime | None) -> str:
    """Points out a price that hasn't moved for a while. It may well still be
    right: the API only dates changes."""
    if changed is None:
        return ""
    now = datetime.now(AEST).replace(tzinfo=None)
    local = changed + sources.AEST_OFFSET
    if now - local <= timedelta(days=OLD_PRICE_DAYS):
        return ""
    year = "" if local.year == now.year else f" {local.year}"
    return f" (unchanged since {local.day} {local:%b}{year})"


def find_best_prices(
    sites: list[dict],
    prices: list[dict],
    *,
    brand_ids: set[int] | None = None,
    fuel_ids: set[int] | None = None,
    top_n: int | None = 3,
) -> dict[str, list[dict]]:
    """
    Find the top N cheapest prices per fuel type.

    Args:
        brand_ids: If set, filter to these brands. None = all brands.
        fuel_ids: If set, filter to these fuel types. None = all types.
        top_n: Number of cheapest stations per fuel type. None = all of them.
    """
    site_map = {}
    for s in sites:
        site_map[s["S"]] = {
            "name": s.get("N", ""),
            "address": s.get("A", ""),
            "brandId": s.get("B"),
            "position": nearby.position(s),
        }

    # Collect all valid prices grouped by fuel type
    by_fuel: dict[str, list[dict]] = {}
    for p in prices:
        site = site_map.get(p["SiteId"])
        if not site:
            continue
        if brand_ids is not None and site["brandId"] not in brand_ids:
            continue
        if fuel_ids is not None and p["FuelId"] not in fuel_ids:
            continue

        price_cents = p["Price"] / 10.0
        if not sources.MIN_CENTS <= price_cents <= sources.MAX_CENTS:
            continue

        fuel_name = ALL_FUEL_TYPES.get(p["FuelId"], f"Fuel {p['FuelId']}")
        brand_name = ALL_BRANDS.get(site["brandId"], f"Brand {site['brandId']}")

        entry = {
            "price": price_cents,
            "station": site["name"],
            "brand": brand_name,
            "address": site["address"],
            "position": site["position"],
            "fuelId": p["FuelId"],
            "changed": changed_at(p),
        }

        by_fuel.setdefault(fuel_name, []).append(entry)

    # Sort and take top N per fuel type
    result = {}
    for fuel_name, entries in by_fuel.items():
        entries.sort(key=lambda x: x["price"])
        result[fuel_name] = entries[:top_n]

    return result


# ---------------------------------------------------------------------------
# Embed formatting
# ---------------------------------------------------------------------------

FUEL_EMOJI = {
    2: "⛽", 12: "⛽", 999: "⛽",          # ULP, E10, E10/ULP
    5: "💎", 8: "💎", 13: "💎",            # P95, P98, Premium e5
    3: "🛢️", 6: "🛢️", 14: "🛢️", 1000: "🛢️",  # Diesel variants
    19: "🌿",                               # E85
    4: "🔥",                                # LPG
}

# Display order preference
FUEL_SORT_ORDER = [2, 12, 999, 5, 8, 13, 3, 6, 14, 1000, 19, 4, 11, 16, 21, 22, 23]


# Discord refuses the whole message if either is exceeded.
FIELD_LIMIT = 1024
EMBED_LIMIT = 6000

DATA_SOURCE = "Data: QLD Fuel Price Reporting Scheme"


def station_lines(entries: list[dict], *, medals: bool = True) -> list[str]:
    """Each station's price, brand and address, and how far it is if that's known."""
    lines = []
    for i, e in enumerate(entries):
        medal = "🥇🥈🥉"[i] if medals and i < 3 else ""
        distance = f", {e['km']:.1f} km" if "km" in e else ""
        lines.append(
            f"{medal} **{e['price']:.1f} ¢/L** — {e['brand']}{distance}{age_note(e['changed'])}\n"
            f"  {e['station']}, {e['address']}"
        )
    return lines


def build_price_embed(
    best_prices: dict[str, list[dict]],
    *,
    region_name: str,
    brands_label: str,
    top_n: int,
) -> discord.Embed:
    """Build a Discord embed from best prices. What doesn't fit is left out:
    the dearest stations of a fuel first, then the last fuels."""
    now = datetime.now(AEST)
    date_str = now.strftime("%A, %d %B %Y %I:%M %p")

    if not best_prices:
        return discord.Embed(
            title="⚠️ No Matching Prices",
            description="No prices found for the specified filters.",
            color=0xE17055,
            timestamp=now,
        )

    embed = discord.Embed(
        title=f"🔥 Best Fuel Prices — {region_name}",
        description=f"{brands_label} — {date_str}",
        color=0x00B894,
        timestamp=now,
    )

    embed.set_footer(text=f"{DATA_SOURCE} · shortened to fit")
    shortened = False

    # Sort fuel types by preference
    def sort_key(item):
        fuel_name, entries = item
        fid = entries[0]["fuelId"] if entries else 999
        try:
            return FUEL_SORT_ORDER.index(fid)
        except ValueError:
            return 999

    for fuel_name, entries in sorted(best_prices.items(), key=sort_key):
        emoji = FUEL_EMOJI.get(entries[0]["fuelId"], "⛽") if entries else "⛽"
        lines = station_lines(entries, medals=top_n > 1)
        while len("\n".join(lines)) > FIELD_LIMIT:
            lines.pop()
            shortened = True
        name, value = f"{emoji} {fuel_name}", "\n".join(lines)
        if len(embed) + len(name) + len(value) > EMBED_LIMIT:
            shortened = True
            break
        embed.add_field(name=name, value=value, inline=False)

    if not shortened:
        embed.set_footer(text=DATA_SOURCE)
    return embed


NEAR_TOP = 5
NEAR_MAX_KM = 25


def build_near_embed(
    stations: list[dict], centre: nearby.Point, *, suburb: str, fuel_name: str, radius: int
) -> discord.Embed:
    """The cheapest stations around a suburb. `stations` are all those in the
    region with that fuel, to compare with."""
    found = nearby.within(stations, centre, radius)
    if not found:
        hint = "a bigger radius" if radius < NEAR_MAX_KM else "another suburb"
        return discord.Embed(
            title="⚠️ No Stations in Range",
            description=f"No station within {radius} km of {suburb} has a price for {fuel_name}. Try {hint}.",
            color=0xE17055,
        )
    best = found[0]["price"]
    median = round(statistics.median(s["price"] for s in stations), 1)
    gap = f"{abs(best - median):.1f}¢ {'under' if best < median else 'over'}" if best != median else "the same as"
    which = f"Cheapest of {len(found)} stations" if len(found) > 1 else "The only station"
    summary = (
        f"{which} within {radius} km: {best:.1f}¢{age_note(found[0]['changed'])}, "
        f"{gap} the {DEFAULT_REGION_NAME} median of {median:.1f}¢."
    )
    embed = discord.Embed(
        title=f"📍 {fuel_name} near {suburb}",
        description="\n".join([summary, "", *station_lines(found[:NEAR_TOP])]),
        color=0x00B894,
        timestamp=datetime.now(AEST),
    )
    embed.set_footer(text=f"Straight-line distances from the middle of the suburb's stations · {DATA_SOURCE}")
    return embed


# ---------------------------------------------------------------------------
# Region, brand and fuel options: suggestions, and reading what was entered
# ---------------------------------------------------------------------------


def fuel_names() -> dict[int, str]:
    """Fuel types to choose from, without the API's composite ones."""
    return {fid: name for fid, name in ALL_FUEL_TYPES.items() if fid not in (999, 1000)}


class UnknownOption(app_commands.AppCommandError):
    """Raised before a command's first response; the message is for the user."""


def resolve_option(kind: str, text: str, names: dict[int, str], see: str | None = None) -> tuple[int, str]:
    """(id, name) for an option. Discord sends the id when a suggestion was
    picked, and otherwise whatever was typed: a name or a unique part of one.
    `see` is the command that lists the names, if there is one."""
    wanted = text.strip().lower()
    if wanted.isdecimal() and (int(wanted) in names or not names):  # no names: they haven't loaded yet
        return int(wanted), names.get(int(wanted), f"{kind.capitalize()} {int(wanted)}")
    found = [i for i, name in names.items() if name.lower() == wanted]
    found = found or [i for i, name in names.items() if wanted in name.lower()]
    if len(found) != 1:
        other = f"see {see} for the names" if see else "try a neighbouring one: only those with a station are listed"
        raise UnknownOption(
            f"I couldn't tell which {kind} “{text[:50]}” is. Pick one of the suggestions, or {other}."
        )
    return found[0], names[found[0]]


def resolve_region(text: str | None) -> tuple[int, int, str]:
    """(level, id, name) of the region to search."""
    if text is None:
        return DEFAULT_REGION_LEVEL, DEFAULT_REGION_ID, DEFAULT_REGION_NAME
    names = {r["GeoRegionId"]: r["Name"] for r in ALL_REGIONS}
    return 2, *resolve_option("region", text, names, "/fuel-regions")  # ALL_REGIONS is level 2 only


def resolve_fuel(text: str | None) -> tuple[set[int] | None, str]:
    """(ids to filter by, text for the embed's label); no filter if none was given."""
    if text is None:
        return None, ""
    fuel_id, name = resolve_option("fuel type", text, fuel_names(), "/fuel-types")
    return {fuel_id}, f" • {name}"


def suburb_centres() -> dict[int, nearby.Point]:
    """Where the default region's suburbs are, by id, going by the latest stations."""
    _, (sites, _) = _price_cache.get((DEFAULT_REGION_LEVEL, DEFAULT_REGION_ID), (0, ([], [])))
    return nearby.suburb_centres(sites)


def region_suburbs() -> dict[int, str]:
    """The default region's suburbs with a station. Worked out when needed, as
    the stations and the names refresh separately."""
    return {i: SUBURB_NAMES[i] for i in suburb_centres() if i in SUBURB_NAMES}


def resolve_suburb(text: str) -> tuple[str, nearby.Point]:
    """(name, centre) of a suburb."""
    names = region_suburbs()
    if not names:
        raise UnknownOption("I'm still loading the suburbs. Try again in a few minutes.")
    suburb_id, name = resolve_option("suburb", text, names)
    return name, suburb_centres()[suburb_id]


async def suburb_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    current_lower = current.lower()
    matches = [
        app_commands.Choice(name=name, value=str(sid))
        for sid, name in sorted(region_suburbs().items(), key=lambda x: x[1])
        if current_lower in name.lower()
    ]
    return matches[:25]


async def region_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    current_lower = current.lower()
    matches = [
        app_commands.Choice(name=r["Name"], value=str(r["GeoRegionId"]))
        for r in ALL_REGIONS
        if current_lower in r["Name"].lower()
    ]
    return matches[:25]


async def fuel_type_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    current_lower = current.lower()
    matches = [
        app_commands.Choice(name=name, value=str(fid))
        for fid, name in sorted(fuel_names().items(), key=lambda x: x[1])
        if current_lower in name.lower()
    ]
    return matches[:25]


async def brand_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    current_lower = current.lower()
    matches = [
        app_commands.Choice(name=name, value=str(bid))
        for bid, name in sorted(ALL_BRANDS.items(), key=lambda x: x[1])
        if current_lower in name.lower()
    ]
    return matches[:25]


# ---------------------------------------------------------------------------
# Price history & cycle tracking
# ---------------------------------------------------------------------------


def build_stats(fuel_id: int, days_back: int):
    """Daily stats for the default region from stored history (blocking)."""
    today = datetime.now(AEST).date()
    start = today - timedelta(days=days_back)
    changes = store.load_changes(
        fuel_id, datetime.combine(start - timedelta(days=analysis.STALE_DAYS), time())
    )
    days = [start + timedelta(days=i) for i in range(days_back + 1)]
    stats = analysis.daily_stats(changes, days, store.covered_days(start))
    product = TGP_PRODUCT.get(fuel_id)
    tgp = store.load_tgp(product, start - timedelta(days=30)) if product else {}
    analysis.attach_tgp(stats, tgp)
    return stats, changes, tgp


def build_cycle(fuel_id: int, chart_days: int = 0):
    """Cycle status (and optionally a chart) for a fuel (blocking)."""
    stats, changes, tgp = build_stats(fuel_id, 400)
    now = datetime.now(AEST).replace(tzinfo=None)
    active_since = (now - timedelta(days=analysis.STALE_DAYS)).strftime("%Y-%m-%d %H:%M")
    share, jumped = 0.0, []
    # The 24h comparison is only meaningful if we've been watching for all of it.
    # After a gap, the price "24h ago" is the last one seen, maybe weeks old.
    since = store.observing_since()
    if since is not None and now - since >= timedelta(hours=24):
        share, _, jumped = analysis.hike_in_progress([c for c in changes if c[1] >= active_since], now)
    status = analysis.cycle_status(stats, now.date(), hike_share=share, tgp_history=tgp)
    status.hike_sites = jumped
    chart = None
    if chart_days and stats:
        window = [s for s in stats if (now.date() - s.day).days <= chart_days]
        if window:
            hike_days = [stats[i].day for i in analysis.find_hikes(stats)]
            chart = charts.render(
                window,
                title=f"{CHART_FUELS.get(fuel_id, 'Fuel')} — {DEFAULT_REGION_NAME}, last {chart_days} days",
                hike_days=[d for d in hike_days if d >= window[0].day],
                buy_margin=status.buy_threshold if fuel_id in CYCLE_FUELS else None,
            )
    return status, chart


def cycle_field_text(st: analysis.CycleStatus) -> str:
    text = f"**{st.emoji} {st.headline}**\n{st.advice()}\n{st.early_note}".rstrip()
    if st.days_since_hike is not None and st.typical_length and st.phase != "unclear":
        text += f"\n-# Day {st.days_since_hike} since the last price hike · typical cycle ~{st.typical_length} days"
    return text


def chart_file(buf) -> discord.File:
    return discord.File(buf, filename="chart.png")


async def record_snapshot(sites: list[dict], prices: list[dict]):
    """Store the current state of every station as price-change rows."""
    site_rows = [
        (s["S"], s.get("N", ""), s.get("B"), s.get("A", ""), s.get("Lat"), s.get("Lng"))
        for s in sites
    ]
    change_rows = []
    for p in prices:
        ts = changed_at(p)
        if ts is None:
            continue
        cents = p["Price"] / 10.0
        if sources.MIN_CENTS <= cents <= sources.MAX_CENTS:
            change_rows.append((p["SiteId"], p["FuelId"], sources.utc_to_local(ts), cents))
    await asyncio.to_thread(store.upsert_sites, site_rows)
    added = await asyncio.to_thread(store.add_changes, change_rows, "api")
    if prices:
        now = datetime.now(AEST).replace(tzinfo=None)
        await asyncio.to_thread(store.mark_coverage, [now.date()], "api")
        await asyncio.to_thread(store.note_snapshot, now)
    return added


async def sync_reference_history() -> bool:
    """Refresh sites and wholesale prices, and backfill any newly published open data.
    Returns whether all of it worked."""
    ok = True
    try:
        data = await api_get(
            "/Subscriber/GetFullSiteDetails",
            {"geoRegionLevel": str(DEFAULT_REGION_LEVEL), "geoRegionId": str(DEFAULT_REGION_ID)},
        )
        await record_snapshot(data.get("S", []), [])
    except Exception:
        log.exception("Site refresh failed")
        ok = False
    session = await get_public_session()
    try:
        await sources.refresh_tgp(session, asyncio.to_thread)
    except Exception:
        log.exception("TGP refresh failed")
        ok = False
    try:
        await sources.ingest_open_data(session, HISTORY_MONTHS, asyncio.to_thread)
    except Exception:
        log.exception("Open data backfill failed")
        ok = False
    return ok


def leading_brands(site_ids: list[int], sites: list[dict]) -> str:
    """The brands with the most of these stations, up to three, as "Shell, BP and
    Caltex". One station is no sign of what its brand is doing, so those are left out."""
    brand_of = {s["S"]: s.get("B") for s in sites}
    counts = Counter(brand_of.get(i) for i in site_ids)
    names = [ALL_BRANDS[b] for b, n in counts.most_common() if n > 1 and b in ALL_BRANDS]
    names = [n for n in names if n != "Independent"][:3]  # unrelated stations, not a brand
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else "".join(names)


async def send_cycle_alert(
    channel: discord.abc.Messageable, title: str, text: str, color: int, sites: list[dict], prices: list[dict]
):
    """Post an alert about the cycle, with the cheapest stations right now."""
    embed = discord.Embed(title=title, description=text, color=color, timestamp=datetime.now(AEST))
    best = find_best_prices(sites, prices, fuel_ids={CYCLE_FUEL_ID}, top_n=3)
    for fuel_name, entries in best.items():
        embed.add_field(
            name=f"Cheapest {fuel_name} right now",
            value="\n".join(
                f"**{e['price']:.1f}¢** — {e['brand']}, {e['station']}{age_note(e['changed'])}"
                for e in entries
            ),
            inline=False,
        )
    embed.set_footer(text=f"{CYCLE_FUELS.get(CYCLE_FUEL_ID, '')} cycle alert · {DEFAULT_REGION_NAME}")
    await channel.send(embed=embed)


async def posted_within(days: int, key: str) -> bool:
    """Whether the alert whose date is kept in kv under `key` was posted in the last `days` days."""
    last = await asyncio.to_thread(store.kv_get, key)
    return last is not None and (datetime.now(AEST).date() - date.fromisoformat(last)).days < days


async def maybe_send_early_alert(status: analysis.CycleStatus, sites: list[dict], prices: list[dict]):
    """Post when a hike seems to be starting, at most once in EARLY_ALERT_DAYS.
    `alerted_phase` is left alone, so the hike itself still gets announced."""
    if await posted_within(EARLY_ALERT_DAYS, "early_alert_on"):
        return
    # After an outage, a hike that has been announced may be missing from the
    # data, so stations still catching up with it look like the start of one.
    if await posted_within(analysis.HIKE_REFRACTORY_DAYS, "hike_alert_on"):
        return
    channel = bot.get_channel(DAILY_CHANNEL_ID)
    if not channel:
        return
    brands = leading_brands(status.hike_sites, sites)
    text = (
        f"{status.hike_share:.0%} of stations have jumped in the last 24 hours"
        f"{', led by ' + brands if brands else ''}. When this has happened before, most of the city "
        "has usually followed within about a week. Filling up soon makes sense."
    )
    await send_cycle_alert(channel, "🟠 Early sign of a price hike", text, 0xF39C12, sites, prices)
    await asyncio.to_thread(store.kv_set, "early_alert_on", datetime.now(AEST).date().isoformat())
    log.info("Early hike alert sent")


async def maybe_send_cycle_alert(sites: list[dict], prices: list[dict]):
    """Post once when the cycle enters a buy window or a restoration starts,
    and when one looks to be on its way."""
    if not (CYCLE_ALERTS and DAILY_CHANNEL_ID):
        return
    status, _ = await asyncio.to_thread(build_cycle, CYCLE_FUEL_ID)
    if status.early_warning:
        await maybe_send_early_alert(status, sites, prices)
    if status.phase == "unclear":
        # Silently re-arm, so the first real low or hike after a disrupted
        # stretch always gets announced. A missing wholesale price disrupts
        # only our view of the cycle, so what was announced still stands.
        if status.reason in ("suspended", "volatile"):
            await asyncio.to_thread(store.kv_set, "alerted_phase", "unclear")
        return
    alerted = await asyncio.to_thread(store.kv_get, "alerted_phase")
    recent_hike = await posted_within(analysis.HIKE_REFRACTORY_DAYS, "hike_alert_on")
    if status.phase == "falling" and alerted == "hike" and not recent_hike:
        # That hike is over, so the next one is news even if no low comes first.
        # Not after a low: near the bottom, prices go back and forth between low
        # and falling.
        await asyncio.to_thread(store.kv_set, "alerted_phase", "falling")
    if status.phase not in ("low", "hike") or status.phase == alerted:
        return
    if status.phase == "hike" and alerted == "falling" and not status.median_jumped:
        # Before the low, a tenth of the stations can jump days ahead of the rest:
        # 2-4 days in three cycles of 2025. That's still only an early sign.
        return
    if recent_hike:
        # While a hike spreads, the share of stations jumping can go back and
        # forth over the 10% mark. That's neither a new hike nor a real low. If
        # the hike came to nothing, though, a low that lasts and the next hike
        # still have to be announced once these days are over.
        seen = "hike" if status.phase == "hike" else "unclear"
        await asyncio.to_thread(store.kv_set, "alerted_phase", seen)
        return
    channel = bot.get_channel(DAILY_CHANNEL_ID)
    if not channel:
        return
    color = 0xD63031 if status.phase == "hike" else 0x00B894
    await send_cycle_alert(channel, f"{status.emoji} {status.headline}", status.advice(), color, sites, prices)
    await asyncio.to_thread(store.kv_set, "alerted_phase", status.phase)
    if status.phase == "hike":
        await asyncio.to_thread(store.kv_set, "hike_alert_on", datetime.now(AEST).date().isoformat())
    log.info("Cycle alert sent: %s", status.phase)


def status_stations(sites: list[dict], prices: list[dict], fuel_id: int) -> tuple[str, int | None, list[dict]]:
    """(area, radius in km or None, stations cheapest first) for one fuel in the status file."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # A price nobody has touched for a month may be a closed station's, and the
    # file has no room to say so.
    current = [
        p for p in prices
        if (changed := changed_at(p)) is not None and now - changed <= timedelta(days=OLD_PRICE_DAYS)
    ]
    found = sum(find_best_prices(sites, current, fuel_ids={fuel_id}, top_n=None).values(), [])
    if STATUS_SUBURB:
        try:
            name, centre = resolve_suburb(STATUS_SUBURB)
            return name, STATUS_RADIUS_KM, nearby.within(found, centre, STATUS_RADIUS_KM)
        except UnknownOption as e:
            # Also right after a start, until the names have loaded.
            log.warning("STATUS_SUBURB can't be used yet, listing all of %s: %s", DEFAULT_REGION_NAME, e)
    return DEFAULT_REGION_NAME, None, found


def status_fuel(sites: list[dict], prices: list[dict], fuel_id: int) -> dict:
    area, radius, stations = status_stations(sites, prices, fuel_id)
    return {
        "fuel": ALL_FUEL_TYPES.get(fuel_id, CHART_FUELS.get(fuel_id, "Fuel")),
        "area": area,
        "radiusKm": radius,
        "cheapest": [
            {
                "price": s["price"], "brand": s["brand"], "station": s["station"], "address": s["address"],
                "km": round(s["km"], 1) if "km" in s else None,
            }
            for s in stations[:3]
        ],
    }


async def write_status(sites: list[dict], prices: list[dict]):
    """Update the status file. Never raises: the snapshot and the alerts matter more."""
    if not prices:
        return  # the last file shows its age
    try:
        updated = datetime.now(timezone.utc)
        cycle = None
        if STATUS_FUEL_ID == CYCLE_FUEL_ID or {STATUS_FUEL_ID, CYCLE_FUEL_ID} <= PETROL_IDS:
            status, _ = await asyncio.to_thread(build_cycle, CYCLE_FUEL_ID)
            cycle = status_file.cycle_facts(status)
        await asyncio.to_thread(status_file.write, STATUS_FILE, {
            "updated": f"{updated:%Y-%m-%dT%H:%M:%SZ}",
            **status_fuel(sites, prices, STATUS_FUEL_ID),
            "more": [status_fuel(sites, prices, i) for i in STATUS_MORE_FUEL_IDS if i != STATUS_FUEL_ID],
            "cycle": cycle,
        })
    except Exception:
        log.exception("Status file not written")


@tasks.loop(minutes=SNAPSHOT_MINUTES)
async def snapshot_loop():
    try:
        sites, prices = await fetch_prices(DEFAULT_REGION_LEVEL, DEFAULT_REGION_ID, fresh=True)
        added = await record_snapshot(sites, prices)
        log.info("Snapshot: %d prices, %d new changes", len(prices), added)
        await write_status(sites, prices)
        await maybe_send_cycle_alert(sites, prices)
    except Exception:
        log.exception("Snapshot failed")


_sync_pace = RetryPace(normal=12 * 60, first_retry=30)


@tasks.loop(hours=12)
async def history_sync_loop():
    ok = await sync_reference_history()
    wait = _sync_pace.next_wait(ok)
    if not ok:
        log.warning("History sync incomplete, next try in %d minutes", wait)
    history_sync_loop.change_interval(minutes=wait)
    # Start snapshotting only once history is in place, so the first cycle
    # check doesn't run against an empty database.
    if not snapshot_loop.is_running():
        snapshot_loop.start()


@history_sync_loop.before_loop
async def _before_history_sync():
    await bot.wait_until_ready()


# ---------------------------------------------------------------------------
# Bot setup
# ---------------------------------------------------------------------------

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)
_commands_synced = False


@bot.event
async def on_ready():
    """Runs again whenever Discord drops the session, so everything here has to
    be safe to repeat. Nothing here may depend on the fuel API being up."""
    global _commands_synced
    log.info("Bot ready as %s (ID: %s)", bot.user, bot.user.id)
    await asyncio.to_thread(store.init)

    if not reference_loop.is_running():
        reference_loop.start()

    # Start the daily alert loop
    if DAILY_CHANNEL_ID:
        if not daily_fuel_alert.is_running():
            daily_fuel_alert.start()
            log.info("Daily alert scheduled for %d:00 AEST in channel %s", DAILY_ALERT_HOUR, DAILY_CHANNEL_ID)
    else:
        log.warning("DISCORD_CHANNEL_ID not set — daily alerts disabled")

    # History: sync wholesale + open data first (the initial backfill can take
    # a few minutes); the sync loop then starts live snapshots.
    if not history_sync_loop.is_running():
        history_sync_loop.start()

    if not _commands_synced:
        _commands_synced = True  # set first: a reconnect can land here during the sync
        try:
            synced = await bot.tree.sync()
            log.info("Synced %d slash commands", len(synced))
        except Exception:
            _commands_synced = False
            log.exception("Failed to sync commands")


# ---------------------------------------------------------------------------
# Daily scheduled alert
# ---------------------------------------------------------------------------

async def send_daily_alert(channel: discord.abc.Messageable):
    """Fetch prices and send the daily alert embed to a channel."""
    sites, prices = await fetch_prices(DEFAULT_REGION_LEVEL, DEFAULT_REGION_ID)
    best = find_best_prices(
        sites, prices,
        brand_ids=MAJOR_BRAND_IDS,
        fuel_ids=DAILY_FUEL_IDS,
        top_n=1,
    )
    embed = build_price_embed(
        best,
        region_name=DEFAULT_REGION_NAME,
        brands_label="Cheapest from major retailers",
        top_n=1,
    )
    file = None
    try:
        status, chart = await asyncio.to_thread(build_cycle, CYCLE_FUEL_ID, DAILY_CHART_DAYS)
        if status.latest is not None:
            embed.add_field(
                name=f"📉 Price cycle ({CYCLE_FUELS.get(CYCLE_FUEL_ID, 'Fuel')})",
                value=cycle_field_text(status),
                inline=False,
            )
        if chart:
            file = chart_file(chart)
            embed.set_image(url="attachment://chart.png")
    except Exception:
        log.exception("Cycle analysis failed; sending prices only")
    if file:
        await channel.send(embed=embed, file=file)
    else:
        await channel.send(embed=embed)


_alert_time = time(hour=DAILY_ALERT_HOUR, minute=0, tzinfo=AEST)


@tasks.loop(time=[_alert_time])
async def daily_fuel_alert():
    """Send daily fuel price alert."""
    channel = bot.get_channel(DAILY_CHANNEL_ID)
    if not channel:
        log.error("Cannot find channel %s for daily alert", DAILY_CHANNEL_ID)
        return
    try:
        await send_daily_alert(channel)
        log.info("Daily alert sent to #%s", channel.name)
    except Exception:
        log.exception("Failed to send daily alert")


@daily_fuel_alert.before_loop
async def _before_daily_alert():
    await bot.wait_until_ready()


# ---------------------------------------------------------------------------
# Limits and errors shared by the commands
# ---------------------------------------------------------------------------


def user_cooldown():
    """For commands that fetch from the fuel API or draw charts. A function, so
    that each command gets a counter of its own."""
    return app_commands.checks.cooldown(5, 60)


@bot.tree.error
async def on_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandOnCooldown):
        await interaction.response.send_message(
            f"⏳ Too many requests. Try again in {math.ceil(error.retry_after)} seconds.", ephemeral=True
        )
        return
    if isinstance(error, UnknownOption):
        await interaction.response.send_message(str(error), ephemeral=True)
        return
    name = interaction.command.name if interaction.command else "?"
    log.error("Error in /%s", name, exc_info=error)


# ---------------------------------------------------------------------------
# /fuel command
# ---------------------------------------------------------------------------


@bot.tree.command(name="fuel", description="Get the cheapest fuel prices in QLD")
@app_commands.describe(
    region="Region to search (default: Brisbane)",
    fuel_type="Filter to a specific fuel type",
    brands="Which brands to include",
    top="Number of cheapest stations per fuel type (1-5, default 3)",
)
@app_commands.choices(
    brands=[
        app_commands.Choice(name="Major brands only", value="major"),
        app_commands.Choice(name="All brands", value="all"),
    ]
)
@app_commands.autocomplete(region=region_autocomplete, fuel_type=fuel_type_autocomplete)
@user_cooldown()
async def fuel_command(
    interaction: discord.Interaction,
    region: str | None = None,
    fuel_type: str | None = None,
    brands: app_commands.Choice[str] | None = None,
    top: app_commands.Range[int, 1, 5] = 3,
):
    # Before deferring, so that a reply about a bad option can be private.
    region_level, region_id, region_name = resolve_region(region)
    fuel_ids, fuel_label = resolve_fuel(fuel_type)
    await interaction.response.defer(thinking=True)

    try:
        # Resolve brand filter
        brands_value = brands.value if brands else "major"
        brand_ids: set[int] | None = MAJOR_BRAND_IDS if brands_value == "major" else None
        brands_label = ("Major brands" if brands_value == "major" else "All brands") + fuel_label

        # Fetch and process
        sites, prices = await fetch_prices(region_level, region_id)

        if not sites:
            await interaction.followup.send(
                embed=discord.Embed(
                    title="⚠️ No Data",
                    description=f"No stations found for {region_name}.",
                    color=0xE17055,
                )
            )
            return

        best = find_best_prices(
            sites, prices, brand_ids=brand_ids, fuel_ids=fuel_ids, top_n=top
        )

        embed = build_price_embed(
            best, region_name=region_name, brands_label=brands_label, top_n=top
        )
        await interaction.followup.send(embed=embed)

    except Exception:
        log.exception("Error in /fuel command")
        await interaction.followup.send(
            embed=discord.Embed(
                title="❌ Error",
                description="Something went wrong fetching fuel prices. Try again later.",
                color=0xD63031,
            )
        )


# ---------------------------------------------------------------------------
# /fuel-search command — search by brand name
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-search",
    description="Search cheapest fuel at a specific brand across the region",
)
@app_commands.describe(
    brand="Brand to search for",
    region="Region to search (default: Brisbane)",
    fuel_type="Filter to a specific fuel type",
    top="Number of results (1-10, default 5)",
)
@app_commands.autocomplete(
    brand=brand_autocomplete,
    region=region_autocomplete,
    fuel_type=fuel_type_autocomplete,
)
@user_cooldown()
async def fuel_search_command(
    interaction: discord.Interaction,
    brand: str,
    region: str | None = None,
    fuel_type: str | None = None,
    top: app_commands.Range[int, 1, 10] = 5,
):
    region_level, region_id, region_name = resolve_region(region)
    brand_id, brand_name = resolve_option("brand", brand, ALL_BRANDS, "/fuel-brands")
    fuel_ids, fuel_label = resolve_fuel(fuel_type)
    await interaction.response.defer(thinking=True)

    try:
        sites, prices = await fetch_prices(region_level, region_id)
        best = find_best_prices(
            sites, prices, brand_ids={brand_id}, fuel_ids=fuel_ids, top_n=top
        )

        embed = build_price_embed(
            best, region_name=region_name, brands_label=brand_name + fuel_label, top_n=top
        )
        await interaction.followup.send(embed=embed)

    except Exception:
        log.exception("Error in /fuel-search command")
        await interaction.followup.send(
            embed=discord.Embed(
                title="❌ Error",
                description="Something went wrong. Try again later.",
                color=0xD63031,
            )
        )


# ---------------------------------------------------------------------------
# /fuel-near command — around a suburb of the default region
# ---------------------------------------------------------------------------


@bot.tree.command(name="fuel-near", description=f"Cheapest fuel around a suburb in {DEFAULT_REGION_NAME}")
@app_commands.describe(
    suburb="Suburb to search around",
    fuel_type="Fuel type (default: Unleaded)",
    radius=f"How far to look, in km (1-{NEAR_MAX_KM}, default 5)",
)
@app_commands.autocomplete(suburb=suburb_autocomplete, fuel_type=fuel_type_autocomplete)
@user_cooldown()
async def fuel_near_command(
    interaction: discord.Interaction,
    suburb: str,
    fuel_type: str | None = None,
    radius: app_commands.Range[int, 1, NEAR_MAX_KM] = 5,
):
    suburb_name, centre = resolve_suburb(suburb)
    unleaded = "2"
    fuel_id, fuel_name = resolve_option("fuel type", fuel_type or unleaded, fuel_names(), "/fuel-types")
    await interaction.response.defer(thinking=True)

    try:
        sites, prices = await fetch_prices(DEFAULT_REGION_LEVEL, DEFAULT_REGION_ID)
        by_fuel = find_best_prices(sites, prices, fuel_ids={fuel_id}, top_n=None)
        embed = build_near_embed(
            sum(by_fuel.values(), []), centre, suburb=suburb_name, fuel_name=fuel_name, radius=radius
        )
        await interaction.followup.send(embed=embed)

    except Exception:
        log.exception("Error in /fuel-near command")
        await interaction.followup.send(
            embed=discord.Embed(
                title="❌ Error",
                description="Something went wrong. Try again later.",
                color=0xD63031,
            )
        )


# ---------------------------------------------------------------------------
# /fuel-regions command
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-regions", description="List available QLD regions for fuel searches"
)
async def fuel_regions_command(interaction: discord.Interaction):
    lines = [f"• **{r['Name']}**" for r in ALL_REGIONS]
    # Split into chunks if needed (Discord embed limit)
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:4000] + "\n..."

    embed = discord.Embed(
        title="📍 Available QLD Regions",
        description=text,
        color=0x0984E3,
    )
    embed.set_footer(text="Use these names with /fuel region:<name>")
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------------------
# /fuel-types command
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-types", description="List available fuel types"
)
async def fuel_types_command(interaction: discord.Interaction):
    lines = [f"• **{name}**" for name in sorted(fuel_names().values())]
    embed = discord.Embed(
        title="⛽ Available Fuel Types",
        description="\n".join(lines),
        color=0x0984E3,
    )
    embed.set_footer(text="Use these names with /fuel fuel_type:<name>")
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------------------
# /fuel-brands command
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-brands", description="List all fuel brands in the system"
)
async def fuel_brands_command(interaction: discord.Interaction):
    lines = []
    for bid, name in sorted(ALL_BRANDS.items(), key=lambda x: x[1]):
        marker = " ⭐" if bid in MAJOR_BRAND_IDS else ""
        lines.append(f"• **{name}**{marker}")

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:4000] + "\n..."

    embed = discord.Embed(
        title="🏪 Fuel Brands",
        description=text,
        color=0x0984E3,
    )
    embed.set_footer(text="⭐ = Major brand (default filter) • Use /fuel brands:All to include all")
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------------------
# /fuel-cycle and /fuel-chart — history-based commands (default region only)
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-cycle",
    description=f"Where {DEFAULT_REGION_NAME} is in the price cycle, and whether to buy now",
)
@app_commands.describe(fuel_type="Fuel to analyse (default: Unleaded)")
@app_commands.choices(
    fuel_type=[app_commands.Choice(name=n, value=fid) for fid, n in CYCLE_FUELS.items()]
)
@user_cooldown()
async def fuel_cycle_command(
    interaction: discord.Interaction,
    fuel_type: app_commands.Choice[int] | None = None,
):
    await interaction.response.defer(thinking=True)
    fuel_id = fuel_type.value if fuel_type else CYCLE_FUEL_ID
    try:
        st, chart = await asyncio.to_thread(build_cycle, fuel_id, 120)
        embed = discord.Embed(
            title=f"{st.emoji} {st.headline}",
            description=f"{st.advice()}\n\n{st.early_note}".rstrip(),
            color={"hike": 0xD63031, "low": 0x00B894, "falling": 0xFDCB6E}.get(st.phase, 0x636E72),
            timestamp=datetime.now(AEST),
        )
        s = st.latest
        if s is not None:
            embed.add_field(name="Median", value=f"{s.median:.1f}¢", inline=True)
            embed.add_field(name="Cheapest 10%", value=f"≤ {s.p10:.1f}¢", inline=True)
            if s.tgp is not None:
                embed.add_field(
                    name="Wholesale (TGP)", value=f"{s.tgp:.1f}¢ (margin {s.margin:+.1f}¢)", inline=True
                )
        if st.last_hike:
            embed.add_field(
                name="Last price hike",
                value=f"{st.last_hike:%d %b} ({st.days_since_hike} days ago)",
                inline=True,
            )
        if st.cycle_lengths:
            embed.add_field(
                name="Recent cycle lengths",
                value=", ".join(f"{n}d" for n in st.cycle_lengths[-5:]),
                inline=True,
            )
        footer = f"{CYCLE_FUELS[fuel_id]} · {DEFAULT_REGION_NAME}"
        if st.buy_threshold is not None:
            cycles = st.calibration.cycles
            basis = f"learned from last {cycles} cycles" if cycles else "default until cycles are observed"
            footer += f" · buy zone = wholesale + {st.buy_threshold:.1f}¢ ({basis})"
        embed.set_footer(text=footer)
        if chart:
            embed.set_image(url="attachment://chart.png")
            await interaction.followup.send(embed=embed, file=chart_file(chart))
        else:
            await interaction.followup.send(embed=embed)
    except Exception:
        log.exception("Error in /fuel-cycle")
        await interaction.followup.send("❌ Couldn't analyse the price cycle. Try again later.")


@bot.tree.command(
    name="fuel-chart", description=f"Chart fuel price history for {DEFAULT_REGION_NAME}"
)
@app_commands.describe(fuel_type="Fuel to chart (default: Unleaded)", days="How far back (14-540, default 90)")
@app_commands.choices(
    fuel_type=[app_commands.Choice(name=n, value=fid) for fid, n in CHART_FUELS.items()]
)
@user_cooldown()
async def fuel_chart_command(
    interaction: discord.Interaction,
    fuel_type: app_commands.Choice[int] | None = None,
    days: app_commands.Range[int, 14, 540] = 90,
):
    await interaction.response.defer(thinking=True)
    fuel_id = fuel_type.value if fuel_type else CYCLE_FUEL_ID
    try:
        def make():
            stats, _, _ = build_stats(fuel_id, days)
            if not stats:
                return None
            hikes, buy = [], None
            if fuel_id in CYCLE_FUELS:
                hikes = [stats[i].day for i in analysis.find_hikes(stats)]
                buy = build_cycle(fuel_id)[0].buy_threshold  # calibrated on full history
            return charts.render(
                stats,
                title=f"{CHART_FUELS[fuel_id]} — {DEFAULT_REGION_NAME}, last {days} days",
                hike_days=hikes,
                buy_margin=buy,
            )

        chart = await asyncio.to_thread(make)
        if chart is None:
            await interaction.followup.send("No price history stored for that period yet.")
            return
        await interaction.followup.send(file=chart_file(chart))
    except Exception:
        log.exception("Error in /fuel-chart")
        await interaction.followup.send("❌ Couldn't build the chart. Try again later.")


# ---------------------------------------------------------------------------
# /fuel-now command — trigger daily alert on demand
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-now",
    description="Send the daily fuel price alert to this channel right now",
)
@app_commands.checks.cooldown(1, 5 * 60, key=lambda i: i.channel_id)
async def fuel_now_command(interaction: discord.Interaction):
    # Replies take the visibility of this first response, so it must be private
    # for "Alert sent!" to be.
    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        await send_daily_alert(interaction.channel)
        await interaction.followup.send("✅ Alert sent!")
    except Exception:
        log.exception("Error in /fuel-now")
        await interaction.followup.send(
            embed=discord.Embed(
                title="❌ Error",
                description="Failed to fetch fuel prices. Try again later.",
                color=0xD63031,
            )
        )


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN, log_handler=None)
