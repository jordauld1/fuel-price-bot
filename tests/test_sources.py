"""Tests for the wholesale price sources (no network)."""

import asyncio
import io
import os
import sys
from datetime import date, datetime

import openpyxl
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

import sources  # noqa: E402
import store  # noqa: E402

DAYS = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"]
ULP = [187.5, 187.3, 187.5, 188.1, 189.5]
DIESEL = [221.3, 220.3, 220.5, 220.7, 221.4]
SHEET_URL = "https://aip.example/AIP_TGP_Data_18-Dec-2026.xlsx"


def daily_table(heading, brisbane):
    """One product's table, in the markup AIP uses."""
    header = "".join(
        f"<th>{d}</th>"
        for d in (
            "Thursday, 17th December 2026", "Friday, 18th December 2026", "Monday, 21st December 2026",
            "Tuesday, 22nd December 2026", "Wednesday, 23rd December 2026",
        )
    )
    rows = "".join(
        f'<tr><td><a href="https://aip.example/{city}">{city}</a></td>'
        + "".join(f"<td>{v}</td>" for v in values) + "</tr>"
        for city, values in (("Sydney", [199.9] * 5), ("Brisbane", brisbane), ("Perth", [177.7] * 5))
    )
    return (
        f'<h2>{heading}</h2><div class="tgptable table-wrap"><table border="1" class="tgptable">'
        f"<tr><th>Location</th>{header}</tr>{rows}</table></div>"
    )


DAILY_PAGE = (
    "<h2> Terminal Gate Prices</h2>"
    + daily_table("Petrol (ULP, cents per litre, inclusive of GST)", ULP)
    + daily_table("Diesel (cents per litre, inclusive of GST)", DIESEL)
    + "<h3>About</h3><p>Historical Petrol and Diesel TGP data is available.</p>"
)


def spreadsheet(rows):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name in ("Petrol TGP", "Diesel TGP"):
        ws = wb.create_sheet(name)
        ws.append(["AVERAGE ULP TGPS", "Sydney", "Brisbane"])
        for day, cents in rows:
            ws.append([datetime.fromisoformat(day), 199.9, cents])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class FakeResponse:
    def __init__(self, body):
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.body is None:
            raise RuntimeError("HTTP 500")

    async def text(self):
        return self.body

    async def read(self):
        return self.body


class FakeSession:
    """Serves `pages` by URL; anything else is an HTTP error."""

    def __init__(self, pages):
        self.pages = pages
        self.requested = []

    def get(self, url, **kwargs):
        self.requested.append(url)
        return FakeResponse(self.pages.get(url))


HISTORY = {
    sources.AIP_PAGE: f'<a href="{SHEET_URL}">Download</a>',
    # The 18th differs from the daily page, to show which source wins.
    SHEET_URL: spreadsheet([("2026-12-16", 187.6), ("2026-12-18", 150.0)]),
}
DAILY = {sources.AIP_DAILY_PAGE: DAILY_PAGE}


@pytest.fixture(autouse=True)
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "fuel.db"))
    store.init()


def refresh(session):
    return asyncio.run(sources.refresh_tgp(session, asyncio.to_thread))


def stored(product="ULP"):
    return {d.isoformat(): v for d, v in store.load_tgp(product, date(2026, 12, 1)).items()}


def test_parse_tgp_page_reads_both_products():
    assert sources.parse_tgp_page(DAILY_PAGE) == (
        [(d, "ULP", v) for d, v in zip(DAYS, ULP)] + [(d, "Diesel", v) for d, v in zip(DAYS, DIESEL)]
    )


def test_parse_tgp_page_skips_cells_that_are_not_prices():
    page = daily_table("Petrol (ULP)", ["n/a", "", 18.8, 1885, 189.5])
    assert sources.parse_tgp_page(page) == [("2026-12-23", "ULP", 189.5)]


@pytest.mark.parametrize(
    "page",
    [
        "",
        "<h2>Petrol</h2><p>No tables today.</p>",
        "<h2>Petrol</h2><table></table>",
        "<h2>Petrol</h2><table><tr></tr><tr></tr></table>",
        daily_table("Prices", ULP),  # no way to tell which product
        daily_table("Petrol and Diesel", ULP),
    ],
)
def test_parse_tgp_page_returns_nothing_for_unknown_layout(page):
    assert sources.parse_tgp_page(page) == []


def test_refresh_stores_both_sources_and_daily_page_wins():
    refresh(FakeSession(HISTORY | DAILY))
    assert stored() == {"2026-12-16": 187.6} | dict(zip(DAYS, ULP))
    assert stored("Diesel") == {"2026-12-16": 187.6} | dict(zip(DAYS, DIESEL))


def test_refresh_keeps_daily_page_when_spreadsheet_fails():
    refresh(FakeSession(DAILY))
    assert stored() == dict(zip(DAYS, ULP))


@pytest.mark.parametrize("daily", [{}, {sources.AIP_DAILY_PAGE: "<h2>New look!</h2>"}])
def test_refresh_keeps_spreadsheet_when_daily_page_fails(daily):
    refresh(FakeSession(HISTORY | daily))
    assert stored() == {"2026-12-16": 187.6, "2026-12-18": 150.0}


def test_refresh_raises_when_both_fail():
    with pytest.raises(RuntimeError):
        refresh(FakeSession({}))


def test_refresh_downloads_each_spreadsheet_once():
    session = FakeSession(HISTORY | DAILY)
    refresh(session)
    refresh(session)
    assert session.requested.count(SHEET_URL) == 1

    newer = "https://aip.example/AIP_TGP_Data_24-Dec-2026.xlsx"
    session.pages |= {
        sources.AIP_PAGE: f'<a href="{newer}">Download</a>',
        newer: spreadsheet([("2026-12-24", 190.0)]),
    }
    refresh(session)
    assert session.requested.count(newer) == 1 and stored()["2026-12-24"] == 190.0


def test_refresh_retries_spreadsheet_that_could_not_be_read():
    session = FakeSession(HISTORY | DAILY | {SHEET_URL: None})
    refresh(session)
    session.pages |= HISTORY
    refresh(session)
    assert stored()["2026-12-16"] == 187.6
