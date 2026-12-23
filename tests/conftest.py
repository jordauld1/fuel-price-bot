"""Shared test setup: no network, no Discord, a throwaway database."""

import asyncio
import os
import sys
import tempfile
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from discord import app_commands

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

# fuel_bot reads its settings on import, and needs these two to be set.
os.environ["DISCORD_BOT_TOKEN"] = "test"
os.environ["FPQ_SUBSCRIBER_TOKEN"] = "test"
# A snapshot in a test must not write to the real data folder.
_status_dir = tempfile.TemporaryDirectory()
os.environ["STATUS_FILE"] = os.path.join(_status_dir.name, "status.json")

import store  # noqa: E402


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "fuel.db"))
    store.init()


def fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock())
    )


def price(site_id, cents, fuel=2, changed="2026-10-07T01:00:00"):
    return {"SiteId": site_id, "FuelId": fuel, "Price": cents * 10, "TransactionDateUtc": changed}


def uses_until_cooldown(command, users=(1,), channels=(1,)):
    """How often `command` runs before its checks refuse, taking turns between users and channels."""
    now = datetime.now().astimezone()
    for n in range(100):
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=users[n % len(users)]), channel_id=channels[n % len(channels)], created_at=now
        )
        try:
            for check in command.checks:
                asyncio.run(check(interaction))
        except app_commands.CommandOnCooldown as e:
            return n, e.cooldown.per
    return None
