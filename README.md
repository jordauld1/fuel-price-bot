# Brisbane Fuel Price Alerts

[![CI](https://github.com/jordauld1/fuel-price-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/jordauld1/fuel-price-bot/actions/workflows/ci.yml)

Discord bot for daily fuel alerts and on-demand slash commands, powered by the Queensland Government's Fuel Price Reporting API. It also tracks Brisbane's petrol price cycle and tells you when it's a good time to fill up.

![Unleaded price cycle chart](docs/unleaded-cycle.png)

## Status

The supported deployment path in this repo is the Discord bot.

An older n8n workflow template is still included as a reference, but it is not the primary setup. In your self-hosted n8n instance, `$env` expressions were blocked by `N8N_BLOCK_ENV_ACCESS_IN_NODE`, so the scheduled alert was moved into the bot instead.

## Features

- Daily scheduled alert posted by the bot to a Discord channel, with a price-cycle verdict and chart
- **Price-cycle tracking**: detects restorations (price hikes) and the bottom of the cycle, and posts an alert when it's a good time to buy or when a hike starts
- **Price history charts** for any fuel type, built from 18 months of QLD open data plus live snapshots
- On-demand slash commands for region, fuel type, and brand filtering
- Major-brand filtering by default, with option to include all brands
- Docker-based deployment

## Slash Commands

| Command | Description |
|---------|-------------|
| `/fuel` | Best prices for the default region, major brands, top 3 per type |
| `/fuel region:Cairns` | Prices for a different QLD region |
| `/fuel brands:All` | Include all brands instead of majors only |
| `/fuel fuel_type:Diesel` | Filter to a specific fuel type |
| `/fuel top:1` | Show only the single cheapest result per type |
| `/fuel-search brand:BP` | Search cheapest fuel at a specific brand |
| `/fuel-regions` | List available QLD regions |
| `/fuel-types` | List available fuel types |
| `/fuel-brands` | List all brands, with majors marked |
| `/fuel-cycle` | Where we are in the price cycle and whether to buy now, with chart |
| `/fuel-chart fuel_type:Diesel days:365` | Price history chart (14–540 days) |
| `/fuel-now` | Trigger the daily alert immediately in the current channel |

All options can be combined, for example `/fuel region:Townsville fuel_type:Diesel brands:All top:5`.

## Bot Flow

```text
Discord slash command or daily schedule
  -> fetch station details from QLD Fuel Prices API
  -> fetch current prices
  -> filter by region / brands / fuel type
  -> sort cheapest stations per fuel type
  -> send Discord embed
```

## How the Cycle Detection Works

Brisbane unleaded runs a retail price cycle: prices jump 40–50 c/L over a day or two (a *restoration*), then slide back down over five or six weeks, then jump again. Diesel mostly just follows wholesale.

Raw prices are a poor guide to "is this the bottom?" because the whole cycle moves with wholesale costs: in 2026 the floor moved from about 155¢ to 240¢. So the bot measures the **margin**: the median Brisbane street price minus the [terminal gate price](https://www.aip.com.au/historical-ulp-and-diesel-tgp-data) (TGP), the daily wholesale price published by the Australian Institute of Petroleum.

No threshold is a fixed number of cents, since a fixed number would drift out of date with inflation or a changing market. Each one is either a share of the price level or **calibrated from the last six cycles in the data**:

- **Typical trough** and **typical swing**: the median lowest margin and peak-to-trough swing of recent cycles (in 2025 about +4¢ and 47¢)
- **Buy zone**: typical trough + 12% of the typical swing (about wholesale + 9¢ in 2025)
- **Restoration**: the margin jumps by 6% of the wholesale price within 3 days
- **Unsettled wholesale**: wholesale's 14-day range is more than a third of the typical swing
- **Suspended cycle**: no restoration for more than 1.6× the typical cycle length

| Phase | Rule | What the bot says |
|-------|------|-------------------|
| 🚨 Hike | ≥10% of stations up 6%+ in 24h, or a restoration in the last 2 days | Fill up now at a station that hasn't raised yet |
| ⚪ No regular cycle | Wholesale unsettled, or cycle suspended | States the margin, no buy/wait call |
| ❔ Learning | Fewer than 3 recent days of data, so the trend is unknown | States the margin, no buy/wait call |
| 🟢 Low | Margin in the buy zone and no longer falling | Good time to buy; a hike usually follows within days |
| 🟡 Falling | Anything else | Wait if you can, with an estimate of days to the low |

The bot posts a channel alert once each time the cycle enters the **Low** or **Hike** phase, and the daily alert always includes the current phase. If the wholesale figure is more than a few days old, the message says so.

**Backtest (Brisbane ULP, May 2025 – Aug 2026).** The bot's own rules were replayed day by day.

- **Normal market (May 2025 – Feb 2026):** 0 of 304 days were classed as "no regular cycle". The first "Low" signal of each of 7 cycles came within 0–5¢ of that cycle's lowest median price (exactly at it in 5), 2–13 days before the next restoration.
- **War-disrupted market (Mar – Aug 2026):** 118 of 185 days were classed as "no regular cycle". The one earlier false buy signal (March 2026, when a wholesale spike squeezed margins) no longer fires. When the cycle briefly returned in May, the bot made normal calls again.
- **Sensitivity:** a hike threshold of 4% picks up wholesale moves as false restorations, and 9% misses real ones; 6% sits between. Buy slack of 0.12–0.18 gives the same results, while 0.06 misses half the lows. The volatility and suspension settings change how much of 2026 is flagged, but none of the variants flagged a single normal day.

These are heuristics, not forecasts. They can't predict which way wholesale moves next.

### Data sources

- **Live prices**: snapshotted every 30 minutes from the Fuel Price Reporting API and stored as a change log in SQLite (`data/fuel.db`)
- **History**: on first start the bot backfills `HISTORY_MONTHS` of monthly change logs from [QLD open data](https://www.data.qld.gov.au/dataset/fuel-price-reporting-2026), then checks twice a day for newly published months. These are published about a month behind, so recent gaps fill in automatically.
- **Wholesale**: AIP's daily Brisbane TGP spreadsheet, refreshed twice a day

History, charts and cycle analysis cover the default region only.

## Setup

### 1. Register for the QLD Fuel Price API

1. Go to [fuelpricesqld.com.au](https://fuelpricesqld.com.au/)
2. Open the sign-up flow for publishers and data consumers
3. Register as a data consumer
4. Accept the terms and fuel price data licence
5. Copy the subscriber token from the confirmation email

### 2. Create a Discord Bot

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications)
2. Create a new application
3. In the Bot tab, create or reset the bot token
4. In OAuth2 URL Generator, select `bot` and `applications.commands`
5. Grant at least `Send Messages`, `Embed Links`, and `Use Slash Commands`
6. Open the generated URL and invite the bot to your server

### 3. Find the Target Channel ID

1. In Discord, enable Developer Mode
2. Right-click the channel where the daily alert should be posted
3. Copy the channel ID

### 4. Configure Environment Variables

```bash
cp .env.example .env
```

Fill in at least:

```bash
FPQ_SUBSCRIBER_TOKEN=your-api-token
DISCORD_BOT_TOKEN=your-bot-token
DISCORD_CHANNEL_ID=your-discord-channel-id
```

Optional values:

```bash
FPQ_GEO_REGION_LEVEL=2
FPQ_GEO_REGION_ID=1
FPQ_DEFAULT_REGION_NAME=Brisbane
DAILY_ALERT_HOUR=7
```

Cycle tracking options (`SNAPSHOT_MINUTES`, `HISTORY_MONTHS`, `CYCLE_FUEL_ID`, `CYCLE_BUY_SLACK`, `CYCLE_ALERTS`, `DAILY_CHART_DAYS`) are documented in `.env.example`.

### 5. Discover Available Regions, Brands, and Fuel Types

```bash
chmod +x scripts/discover-api.sh
./scripts/discover-api.sh
```

Use the output to confirm the right region ID and inspect the API payload shape.

### 6. Start the Bot

```bash
docker compose up -d --build
```

Price history is stored in `./data/`, which is mounted into the container. The first start downloads about 250 MB of open-data CSVs to build history, which takes under a minute.

### 7. Verify It

- Check the container logs with `docker logs fuel-price-bot`
- Run `/fuel-now` in Discord for an immediate test
- Wait for the scheduled daily post at the configured hour

Global slash commands can take time to propagate in Discord. If a newly added command does not appear immediately, Discord can take up to about an hour to show it.

## Configuration Notes

- `DISCORD_CHANNEL_ID` controls where the scheduled daily alert is posted
- `DAILY_ALERT_HOUR` is interpreted in Australia/Brisbane time
- `FPQ_GEO_REGION_LEVEL`, `FPQ_GEO_REGION_ID`, and `FPQ_DEFAULT_REGION_NAME` control the default region for `/fuel` and the daily post

## Legacy n8n Template

`n8n-workflow-fuel-alerts.json` is kept as an archived template.

- It is no longer the recommended deployment path
- The original `$env` expressions were removed so the file does not immediately fail on n8n instances that block environment access
- If you still want to use it, import it and replace the placeholder token, webhook URL, and region values manually inside n8n

## Files

| File | Purpose |
|------|---------|
| `bot/fuel_bot.py` | Discord bot with slash commands and daily scheduling |
| `bot/analysis.py` | Price-cycle detection (pure functions) |
| `bot/store.py` | SQLite price history |
| `bot/sources.py` | QLD open-data backfill and AIP wholesale prices |
| `bot/charts.py` | Chart rendering |
| `tests/` | Unit tests for the cycle analysis |
| `bot/Dockerfile` | Docker image for the bot |
| `bot/requirements.txt` | Python dependencies |
| `docker-compose.yml` | Docker Compose for the bot |
| `scripts/discover-api.sh` | API discovery helper |
| `.env.example` | Template for bot configuration |
| `n8n-workflow-fuel-alerts.json` | Archived n8n reference template |
| `.gitignore` | Excludes local secrets |
| `README.md` | Project documentation |

## Data Source

All fuel price data comes from the [Queensland Government Fuel Price Reporting Scheme](https://www.treasury.qld.gov.au/policies-and-programs/fuel-in-queensland/). QLD fuel retailers are required to report price changes shortly after they occur. Terminal gate prices are from the [Australian Institute of Petroleum](https://www.aip.com.au/).
