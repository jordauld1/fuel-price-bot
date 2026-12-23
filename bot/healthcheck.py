"""
Container health check: exits 1 with a one-line reason unless a price snapshot
was stored recently. Runs beside the bot, so it uses only the standard library
and opens the database read-only: it can't create it or hold up the bot's writes.
"""

import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import store

# Allows a few failed snapshots, so a short API outage doesn't raise an alert.
MIN_LIMIT_MINUTES = 120


def limit_minutes() -> int:
    try:
        snapshot_minutes = int(os.environ.get("SNAPSHOT_MINUTES", ""))
    except ValueError:
        snapshot_minutes = 30  # the bot's own default
    return max(3 * snapshot_minutes, MIN_LIMIT_MINUTES)


def last_snapshot() -> datetime | None:
    # Not immutable=1: that skips the WAL, where the newest snapshot may still be.
    uri = Path(store.DB_PATH).absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as c:
        row = c.execute("SELECT v FROM kv WHERE k='last_snapshot'").fetchone()
    return datetime.strptime(row[0], store.TS_FORMAT) if row else None


def problem() -> str | None:
    """Why the bot is unhealthy, or None."""
    try:
        last = last_snapshot()
    except (sqlite3.Error, ValueError) as e:
        return f"can't read the last snapshot time: {e}"
    if last is None:
        return "no price snapshot stored yet"
    # Stored in Brisbane time (UTC+10, no daylight saving), whatever TZ is here.
    now = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=10)
    if now - last > timedelta(minutes=limit_minutes()):
        return f"last price snapshot was {last:%Y-%m-%d %H:%M}, over {limit_minutes()} minutes ago"
    return None


if __name__ == "__main__":
    reason = problem()
    print(reason or "ok")
    sys.exit(1 if reason else 0)
