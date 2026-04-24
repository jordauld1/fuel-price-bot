# Brisbane Fuel Price Alerts

Automated daily Discord alerts + interactive slash commands for the cheapest fuel prices in QLD, powered by the Queensland Government's Fuel Price Reporting API.

**Two components:**
- **n8n Workflow** — Scheduled daily alert (7am) with cheapest prices from major brands
- **Discord Bot** — Interactive slash commands for on-demand queries with full filtering

## How It Works

### Scheduled Alerts (n8n)

```
Schedule (7am daily)
  → Fetch station details from QLD Fuel Prices API
  → Fetch current prices
  → Filter to major brands (BP, Shell, Ampol, Caltex, 7-Eleven, United, Puma)
  → Find cheapest price per fuel type (ULP/E10, PULP 95, PULP 98, Diesel, E85)
  → Send formatted embed to Discord webhook
```

### Interactive Bot Commands

| Command | Description |
|---------|-------------|
| `/fuel` | Best prices — Brisbane, major brands, top 3 per type |
| `/fuel region:Cairns` | Prices for a different QLD region |
| `/fuel brands:All` | Include all brands (not just majors) |
| `/fuel fuel_type:Diesel` | Filter to a specific fuel type |
| `/fuel top:1` | Show only the single cheapest per type |
| `/fuel-now` | Trigger the daily alert immediately |
| `/fuel-search brand:BP` | Search cheapest fuel at a specific brand |
| `/fuel-regions` | List all available QLD regions |
| `/fuel-types` | List all available fuel types |
| `/fuel-brands` | List all brands (⭐ = major) |

All options can be combined, e.g. `/fuel region:Townsville fuel_type:Diesel brands:All top:5`

## Setup

### 1. Register for the QLD Fuel Price API (Free)

1. Go to [fuelpricesqld.com.au](https://fuelpricesqld.com.au/)
2. Scroll to **"Information for publishers, data consumers and developers"**
3. Click **"Publishers and data consumers sign up"**
4. Register as a **Data Consumer** (free)
5. Accept the Terms of Service and Fuel Price Data Licence
6. You'll receive an email with your **Subscriber Token** (a UUID)

### 2. Create a Discord Webhook

1. Open Discord → go to your server
2. **Server Settings** → **Integrations** → **Webhooks**
3. Click **New Webhook**
4. Name it (e.g., "Fuel Prices"), select the channel
5. Copy the **Webhook URL**

### 3. Create a Discord Bot Application

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications)
2. Click **New Application**, name it (e.g., "Fuel Price Bot")
3. Go to **Bot** tab:
   - Click **Reset Token** → copy the **Bot Token** (save it, shown only once)
   - Under **Privileged Gateway Intents**, no special intents are needed
4. Go to **OAuth2** tab:
   - Under **OAuth2 URL Generator**, select scopes: **`bot`** and **`applications.commands`**
   - Under **Bot Permissions**, select: **Send Messages**, **Embed Links**, **Use Slash Commands**
   - Copy the generated URL and open it in your browser to invite the bot to your server

### 4. Configure Environment Variables

```bash
cp .env.example .env
# Edit .env and fill in your tokens:
#   FPQ_SUBSCRIBER_TOKEN=your-api-token
#   DISCORD_BOT_TOKEN=your-bot-token
#   DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

### 5. Find Your Region ID

```bash
chmod +x scripts/discover-api.sh
./scripts/discover-api.sh
```

This shows available regions, brands, and fuel types. Update `.env` with the correct `FPQ_GEO_REGION_ID`.

### 6. Start the Discord Bot

```bash
docker compose up -d --build
```

The bot will log in, load brand/fuel/region data from the API, and register slash commands.

> **Note:** Global slash commands can take up to 1 hour to appear in Discord after first registration.

## Files

| File | Purpose |
|------|---------|
| `bot/fuel_bot.py` | Discord bot with slash commands + daily alert |
| `bot/Dockerfile` | Docker image for the bot |
| `bot/requirements.txt` | Python dependencies |
| `docker-compose.yml` | Docker Compose for the bot |
| `n8n-workflow-fuel-alerts.json` | n8n workflow (reference) |
| `scripts/discover-api.sh` | API discovery helper |
| `.env.example` | Template for secrets |

## Data Source

All fuel price data comes from the [Queensland Government Fuel Price Reporting Scheme](https://www.treasury.qld.gov.au/policies-and-programs/fuel-in-queensland/).
