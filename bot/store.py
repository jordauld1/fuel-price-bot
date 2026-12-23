"""
SQLite price history.

Both data sources land in the same shape: a log of price *changes* per
(site, fuel), timestamped in Brisbane local time. The QLD open-data CSVs are
already a change log; live API snapshots are inserted the same way, keyed on
the API's own TransactionDateUtc so repeated snapshots don't duplicate rows.
That date also moves when a station confirms a price it already had, so those
repeats are left out, except for one a week (see REPEAT_KEEP_DAYS).

`coverage` records which days we actually have complete observations for.
Daily stats are only computed on covered days, so a gap in collection shows
up as a gap in the chart instead of a flat line of stale prices.
"""

import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta

DB_PATH = os.environ.get("FUEL_DB_PATH", "/app/data/fuel.db")
TS_FORMAT = "%Y-%m-%d %H:%M"

# A longer break between snapshots starts a new observing run. Each snapshot has
# every station's current price and when it changed, so a shorter break only
# loses the changes in between.
MAX_SNAPSHOT_GAP = timedelta(hours=12)

# A live price that only repeats the row before it is stored once that row is
# this old, so an unchanged price still shows it's current: analysis ignores
# stations with no row for STALE_DAYS, which has to be well above this.
REPEAT_KEEP_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    site_id INTEGER PRIMARY KEY,
    name TEXT, brand_id INTEGER, address TEXT, lat REAL, lng REAL
);
CREATE TABLE IF NOT EXISTS price_changes (
    site_id INTEGER NOT NULL,
    fuel_id INTEGER NOT NULL,
    ts TEXT NOT NULL,          -- Brisbane local, 'YYYY-MM-DD HH:MM'
    cents REAL NOT NULL,
    source TEXT NOT NULL,      -- 'csv' or 'api'
    PRIMARY KEY (site_id, fuel_id, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_changes_fuel_ts ON price_changes (fuel_id, ts);
CREATE TABLE IF NOT EXISTS coverage (day TEXT PRIMARY KEY, source TEXT);
CREATE TABLE IF NOT EXISTS tgp (
    day TEXT NOT NULL, product TEXT NOT NULL, cents REAL NOT NULL,
    PRIMARY KEY (day, product)
);
CREATE TABLE IF NOT EXISTS ingested (resource TEXT PRIMARY KEY, ingested_at TEXT, rows INTEGER);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)


# --- sites ------------------------------------------------------------------

def upsert_sites(rows: list[tuple]):
    """rows: (site_id, name, brand_id, address, lat, lng)"""
    with connect() as c:
        c.executemany(
            "INSERT INTO sites VALUES (?,?,?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET "
            "name=excluded.name, brand_id=excluded.brand_id, address=excluded.address, "
            "lat=excluded.lat, lng=excluded.lng",
            rows,
        )


def site_ids() -> set[int]:
    with connect() as c:
        return {r[0] for r in c.execute("SELECT site_id FROM sites")}


# --- price changes ----------------------------------------------------------

def _is_repeat(last: tuple[str, float] | None, ts: str, cents: float) -> bool:
    """Whether a live price adds nothing to `last`, the (ts, cents) before it."""
    if last is None or last[1] != cents:
        return False
    age = datetime.strptime(ts, TS_FORMAT) - datetime.strptime(last[0], TS_FORMAT)
    return age < timedelta(days=REPEAT_KEEP_DAYS)


def add_changes(rows: list[tuple], source: str) -> int:
    """rows: (site_id, fuel_id, ts_local, cents). Repeats from the API are left
    out. Returns rows inserted."""
    with connect() as c:
        before = c.total_changes
        for site, fuel, ts, cents in sorted(rows, key=lambda r: r[2]):
            if source == "api":
                last = c.execute(
                    "SELECT ts, cents FROM price_changes WHERE site_id=? AND fuel_id=? AND ts<=? "
                    "ORDER BY ts DESC LIMIT 1",
                    (site, fuel, ts),
                ).fetchone()
                if _is_repeat(last, ts, cents):
                    continue
            c.execute("INSERT OR IGNORE INTO price_changes VALUES (?,?,?,?,?)", (site, fuel, ts, cents, source))
        return c.total_changes - before


def compact() -> int:
    """Remove the repeats that add_changes now leaves out, and shrink the file.
    Returns rows removed.

    Only needed once, for a database from before that, so the bot never calls
    it. Stop the bot and back up data/ first, then run:
    docker compose run --rm fuel-bot python -c "import store; print(store.compact())"
    """
    removed = 0
    with connect() as c:
        for key in c.execute("SELECT DISTINCT site_id, fuel_id FROM price_changes").fetchall():
            last, repeats = None, []
            for ts, cents, source in c.execute(
                "SELECT ts, cents, source FROM price_changes WHERE site_id=? AND fuel_id=? ORDER BY ts", key
            ):
                if source == "api" and _is_repeat(last, ts, cents):
                    repeats.append((*key, ts))
                else:
                    last = ts, cents
            c.executemany("DELETE FROM price_changes WHERE site_id=? AND fuel_id=? AND ts=?", repeats)
            removed += len(repeats)
    with connect() as c:  # not possible inside the transaction above
        c.execute("VACUUM")
    return removed


def load_changes(fuel_id: int, since: datetime) -> list[tuple[int, str, float]]:
    """All changes for a fuel from `since` onward, ordered by site then time."""
    with connect() as c:
        return c.execute(
            "SELECT site_id, ts, cents FROM price_changes "
            "WHERE fuel_id=? AND ts>=? ORDER BY site_id, ts",
            (fuel_id, since.strftime(TS_FORMAT)),
        ).fetchall()


def mark_coverage(days: list[date], source: str):
    with connect() as c:
        c.executemany(
            "INSERT OR IGNORE INTO coverage VALUES (?,?)",
            [(d.isoformat(), source) for d in days],
        )


def covered_days(since: date) -> set[date]:
    with connect() as c:
        return {
            date.fromisoformat(r[0])
            for r in c.execute("SELECT day FROM coverage WHERE day>=?", (since.isoformat(),))
        }


def note_snapshot(now: datetime):
    """Record that a live snapshot was stored at `now` (Brisbane local)."""
    stamp = now.strftime(TS_FORMAT)
    last = kv_get("last_snapshot")
    if last is None or now - datetime.strptime(last, TS_FORMAT) > MAX_SNAPSHOT_GAP:
        kv_set("observing_since", stamp)
    kv_set("last_snapshot", stamp)


def observing_since() -> datetime | None:
    """Start of the current unbroken run of live snapshots, Brisbane local."""
    since = kv_get("observing_since")
    return datetime.strptime(since, TS_FORMAT) if since else None


# --- wholesale (terminal gate) prices ---------------------------------------

def upsert_tgp(rows: list[tuple[str, str, float]]):
    """rows: (day_iso, product, cents)"""
    with connect() as c:
        c.executemany("INSERT OR REPLACE INTO tgp VALUES (?,?,?)", rows)


def load_tgp(product: str, since: date) -> dict[date, float]:
    with connect() as c:
        return {
            date.fromisoformat(d): v
            for d, v in c.execute(
                "SELECT day, cents FROM tgp WHERE product=? AND day>=? ORDER BY day",
                (product, since.isoformat()),
            )
        }


# --- bookkeeping --------------------------------------------------------------

def is_ingested(resource: str) -> bool:
    with connect() as c:
        return c.execute("SELECT 1 FROM ingested WHERE resource=?", (resource,)).fetchone() is not None


def mark_ingested(resource: str, rows: int):
    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO ingested VALUES (?,?,?)",
            (resource, datetime.now().isoformat(timespec="seconds"), rows),
        )


def kv_get(k: str) -> str | None:
    with connect() as c:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r[0] if r else None


def kv_set(k: str, v: str):
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, v))
