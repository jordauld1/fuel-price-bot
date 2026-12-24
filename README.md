# Brisbane Fuel Price Alerts

[![CI](https://github.com/jordauld1/fuel-price-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/jordauld1/fuel-price-bot/actions/workflows/ci.yml)

A Discord bot that finds the cheapest fuel in Queensland, using the Queensland Government's fuel price API. It also follows Brisbane's petrol price cycle and tells you when it's a good time to fill up.

![Unleaded in Brisbane over a year: median, cheapest 10% and wholesale price](docs/unleaded-cycle.png)

*Unleaded in Brisbane, December 2025 to December 2026: two normal cycles, then prices that mostly followed wholesale.*

## Status

The Discord bot is the supported way to use this repo. An older n8n workflow is kept for reference only.

## Features

- **Daily post** in a Discord channel: the cheapest major-brand station for each fuel, where the price cycle is, and a chart
- **Cycle alerts**: near the bottom of the cycle, at an early sign of a price hike, and when a hike starts
- **Slash commands** to search by region, suburb, brand and fuel type
- **Price history charts** from 18 months of Queensland open data plus the bot's own live snapshots
- Prices that haven't changed for over 30 days say so, and stations that are out of a fuel are left out
- Runs in Docker, with a health check

## Slash Commands

| Command | What it does |
|---------|--------------|
| `/fuel` | Cheapest 3 stations for each fuel in the default region, major brands only |
| `/fuel region:Cairns` | The same for another Queensland region |
| `/fuel brands:All brands` | Every brand, not just the major ones |
| `/fuel fuel_type:Diesel` | One fuel only |
| `/fuel top:1` | Number of stations for each fuel, 1–5 |
| `/fuel-search brand:BP` | Cheapest stations of one brand |
| `/fuel-near suburb:Paddington` | Cheapest 5 stations within 5 km of a suburb, compared with the region's median. Options: `fuel_type`, `radius` (1–25 km) |
| `/fuel-cycle` | Where Unleaded or E10 is in the price cycle, whether to buy now, and a chart |
| `/fuel-chart fuel_type:Diesel days:365` | Price history chart for petrol or diesel, 14–540 days |
| `/fuel-now` | Posts the daily message in the current channel now |
| `/fuel-regions` | Lists the regions |
| `/fuel-types` | Lists the fuel types |
| `/fuel-brands` | Lists the brands, with the major ones marked |

- Options can be combined: `/fuel region:Townsville fuel_type:Diesel brands:All brands top:5`.
- For a region, suburb, brand or fuel type, pick a suggestion or type the name. Part of a name is enough if only one matches.
- `/fuel-near`, `/fuel-cycle` and `/fuel-chart` cover the default region only.
- Each person can use `/fuel`, `/fuel-search`, `/fuel-near`, `/fuel-cycle` and `/fuel-chart` 5 times a minute each. `/fuel-now` works once every 5 minutes in a channel.

## Bot Flow

```text
Discord slash command or daily schedule
  -> fetch station details and current prices from the fuel price API
     (commands reuse them for up to 5 minutes)
  -> filter by region / brands / fuel type
  -> sort cheapest stations per fuel type
  -> send Discord embed
```

## How the Cycle Detection Works

Unleaded in Brisbane normally moves in a cycle. The price jumps, slides back down over several weeks, then jumps again. That jump is what the bot calls a **price hike**. From July 2025 to February 2026 there were seven, of 44–57¢ each, 34 to 45 days apart. A hike doesn't reach every station at once: those took six to nine days to spread from the first 10% of stations to half of them. Diesel mostly just follows wholesale.

The price alone is a poor guide to "is this the bottom?", because the whole cycle moves with wholesale. In 2026 wholesale went from 152¢ in February to 249¢ in March, and down to 148¢ in June. So the bot looks at the **margin**: the median price in Brisbane minus the [terminal gate price](https://www.aip.com.au/pricing/terminal-gate-prices) (TGP), the wholesale price that the Australian Institute of Petroleum (AIP) publishes each weekday.

No threshold is a fixed number of cents, because that would go out of date as prices change. Each is a share of the price, or is learned from up to six recent cycles in the data:

- **Typical low** and **typical swing**: the lowest margin in a cycle, and the drop from its highest to its lowest margin. At the end of 2025 they were about 5¢ and 44¢.
- **Buy zone**: the typical low plus 12% of the typical swing. At the end of 2025 that was up to 10¢ over wholesale.
- **Price hike**: within 3 days, the median price and the margin both rise by at least 6% of the wholesale price. The margin alone isn't enough, because it also jumps when wholesale drops.
- **Unsettled wholesale**: over 14 days, wholesale moves by more than a third of the typical swing.
- **No recent hike**: nothing for more than 1.6 times the typical cycle length.

With fewer than three recent cycles to learn from, as at the end of 2026, the bot takes 2% of the wholesale price as the typical low and 28% as the typical swing.

The first phase in this table that fits is the one the bot reports:

| Phase | When | What the bot says |
|-------|------|-------------------|
| 🚨 Hike | At least 10% of stations went up 6% or more in 24 hours, or there was a price hike in the last 2 days | Fill up now, at a station that hasn't gone up yet |
| ⚪ No regular cycle | No recent hike, or unsettled wholesale | Why, how prices compare with wholesale, and which way they may go if that's clear |
| ⚪ Can't read the cycle | No wholesale price for over a week | Today's prices only |
| ❔ Still learning | Fewer than 3 days of recent prices | Today's prices only |
| 🟢 Low | The margin is in the buy zone and no longer falling | Good time to buy |
| 🟡 Falling | Anything else | Wait if you can, with an estimate of the days left |

With no regular cycle, the bot compares today's margin with the last 90 days. If it's among the highest fifth, prices have usually fallen next; among the lowest fifth, they have usually risen.

### Alerts

The daily post always says which phase it is. The bot also posts an alert, once each time, when one of these starts:

- 🟢 **Low**: a good time to buy.
- 🟠 **Early sign of a price hike**: 5% of stations went up 6% or more in 24 hours. At most once in 14 days.
- 🚨 **Hike**: the hike phase has started. If prices went from falling straight to a hike, with no low in between, the bot waits until the median has jumped too.

After a hike alert there are no more alerts for 10 days. While a hike spreads, the number of stations going up can keep crossing the 10% mark, and the bot would otherwise keep changing its mind.

Comparing with 24 hours ago takes 24 hours of watching. So a new bot gives no early warning on its first day. The same goes for the first day after it was off for more than 12 hours.

### How well it has worked

The bot's own rules were replayed on Brisbane unleaded, using only the wholesale prices known on each day. The thresholds were chosen with the same data, so this isn't an independent test.

**Can it tell when there is no cycle?**

- May 2025 to February 2026, a normal market: 0 of 304 days were called "no regular cycle".
- March to August 2026, a disrupted market: 141 of 184 days were.
- 1 September to 23 December 2026: every day was. The last hike was on 16 May 2026.

**Were the alerts right?** From 20 May 2025 to 23 December 2026, checking every half hour:

| Alert | Posted | What happened next |
|-------|--------|--------------------|
| 🟢 Low | 8 | 7 were followed by a price hike 2–13 days later. The one on 14 June 2026 was too early: the median fell another 16¢ in about two weeks. The last hike, a small one of 14¢ on 16 May 2026, had no low alert before it, because the bot saw no regular cycle then. |
| 🟠 Early sign | 11 | 8 came 5–9 days before a price hike. After the other 3, the median rose 11–20¢ within 10 days. |
| 🚨 Hike | 9 | 8 were price hikes, and none was missed. After the one on 1 July 2026, the median rose 12¢ in ten days, but without a sudden jump. |

**Which way will prices go with no cycle?** In 2026 the bot's hint was right 10 times out of 12, comparing the median 14 days later. That's a small sample.

These are rules of thumb, not forecasts. They can't tell where wholesale goes next.

### Data sources

- **Live prices**: fetched every 30 minutes from the fuel price API. Changes are stored in SQLite, in `data/fuel.db`.
- **History**: on first start the bot fetches 18 months of [Queensland open data](https://www.data.qld.gov.au/dataset/fuel-price-reporting-2026), and then looks for a new month twice a day. A month is published a few days to several weeks after it ends, so a recent gap in the chart fills itself later.
- **Wholesale**: AIP's [daily table](https://www.aip.com.au/pricing/terminal-gate-prices) of the last few days, and its weekly [spreadsheet](https://www.aip.com.au/historical-ulp-and-diesel-tgp-data) with the full history. Both are checked twice a day. The bot always uses Brisbane's wholesale price, whatever your default region is. Premium 95 and 98 have no wholesale line.

## Setup

You need a computer that stays on, with Git and Docker (including Docker Compose).

```bash
git clone https://github.com/jordauld1/fuel-price-bot.git
cd fuel-price-bot
```

### 1. Register for the Fuel Price API

It's free.

1. Go to [fuelpricesqld.com.au](https://www.fuelpricesqld.com.au/)
2. Open the sign-up for publishers and data consumers
3. Register as a data consumer
4. Accept the terms and the fuel price data licence
5. Copy the token from the email you get

### 2. Create a Discord Bot

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications)
2. Create a new application
3. In the Bot tab, create or reset the bot token, and copy it
4. In the OAuth2 URL Generator, select `bot` and `applications.commands`
5. Select the permissions `View Channels`, `Send Messages`, `Embed Links` and `Attach Files` (for the charts)
6. Open the URL it gives you, and invite the bot to your server

The bot needs none of the privileged intents.

### 3. Find the Channel ID

1. In Discord, turn on Developer Mode in the advanced settings
2. Right-click the channel for the daily post and the alerts
3. Copy the channel ID

If the channel is private, give the bot access to it.

### 4. Configure the Bot

```bash
cp .env.example .env
```

Fill in these three in `.env`:

```bash
FPQ_SUBSCRIBER_TOKEN=your-api-token
DISCORD_BOT_TOKEN=your-bot-token
DISCORD_CHANNEL_ID=your-discord-channel-id
```

The bot can't work without the two tokens. If `DISCORD_CHANNEL_ID` is blank, there are no daily posts or alerts, only slash commands. Any other setting can be left blank, which gives its default. They are all explained in [`.env.example`](.env.example).

Keep `.env` to yourself. Git already ignores it.

### 5. Choose Another Region (optional)

The default region is Brisbane. To find the ID of another one, run this and look for its name at `GeoRegionLevel` 2:

```bash
./scripts/discover-api.sh
```

It needs `curl` and `python3`. Then set `FPQ_GEO_REGION_ID` and `FPQ_DEFAULT_REGION_NAME` in `.env`.

The cycle rules have only been checked for Brisbane. If you change the region later, start again with an empty `data` folder, because the history isn't kept apart by region.

### 6. Start the Bot

```bash
mkdir data
docker compose up -d --build
```

- Create `data` yourself, as shown. Otherwise Docker creates it as root, and the bot can't write to it.
- On Linux, run `id`. If your user or group number isn't 1000, set `UID` and `GID` at the end of `.env`.
- The first start downloads about 200 MB of open data. Allow a few minutes before the first snapshot.

### 7. Check That It Works

- `docker logs fuel-price-bot` should show `Bot ready as ...`, and later `Snapshot: ... prices`.
- Run `/fuel-now` in Discord. If the slash commands aren't there yet, restart Discord.
- `docker ps` should show the container as `healthy` once the first snapshot is stored. It turns `unhealthy` when there has been no snapshot for 2 hours. Docker only shows this; it doesn't restart the bot.

At first the bot may say that it's still learning the current trend. That takes 3 days of live prices.

## Configuration Notes

- `DAILY_ALERT_HOUR` is in Brisbane time.
- `SNAPSHOT_MINUTES` can't be less than 5, to go easy on the API. If you set it above 40, the health check allows three times that instead of 2 hours.
- `CYCLE_ALERTS=false` turns off all three alerts, but not the daily post.
- `FUEL_DB_PATH` is where the database is. The Docker image sets it, so you only need it to run the bot without Docker.
- `STATUS_FILE` is where the status file goes. The default is a `public` folder next to the database.

### Status file

After each snapshot the bot writes `data/public/status.json`, so a dashboard on the same machine can show the prices without Discord. It has:

- `updated`: when the prices were read (UTC). If it's more than an hour or two old, the bot has stopped getting prices.
- `cheapest`: up to 3 stations, for the fuel in `fuel`. They are within `radiusKm` of `area` if you set `STATUS_SUBURB`, or anywhere in the region if not. Prices that haven't moved for 30 days are left out.
- `more`: the same `fuel`, `area`, `radiusKm` and `cheapest` for each fuel in `STATUS_MORE_FUEL_IDS`, in that order.
- `cycle`: what the bot makes of the price cycle. `action` is `fill`, `wait` or `none`. `day` is null when there's no regular cycle to count in. The whole of `cycle` is null if the fuel is a different kind from the one the alerts track, such as diesel prices with unleaded alerts.

To share it with another container, mount the `data/public` folder read-only. Don't mount the file itself: it's replaced each time, and the container would keep seeing the first one.

## Updating

```bash
git pull
docker compose up -d --build
```

A database made before December 2026 also has every repeated price in it. To shrink it once, run `docker compose stop`, make a copy of `data`, run the command below, and then `docker compose up -d`:

```bash
docker compose run --rm fuel-bot python -c "import store; print(store.compact())"
```

## Development

The tests need Python 3.12, but no tokens or network:

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
```

`bot/requirements.txt` has the exact version of every package, and is made from `bot/requirements.in`. To update it, use Python 3.12 and run:

```bash
pip install pip-tools
pip-compile --upgrade --strip-extras bot/requirements.in
```

## Legacy n8n Template

`n8n-workflow-fuel-alerts.json` is an old workflow that only sends the daily price list, and it's no longer maintained.
Many n8n servers block environment variables in workflows, so it has placeholders instead.
To use it, import it and replace the token, webhook URL and region in n8n.

## Files

| File | Purpose |
|------|---------|
| `bot/fuel_bot.py` | The Discord bot: commands, daily post and alerts |
| `bot/analysis.py` | Price cycle detection |
| `bot/nearby.py` | Finding stations around a suburb |
| `bot/store.py` | Price history in SQLite |
| `bot/status_file.py` | The status file for other programs |
| `bot/sources.py` | Fetching Queensland open data and AIP wholesale prices |
| `bot/charts.py` | Drawing the charts |
| `bot/healthcheck.py` | The container's health check |
| `bot/Dockerfile` | Docker image |
| `bot/requirements.in`, `bot/requirements.txt` | Python packages: the ones used directly, and exact versions of all |
| `requirements-dev.txt` | What the tests need |
| `tests/` | Tests |
| `docker-compose.yml` | Runs the bot |
| `.env.example` | Settings, with explanations |
| `scripts/discover-api.sh` | Lists the API's regions, brands and fuel types |
| `.github/` | Automatic tests and update suggestions |
| `n8n-workflow-fuel-alerts.json` | Old n8n workflow, for reference |

## Licence and Data

The code is under the [MIT licence](LICENSE). The data has its own terms:

- **Queensland open data** (price history): © State of Queensland, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The chart above is made from it.
- **Live prices** come from the [Queensland fuel price reporting scheme](https://www.treasury.qld.gov.au/policies-and-programs/fuel-in-queensland/). They have a data licence of their own, which you accept when you sign up for your token.
- **Wholesale prices**: © [Australian Institute of Petroleum](https://www.aip.com.au/). Your bot fetches them for your personal use. The figures aren't part of this repo.

This project isn't connected with the Queensland Government or the AIP.
