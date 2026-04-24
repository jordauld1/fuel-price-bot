"""
Brisbane Fuel Price Discord Bot
Slash commands for querying QLD fuel prices on demand,
plus a scheduled daily alert.

Commands:
  /fuel           - Best prices (default: Brisbane, major brands, top 3)
  /fuel-now       - Trigger the daily alert immediately
  /fuel-regions   - List available regions
  /fuel-types     - List available fuel types
  /fuel-brands    - List available brands
"""

import os
import logging
from datetime import datetime, timezone, timedelta

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
FPQ_TOKEN = os.environ["FPQ_SUBSCRIBER_TOKEN"]
FPQ_BASE = os.environ.get(
    "FPQ_API_BASE", "https://fppdirectapi-prod.fuelpricesqld.com.au"
)
DEFAULT_REGION_LEVEL = int(os.environ.get("FPQ_GEO_REGION_LEVEL", "2"))
DEFAULT_REGION_ID = int(os.environ.get("FPQ_GEO_REGION_ID", "1"))
DEFAULT_REGION_NAME = os.environ.get("FPQ_DEFAULT_REGION_NAME", "Brisbane")

# Channel ID for the daily scheduled alert (right-click channel > Copy Channel ID)
DAILY_CHANNEL_ID = int(os.environ.get("DISCORD_CHANNEL_ID", "0"))

# Hour to send daily alert (in AEST, 24h format)
DAILY_ALERT_HOUR = int(os.environ.get("DAILY_ALERT_HOUR", "7"))

# Default fuel types for the daily alert
DAILY_FUEL_IDS: set[int] = {2, 12, 5, 8, 3, 19}  # ULP, E10, P95, P98, Diesel, E85

COUNTRY_ID = 21  # Australia

AEST = timezone(timedelta(hours=10))

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("fuelbot")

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
    111,      # Coles Express
}

# Populated on startup from API
ALL_BRANDS: dict[int, str] = {}
ALL_FUEL_TYPES: dict[int, str] = {}
ALL_REGIONS: list[dict] = []  # level 2 QLD regions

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


async def api_get(path: str, params: dict | None = None) -> dict:
    session = await get_session()
    params = params or {}
    params["countryId"] = str(COUNTRY_ID)
    async with session.get(f"{FPQ_BASE}{path}", params=params) as resp:
        resp.raise_for_status()
        return await resp.json()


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
    log.info("Loaded %d QLD regions", len(ALL_REGIONS))


async def fetch_prices(
    region_level: int, region_id: int
) -> tuple[list[dict], list[dict]]:
    """Fetch site details and prices for a region."""
    sites_data = await api_get(
        "/Subscriber/GetFullSiteDetails",
        {"geoRegionLevel": str(region_level), "geoRegionId": str(region_id)},
    )
    prices_data = await api_get(
        "/Price/GetSitesPrices",
        {"geoRegionLevel": str(region_level), "geoRegionId": str(region_id)},
    )
    return sites_data.get("S", []), prices_data.get("SitePrices", [])


# ---------------------------------------------------------------------------
# Price processing
# ---------------------------------------------------------------------------


def find_best_prices(
    sites: list[dict],
    prices: list[dict],
    *,
    brand_ids: set[int] | None = None,
    fuel_ids: set[int] | None = None,
    top_n: int = 3,
) -> dict[str, list[dict]]:
    """
    Find the top N cheapest prices per fuel type.

    Args:
        brand_ids: If set, filter to these brands. None = all brands.
        fuel_ids: If set, filter to these fuel types. None = all types.
        top_n: Number of cheapest stations per fuel type.
    """
    site_map = {}
    for s in sites:
        site_map[s["S"]] = {
            "name": s.get("N", ""),
            "address": s.get("A", ""),
            "brandId": s.get("B"),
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
        if price_cents < 50:  # skip bad data
            continue

        fuel_name = ALL_FUEL_TYPES.get(p["FuelId"], f"Fuel {p['FuelId']}")
        brand_name = ALL_BRANDS.get(site["brandId"], f"Brand {site['brandId']}")

        entry = {
            "price": price_cents,
            "station": site["name"],
            "brand": brand_name,
            "address": site["address"],
            "fuelId": p["FuelId"],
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


def build_price_embed(
    best_prices: dict[str, list[dict]],
    *,
    region_name: str,
    brands_label: str,
    top_n: int,
) -> discord.Embed:
    """Build a Discord embed from best prices."""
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
        lines = []
        for i, e in enumerate(entries, 1):
            medal = ["🥇", "🥈", "🥉"][i - 1] if top_n > 1 and i <= 3 else ""
            lines.append(
                f"{medal} **{e['price']:.1f} ¢/L** — {e['brand']}\n"
                f"  {e['station']}, {e['address']}"
            )
        embed.add_field(
            name=f"{emoji} {fuel_name}",
            value="\n".join(lines),
            inline=False,
        )

    embed.set_footer(text="Data: QLD Fuel Price Reporting Scheme")
    return embed


# ---------------------------------------------------------------------------
# Autocomplete helpers
# ---------------------------------------------------------------------------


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
    # Filter out composite types (999, 1000) from choices
    skip_ids = {999, 1000}
    matches = [
        app_commands.Choice(name=name, value=str(fid))
        for fid, name in sorted(ALL_FUEL_TYPES.items(), key=lambda x: x[1])
        if current_lower in name.lower() and fid not in skip_ids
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
# Bot setup
# ---------------------------------------------------------------------------

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    log.info("Bot ready as %s (ID: %s)", bot.user, bot.user.id)
    await load_reference_data()
    try:
        synced = await bot.tree.sync()
        log.info("Synced %d slash commands", len(synced))
    except Exception:
        log.exception("Failed to sync commands")

    # Start the daily alert loop
    if DAILY_CHANNEL_ID:
        if not daily_fuel_alert.is_running():
            daily_fuel_alert.start()
            log.info("Daily alert scheduled for %d:00 AEST in channel %s", DAILY_ALERT_HOUR, DAILY_CHANNEL_ID)
    else:
        log.warning("DISCORD_CHANNEL_ID not set — daily alerts disabled")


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
    await channel.send(embed=embed)


import datetime as _dt
_alert_time = _dt.time(hour=DAILY_ALERT_HOUR, minute=0, tzinfo=AEST)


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
async def fuel_command(
    interaction: discord.Interaction,
    region: str | None = None,
    fuel_type: str | None = None,
    brands: app_commands.Choice[str] | None = None,
    top: app_commands.Range[int, 1, 5] = 3,
):
    await interaction.response.defer(thinking=True)

    try:
        # Resolve region
        region_level = DEFAULT_REGION_LEVEL
        region_name = DEFAULT_REGION_NAME
        if region is not None:
            region_id = int(region)
            match = next((r for r in ALL_REGIONS if r["GeoRegionId"] == region_id), None)
            region_name = match["Name"] if match else f"Region {region_id}"
        else:
            region_id = DEFAULT_REGION_ID

        # Resolve brand filter
        brands_value = brands.value if brands else "major"
        brand_ids: set[int] | None = MAJOR_BRAND_IDS if brands_value == "major" else None
        brands_label = "Major brands" if brands_value == "major" else "All brands"

        # Resolve fuel type filter
        fuel_ids: set[int] | None = None
        if fuel_type is not None:
            fuel_ids = {int(fuel_type)}
            ft_name = ALL_FUEL_TYPES.get(int(fuel_type), "")
            brands_label += f" • {ft_name}"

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
async def fuel_search_command(
    interaction: discord.Interaction,
    brand: str,
    region: str | None = None,
    fuel_type: str | None = None,
    top: app_commands.Range[int, 1, 10] = 5,
):
    await interaction.response.defer(thinking=True)

    try:
        region_level = DEFAULT_REGION_LEVEL
        region_name = DEFAULT_REGION_NAME
        if region is not None:
            region_id = int(region)
            match = next((r for r in ALL_REGIONS if r["GeoRegionId"] == region_id), None)
            region_name = match["Name"] if match else f"Region {region_id}"
        else:
            region_id = DEFAULT_REGION_ID

        brand_id = int(brand)
        brand_name = ALL_BRANDS.get(brand_id, f"Brand {brand_id}")
        brand_ids = {brand_id}

        fuel_ids: set[int] | None = None
        label = brand_name
        if fuel_type is not None:
            fuel_ids = {int(fuel_type)}
            label += f" • {ALL_FUEL_TYPES.get(int(fuel_type), '')}"

        sites, prices = await fetch_prices(region_level, region_id)
        best = find_best_prices(
            sites, prices, brand_ids=brand_ids, fuel_ids=fuel_ids, top_n=top
        )

        embed = build_price_embed(
            best, region_name=region_name, brands_label=label, top_n=top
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
    skip_ids = {999, 1000}
    lines = [
        f"• **{name}**"
        for fid, name in sorted(ALL_FUEL_TYPES.items(), key=lambda x: x[1])
        if fid not in skip_ids
    ]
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
# /fuel-now command — trigger daily alert on demand
# ---------------------------------------------------------------------------


@bot.tree.command(
    name="fuel-now",
    description="Send the daily fuel price alert to this channel right now",
)
async def fuel_now_command(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        await send_daily_alert(interaction.channel)
        await interaction.followup.send("✅ Alert sent!", ephemeral=True)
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
