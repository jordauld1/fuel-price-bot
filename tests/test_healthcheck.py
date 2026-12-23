"""Tests for the container health check, run the way Docker runs it."""

import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import store

BOT = os.path.dirname(store.__file__)


def brisbane_now():
    return datetime.now(timezone(timedelta(hours=10))).replace(tzinfo=None)


def healthcheck(db_path, **env):
    run = subprocess.run(
        [sys.executable, "healthcheck.py"], cwd=BOT, capture_output=True, text=True,
        env={**os.environ, "FUEL_DB_PATH": str(db_path), "SNAPSHOT_MINUTES": "", **env},
    )
    assert run.stderr == "" and len(run.stdout.splitlines()) == 1
    return run.returncode, run.stdout.strip()


@pytest.mark.parametrize("zone", ["Australia/Brisbane", "UTC", "America/New_York"])
def test_fresh_snapshot_is_healthy_in_any_timezone(db, zone):
    store.note_snapshot(brisbane_now() - timedelta(minutes=115))
    assert healthcheck(store.DB_PATH, TZ=zone) == (0, "ok")


@pytest.mark.parametrize("snapshot_minutes, age, code", [
    ("30", 125, 1), ("oops", 125, 1), ("5", 115, 0), ("60", 125, 0), ("60", 185, 1),
])
def test_limit_follows_the_snapshot_interval(db, snapshot_minutes, age, code):
    store.note_snapshot(brisbane_now() - timedelta(minutes=age))
    result, text = healthcheck(store.DB_PATH, SNAPSHOT_MINUTES=snapshot_minutes)
    assert result == code and ("last price snapshot was" in text) == bool(code)


def test_no_snapshot_yet_is_unhealthy(db):
    assert healthcheck(store.DB_PATH) == (1, "no price snapshot stored yet")


def test_missing_database_is_unhealthy_and_not_created(tmp_path):
    code, text = healthcheck(tmp_path / "fuel.db")
    assert code == 1 and "can't read" in text
    assert list(tmp_path.iterdir()) == []


def test_reads_the_newest_snapshot_from_the_wal_while_a_write_is_open(db):
    old, new = brisbane_now() - timedelta(days=1), brisbane_now()
    store.note_snapshot(old)
    writer = sqlite3.connect(store.DB_PATH, timeout=0)
    try:
        # Committed but only in the WAL, then a second write left open.
        writer.execute("UPDATE kv SET v=? WHERE k='last_snapshot'", (new.strftime(store.TS_FORMAT),))
        writer.commit()
        writer.execute("INSERT INTO kv VALUES ('busy', '1')")
        assert healthcheck(store.DB_PATH) == (0, "ok")
        writer.commit()
    finally:
        writer.close()
    assert store.kv_get("busy") == "1"
