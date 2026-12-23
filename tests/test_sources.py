"""Tests for the outside price sources: Queensland open data and AIP (no network)."""

import asyncio
import io
from contextlib import asynccontextmanager
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import openpyxl
import pytest

import sources
import store

pytestmark = pytest.mark.usefixtures("db")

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


def workbook(**sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name.replace("_", " "))
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_tgp_xlsx_finds_the_city_wherever_its_column_is():
    day = datetime(2026, 12, 18)
    data = workbook(
        Notes=[["Prices include GST"]],
        Petrol_TGP=[["AVERAGE ULP TGPS", "Sydney", "Brisbane"], [day, 199.9, 187.3]],
        Diesel_TGP=[["AVERAGE DIESEL TGPS", None, "BRISBANE ", "Sydney"], [day, None, 220, 230.0]],
    )
    assert sources.parse_tgp_xlsx(data) == [("2026-12-18", "ULP", 187.3), ("2026-12-18", "Diesel", 220.0)]
    assert sources.parse_tgp_xlsx(data, "Sydney") == [("2026-12-18", "ULP", 199.9), ("2026-12-18", "Diesel", 230.0)]


def test_parse_tgp_xlsx_skips_a_missing_sheet_and_rows_without_a_price():
    rows = [["", "Brisbane"], [datetime(2026, 12, 17), None], ["Average", 187.0], [datetime(2026, 12, 18), 187.3]]
    assert sources.parse_tgp_xlsx(workbook(Petrol_TGP=rows)) == [("2026-12-18", "ULP", 187.3)]
    assert sources.parse_tgp_xlsx(workbook(Something_else=rows)) == []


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


# --- Queensland open data ------------------------------------------------------

CSV_HEADER = (
    "SiteId,Site_Name,Site_Brand,Sites_Address_Line_1,Site_Suburb,Site_State,Site_Post_Code,"
    "Site_Latitude,Site_Longitude,Fuel_Type,Price,TransactionDateutc"
)


def csv_row(site=1, fuel="Unleaded", tenths=1899, ts="01/10/2026 02:30"):
    """`tenths`: the file has prices in tenths of a cent."""
    return f'{site},"Shop, Fuel & Co",BP,1 Some St,Milton,QLD,4064,-27.47,153.0,{fuel},{tenths},{ts}'


def parse_csv(tmp_path, *rows, header=CSV_HEADER, sites=(1, 2)):
    path = tmp_path / "month.csv"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return sources.parse_month_csv(str(path), set(sites))


@pytest.mark.parametrize("ts", [
    "01/10/2026 02:30", "01/10/2026 02:30:59", "2026-10-01 02:30:59", "2026-10-01T02:30:59", " 01/10/2026 02:30 ",
])
def test_month_csv_reads_every_date_format_as_utc(tmp_path, ts):
    assert parse_csv(tmp_path, csv_row(ts=ts)) == [(1, 2, "2026-10-01 12:30", 189.9)]


def test_month_csv_goes_by_position_as_headers_vary(tmp_path):
    """Some months start with a byte order mark."""
    for header in ("\ufeff" + CSV_HEADER, CSV_HEADER.lower().replace("_", " ")):
        rows = parse_csv(tmp_path, csv_row(), csv_row(site=2, fuel="e10", tenths=1799, ts="31/10/2026 20:00"), header=header)
        assert rows == [(1, 2, "2026-10-01 12:30", 189.9), (2, 12, "2026-11-01 06:00", 179.9)]


@pytest.mark.parametrize("row", [
    csv_row(site=3),  # in another region
    csv_row(site=""), csv_row(site="n/a"),
    csv_row(fuel="Hydrogen"), csv_row(fuel=""),
    csv_row(tenths="n/a"), csv_row(tenths=""),
    csv_row(tenths=9999), csv_row(tenths=0), csv_row(tenths=18990),  # 9999: the fuel is unavailable
    csv_row(ts=""), csv_row(ts="yesterday"), csv_row(ts="31/02/2026 02:30"),
    "1,BP Milton,BP", "",
])
def test_month_csv_skips_rows_it_cannot_use(tmp_path, row):
    good = csv_row(site=2)
    assert parse_csv(tmp_path, row, good) == [(2, 2, "2026-10-01 12:30", 189.9)]


def test_month_csv_can_be_empty(tmp_path):
    assert parse_csv(tmp_path) == [] and parse_csv(tmp_path, header="") == []


class CatalogueSession:
    """Answers with each dataset's files, as {name: url}; an unknown dataset is a 404."""

    def __init__(self, datasets):
        self.datasets = datasets
        self.requested = []

    @asynccontextmanager
    async def get(self, url, params):
        assert url == sources.CKAN
        self.requested.append(params["id"])
        if params["id"] not in self.datasets:
            yield SimpleNamespace(status=404, json=AsyncMock(return_value={"success": False}))
            return
        files = self.datasets[params["id"]]
        resources = [{"id": f"id-{name}", "name": name, "url": link} for name, link in files.items()]
        yield SimpleNamespace(status=200, json=AsyncMock(return_value={"result": {"resources": resources}}))


def test_list_monthly_csvs(monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 2, 10)

    monkeypatch.setattr(sources, "date", Today)
    session = CatalogueSession({
        "fuel-price-reporting": {"Fuel Prices November 2023": "nov.csv", "Fuel Prices December 2023": "dec.CSV"},
        "fuel-price-reporting-2024": {
            "Fuel prices february 2024": "feb.csv", "Fuel Prices January 2024": "jan.csv",
            "Column explanation": "columns.txt", "All of 2024": "all.csv",
        },
        "fuel-price-reporting-2026": {"Fuel Prices January 2026": "jan26.csv"},  # and none for 2025
    })
    found = asyncio.run(sources.list_monthly_csvs(session, date(2023, 12, 15)))
    assert session.requested == [
        "fuel-price-reporting", "fuel-price-reporting-2024", "fuel-price-reporting-2025", "fuel-price-reporting-2026",
    ]
    assert found == [
        (date(2023, 12, 1), "id-Fuel Prices December 2023", "dec.CSV"),
        (date(2024, 1, 1), "id-Fuel Prices January 2024", "jan.csv"),
        (date(2024, 2, 1), "id-Fuel prices february 2024", "feb.csv"),
        (date(2026, 1, 1), "id-Fuel Prices January 2026", "jan26.csv"),
    ]
