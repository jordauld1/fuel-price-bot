# Brisbane Fuel Price Alerts

Discord bot for daily fuel alerts and on-demand slash commands, powered by the Queensland Government's Fuel Price Reporting API.

## Status

The supported deployment path in this repo is the Discord bot.

An older n8n workflow template is still included as a reference, but it is not the primary setup. In your self-hosted n8n instance, `$env` expressions were blocked by `N8N_BLOCK_ENV_ACCESS_IN_NODE`, so the scheduled alert was moved into the bot instead.

## Features

- Daily scheduled alert posted by the bot to a Discord channel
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
| `bot/Dockerfile` | Docker image for the bot |
| `bot/requirements.txt` | Python dependencies |
| `docker-compose.yml` | Docker Compose for the bot |
| `scripts/discover-api.sh` | API discovery helper |
| `.env.example` | Template for bot configuration |
| `n8n-workflow-fuel-alerts.json` | Archived n8n reference template |
| `.gitignore` | Excludes local secrets |
| `README.md` | Project documentation |

## Data Source

All fuel price data comes from the [Queensland Government Fuel Price Reporting Scheme](https://www.treasury.qld.gov.au/policies-and-programs/fuel-in-queensland/). QLD fuel retailers are required to report price changes shortly after they occur.
