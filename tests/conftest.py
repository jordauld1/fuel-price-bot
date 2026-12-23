"""Shared test setup: no network, no Discord, a throwaway database."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

# fuel_bot reads its settings on import, and needs these two to be set.
os.environ["DISCORD_BOT_TOKEN"] = "test"
os.environ["FPQ_SUBSCRIBER_TOKEN"] = "test"

import store  # noqa: E402


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "fuel.db"))
    store.init()
