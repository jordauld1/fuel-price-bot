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

### 3. Discover Your Region ID

Once you have your subscriber token, find the correct Brisbane region ID:

```bash
cp .env.example .env
# Edit .env and add your FPQ_SUBSCRIBER_TOKEN
chmod +x scripts/discover-api.sh
./scripts/discover-api.sh
```

This will show you:
- Available **geographic regions** — find Brisbane/Brisbane Metro and note its ID
- Available **fuel brands** — verify the major brands list
- Available **fuel types** — verify type names match the workflow config
- **Sample data** — confirm the API response field names

Update `.env` with the correct `FPQ_GEO_REGION_ID` and `FPQ_GEO_REGION_LEVEL`.

### 4. Configure n8n Environment Variables

Add the following to your n8n `docker-compose.yml` environment section:

```yaml
environment:
  # ... existing vars ...
  - FPQ_SUBSCRIBER_TOKEN=your-subscriber-token-here
  - FPQ_GEO_REGION_LEVEL=2
  - FPQ_GEO_REGION_ID=1
  - DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

Then restart n8n:

```bash
cd ~/docker/n8n && docker compose up -d
```

### 5. Import the n8n Workflow

1. Open n8n at `http://your-server:5678`
2. Go to **Workflows** → click the **⋮** menu or **Import from file**
3. Select `n8n-workflow-fuel-alerts.json`
4. The workflow will appear with 5 nodes:
   - **Daily 7am Trigger** — schedule trigger
   - **Get Site Details** — fetches station info (brand, address)
   - **Get Fuel Prices** — fetches current prices
   - **Find Best Prices** — Code node that filters & formats
   - **Send Discord Alert** — posts to Discord webhook
5. Click **Save**, then toggle the workflow **Active**

### 6. Test It

- Click **Test Workflow** in n8n to run it immediately
- Check your Discord channel for the formatted price alert
- If field names differ from expected, the Code node will return an error message — check the n8n execution log and adjust the field mappings in the Code node

### 7. Start the Discord Bot

Add your bot token to `.env`:

```bash
# In .env
DISCORD_BOT_TOKEN=your-bot-token-here
```

Then build and start:

```bash
cd ~/projects/fuel-price-alerts
docker compose up -d --build
```

The bot will log in, load brand/fuel/region data from the API, and register slash commands. Commands may take up to an hour to appear in Discord (Discord caches them globally).

## Customisation

### Changing Major Brands

Edit the `MAJOR_BRANDS` array in the **Find Best Prices** Code node:

```javascript
const MAJOR_BRANDS = [
  'bp', 'shell', 'ampol', 'caltex',
  '7-eleven', '7eleven', 'united', 'puma',
];
```

### Changing Fuel Types

Edit the `WANTED_FUEL_TYPES` array in the Code node:

```javascript
const WANTED_FUEL_TYPES = [
  'unleaded', 'ulp', 'e10',
  'premium 95', 'pulp 95',
  'premium 98', 'pulp 98',
  'diesel', 'e85',
];
```

### Changing Schedule

Edit the **Daily 7am Trigger** node parameters to change when alerts fire.

### Field Name Issues

If the API response uses different field names than expected, the Code node has a `FIELD MAPPINGS` section with fallback functions. Update these based on the output of `scripts/discover-api.sh`.

## Files

| File | Purpose |
|------|---------|
| `n8n-workflow-fuel-alerts.json` | n8n workflow — import into n8n |
| `bot/fuel_bot.py` | Discord bot with slash commands |
| `bot/Dockerfile` | Docker image for the bot |
| `bot/requirements.txt` | Python dependencies |
| `docker-compose.yml` | Docker Compose for the bot |
| `scripts/discover-api.sh` | API discovery helper — find region IDs, brands, field names |
| `.env.example` | Template for secrets (tokens, webhook URL, bot token) |
| `.gitignore` | Excludes `.env` from git |
| `README.md` | This file |

## Data Source

All fuel price data comes from the [Queensland Government Fuel Price Reporting Scheme](https://www.treasury.qld.gov.au/policies-and-programs/fuel-in-queensland/). All QLD fuel retailers are legally required to report prices within 30 minutes of a change at the bowser.
