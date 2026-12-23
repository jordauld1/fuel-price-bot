"""
External data sources for price history.

- QLD open data: monthly CSVs of every reported price change, published on
  data.qld.gov.au a few weeks after each month ends. Used to backfill history.
- AIP terminal gate prices: daily Brisbane wholesale ULP and diesel prices,
  used to measure retail margin. The full history is a spreadsheet updated on
  Fridays; a web page has the last 5 business days, updated each weekday.
"""

import calendar
import csv
import io
import logging
import re
import tempfile
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

import aiohttp
import openpyxl

import store

log = logging.getLogger("fuelbot.sources")

CKAN = "https://www.data.qld.gov.au/api/3/action/package_show"
AIP_PAGE = "https://www.aip.com.au/historical-ulp-and-diesel-tgp-data"
AIP_DAILY_PAGE = "https://www.aip.com.au/pricing/terminal-gate-prices"
UA = {"User-Agent": "fuel-price-bot (+https://github.com/jordauld1/fuel-price-bot)"}

# CSV fuel names -> API FuelId
CSV_FUELS = {
    "Unleaded": 2,
    "e10": 12,
    "Diesel": 3,
    "PULP 95/96 RON": 5,
    "PULP 98 RON": 8,
    "Premium Diesel": 14,
    "LPG": 4,
    "e85": 19,
}

# Prices outside this range (c/L) aren't real. The fuel API, for one, sends
# 999.9 for a fuel that's unavailable.
MIN_CENTS, MAX_CENTS = 50, 600

AEST_OFFSET = timedelta(hours=10)
_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_TS_FORMATS = ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S")


def utc_to_local(ts: datetime) -> str:
    return (ts + AEST_OFFSET).strftime("%Y-%m-%d %H:%M")


def _parse_csv_ts(raw: str) -> datetime | None:
    raw = raw.strip()
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return None


# --- QLD open data ------------------------------------------------------------

def _dataset_id(year: int) -> str:
    # The 2023 dataset predates the -YYYY naming convention.
    return "fuel-price-reporting" if year == 2023 else f"fuel-price-reporting-{year}"


async def list_monthly_csvs(session: aiohttp.ClientSession, since: date) -> list[tuple[date, str, str]]:
    """Returns (month_start, resource_id, url) for monthly CSVs from `since` on."""
    found = []
    for year in range(since.year, date.today().year + 1):
        async with session.get(CKAN, params={"id": _dataset_id(year)}) as r:
            if r.status != 200:
                log.warning("Open data: no dataset for %s (HTTP %s)", year, r.status)
                continue
            data = await r.json()
        for res in data["result"]["resources"]:
            if not res.get("url", "").lower().endswith(".csv"):
                continue
            m = re.search(r"(" + "|".join(_MONTHS) + r")\s+(\d{4})", res.get("name", ""), re.I)
            if not m:
                continue
            month = date(int(m.group(2)), _MONTHS[m.group(1).lower()], 1)
            if month >= since.replace(day=1):
                found.append((month, res["id"], res["url"]))
    return sorted(found)


def parse_month_csv(path: str, sites: set[int]) -> list[tuple[int, int, str, float]]:
    """Parse one monthly CSV into change rows for the given sites.
    Columns are read by position: header spelling varies between months."""
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        next(reader, None)
        for row in reader:
            if len(row) < 12:
                continue
            try:
                site = int(row[0])
            except ValueError:
                continue
            fuel = CSV_FUELS.get(row[9].strip())
            if site not in sites or fuel is None:
                continue
            ts = _parse_csv_ts(row[11])
            try:
                cents = float(row[10]) / 10
            except ValueError:
                continue
            if ts is None or not MIN_CENTS <= cents <= MAX_CENTS:
                continue
            rows.append((site, fuel, utc_to_local(ts), cents))
    return rows


def month_days(month: date) -> list[date]:
    n = calendar.monthrange(month.year, month.month)[1]
    return [month.replace(day=d) for d in range(1, n + 1)]


async def ingest_open_data(session: aiohttp.ClientSession, months_back: int, to_thread) -> int:
    """Download and ingest any monthly CSVs not yet stored. Returns months ingested."""
    today = date.today()
    y, m = today.year, today.month - months_back
    while m <= 0:
        y, m = y - 1, m + 12
    since = date(y, m, 1)

    sites = await to_thread(store.site_ids)
    if not sites:
        log.warning("Open data: no sites loaded yet, skipping backfill")
        return 0

    done = 0
    for month, rid, url in await list_monthly_csvs(session, since):
        if await to_thread(store.is_ingested, rid):
            continue
        with tempfile.NamedTemporaryFile(suffix=".csv") as tmp:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=600)) as r:
                r.raise_for_status()
                async for chunk in r.content.iter_chunked(1 << 16):
                    tmp.write(chunk)
            tmp.flush()
            rows = await to_thread(parse_month_csv, tmp.name, sites)
        added = await to_thread(store.add_changes, rows, "csv")
        await to_thread(store.mark_coverage, month_days(month), "csv")
        await to_thread(store.mark_ingested, rid, len(rows))
        log.info("Open data: %s ingested (%d rows, %d new)", month.strftime("%b %Y"), len(rows), added)
        done += 1
    return done


# --- AIP terminal gate prices -------------------------------------------------

def parse_tgp_xlsx(data: bytes, city: str = "Brisbane") -> list[tuple[str, str, float]]:
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for sheet, product in (("Petrol TGP", "ULP"), ("Diesel TGP", "Diesel")):
        if sheet not in wb.sheetnames:
            continue
        rows = wb[sheet].iter_rows(values_only=True)
        header = next(rows)
        col = next(i for i, h in enumerate(header) if h and city.lower() in str(h).lower())
        for r in rows:
            d, v = r[0], r[col]
            if isinstance(d, datetime) and isinstance(v, (int, float)):
                out.append((d.date().isoformat(), product, float(v)))
    return out


class _TableParser(HTMLParser):
    """Collects every table as (nearest heading above it, rows of cell text)."""

    def __init__(self):
        super().__init__()
        self.tables: list[tuple[str, list[list[str]]]] = []
        self._heading = ""
        self._inside = None  # "heading" or "cell" while its text is being read

    def handle_starttag(self, tag, attrs):
        if re.fullmatch(r"h[1-6]", tag):
            self._heading, self._inside = "", "heading"
        elif tag == "table":
            self.tables.append((self._heading, []))
        elif tag == "tr" and self.tables:
            self.tables[-1][1].append([])
        elif tag in ("th", "td") and self.tables and self.tables[-1][1]:
            self.tables[-1][1][-1].append("")
            self._inside = "cell"

    def handle_endtag(self, tag):
        if tag in ("th", "td", "tr", "table") or re.fullmatch(r"h[1-6]", tag):
            self._inside = None

    def handle_data(self, data):
        if self._inside == "heading":
            self._heading += data
        elif self._inside == "cell":
            self.tables[-1][1][-1][-1] += data


def _parse_page_date(raw: str) -> date | None:
    """'Thursday, 17th December 2026' -> date"""
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\s+(\d{4})", raw, re.I)
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    try:
        return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    except ValueError:
        return None


def parse_tgp_page(page: str, city: str = "Brisbane") -> list[tuple[str, str, float]]:
    """Parse AIP's daily page: one table per product, cities down, days across.
    Returns [] if the layout isn't recognised."""
    parser = _TableParser()
    parser.feed(page)
    out = []
    for heading, rows in parser.tables:
        products = [p for word, p in (("petrol", "ULP"), ("diesel", "Diesel")) if word in heading.lower()]
        # A heading naming both can't say which product the table is.
        if len(products) != 1 or not rows:
            continue
        days = [_parse_page_date(cell) for cell in rows[0]]
        for row in rows[1:]:
            # A row of another width doesn't line up with the dates.
            if not row or len(row) != len(days) or city.lower() not in row[0].lower():
                continue
            for d, cell in zip(days, row):
                try:
                    cents = float(cell)
                except ValueError:
                    continue
                if d is not None and MIN_CENTS <= cents <= MAX_CENTS:
                    out.append((d.isoformat(), products[0], cents))
    return out


async def _refresh_tgp_sheet(session: aiohttp.ClientSession, to_thread) -> list[tuple[str, str, float]]:
    async with session.get(AIP_PAGE, headers=UA) as r:
        r.raise_for_status()
        page = await r.text()
    links = re.findall(r'href="([^"]*AIP_TGP_Data_[^"]*\.xlsx)"', page)
    if not links:
        raise RuntimeError("AIP page has no TGP spreadsheet link (layout changed?)")
    # Each update gets a new link, so a known one has nothing new in it.
    if await to_thread(store.kv_get, "tgp_sheet") == links[0]:
        return []
    async with session.get(links[0], headers=UA) as r:
        r.raise_for_status()
        data = await r.read()
    rows = await to_thread(parse_tgp_xlsx, data)
    if not rows:
        raise RuntimeError("AIP spreadsheet has no prices (layout changed?)")
    await to_thread(store.upsert_tgp, rows)
    await to_thread(store.kv_set, "tgp_sheet", links[0])
    return rows


async def _refresh_tgp_daily(session: aiohttp.ClientSession, to_thread) -> list[tuple[str, str, float]]:
    async with session.get(AIP_DAILY_PAGE, headers=UA) as r:
        r.raise_for_status()
        page = await r.text()
    rows = parse_tgp_page(page)
    if not rows:
        raise RuntimeError("AIP daily page has no prices (layout changed?)")
    await to_thread(store.upsert_tgp, rows)
    return rows


async def refresh_tgp(session: aiohttp.ClientSession, to_thread) -> int:
    """Update wholesale prices from both AIP sources. Raises only if both fail."""
    rows, errors = [], []
    # Spreadsheet first, so the fresher daily page wins where they overlap.
    for name, refresh in (("spreadsheet", _refresh_tgp_sheet), ("daily page", _refresh_tgp_daily)):
        try:
            rows += await refresh(session, to_thread)
        except Exception as e:
            log.exception("TGP: %s failed", name)
            errors.append(e)
    if len(errors) == 2:
        raise RuntimeError("TGP: spreadsheet and daily page both failed") from errors[-1]
    log.info("TGP: %d rows, latest %s", len(rows), max(r[0] for r in rows) if rows else "-")
    return len(rows)
