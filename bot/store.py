"""
SQLite price history.

Both data sources land in the same shape: a log of price *changes* per
(site, fuel), timestamped in Brisbane local time. The QLD open-data CSVs are
already a change log; live API snapshots are inserted the same way, keyed on
the API's own TransactionDateUtc so repeated snapshots don't duplicate rows.

`coverage` records which days we actually have complete observations for.
Daily stats are only computed on covered days, so a gap in collection shows
up as a gap in the chart instead of a flat line of stale prices.
"""

import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime

DB_PATH = os.environ.get("FUEL_DB_PATH", "/app/data/fuel.db")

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

def add_changes(rows: list[tuple], source: str) -> int:
    """rows: (site_id, fuel_id, ts_local, cents). Returns rows inserted."""
    with connect() as c:
        before = c.total_changes
        c.executemany(
            "INSERT OR IGNORE INTO price_changes VALUES (?,?,?,?,?)",
            [(*r, source) for r in rows],
        )
        return c.total_changes - before


def load_changes(fuel_id: int, since: datetime) -> list[tuple[int, str, float]]:
    """All changes for a fuel from `since` onward, ordered by site then time."""
    with connect() as c:
        return c.execute(
            "SELECT site_id, ts, cents FROM price_changes "
            "WHERE fuel_id=? AND ts>=? ORDER BY site_id, ts",
            (fuel_id, since.strftime("%Y-%m-%d %H:%M")),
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
