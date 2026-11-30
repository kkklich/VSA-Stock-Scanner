"""13F parsing, disclosure chronology, failure retention and nonblocking API reads."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from defusedxml.common import DefusedXmlException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import settings
from app.db.institutional_repository import InstitutionalRepository
from app.db.models import InstitutionalManagerRow
from app.main import app
from app.routers import institutional
from app.services.institutional_service import InstitutionalService, holding_events
from app.services.sec_13f_client import Sec13FClient, parse_information_table

CUSIP = "037833100"
CIK = "0001067983"


def position(shares=100, **extra):
    return {"cusip": CUSIP, "shares": shares, "value": shares * 200, **extra}


def filing(report="2026-03-31", published="2026-05-15", shares=100, **extra):
    return {
        "accession": "0001193125-26-000001", "reportDate": report,
        "publicationDate": published, "acceptedAt": f"{published}T20:05:00+00:00",
        "sourceUrl": "https://www.sec.gov/Archives/edgar/data/1067983/test-index.html",
        "amendment": False, "amendmentType": "", "confidential": False,
        "holdings": {CUSIP: position(shares)}, **extra,
    }


def state(*filings):
    return {"name": "Berkshire Hathaway", "mappings": {CUSIP: "aapl.us"},
            "filings": list(filings)}


def table_row(shares="100", value="20000", **fields):
    values = {"nameOfIssuer": "APPLE INC", "titleOfClass": "COM", "cusip": CUSIP,
              "sshPrnamtType": "SH", "sshPrnamt": shares, "value": value, **fields}
    return "<infoTable>" + "".join(f"<{k}>{v}</{k}>" for k, v in values.items()) + "</infoTable>"


def table(*rows):
    return ('<informationTable xmlns="urn:test">' + "".join(rows) + '</informationTable>').encode()


def test_xml_aggregates_equity_rows_and_excludes_options_debt_warrants():
    result = parse_information_table(table(
        table_row(), table_row(shares="50", value="10000"),
        table_row(putCall="Put"), table_row(sshPrnamtType="PRN"),
        table_row(titleOfClass="WARRANTS"),
    ))
    assert result[CUSIP]["shares"] == 150
    assert result[CUSIP]["value"] == 30000
    assert parse_information_table(table(table_row()), 1000)[CUSIP]["value"] == 20000000


def test_xml_rejects_bad_quantities_and_entities():
    with pytest.raises(ValueError):
        parse_information_table(table(table_row(shares="NaN")))
    with pytest.raises(DefusedXmlException):
        parse_information_table(
            b'<!DOCTYPE a [<!ENTITY x "boom">]><informationTable>&x;</informationTable>'
        )


def test_no_baseline_or_missing_quarter_is_never_an_inferred_purchase():
    records = state(filing(), filing("2026-09-30", "2026-11-15", 200))
    events = holding_events(CIK, records, "aapl.us")
    assert [row.status for row in events] == ["reported", "reported"]
    assert all(row.change_shares is None for row in events)


def test_quarterly_changes_use_shares_and_do_not_claim_absence_is_a_sale():
    records = state(filing(), filing("2026-06-30", "2026-08-15", 120),
                    filing("2026-09-30", "2026-11-15", holdings={}, confidential=True))
    events = holding_events(CIK, records, "aapl.us")
    assert events[1].status == "increased"
    assert events[1].change_shares == 20
    assert events[1].change_percent == 20
    missing = events[2]
    assert missing.status == "not_reported"
    assert missing.shares is None and missing.value is None
    assert missing.change_percent is None and missing.confidential


def test_late_restatement_does_not_change_what_was_known_at_earlier_filing():
    records = state(
        filing(), filing("2026-06-30", "2026-08-15", 120),
        filing(published="2026-09-01", shares=80, amendment=True, amendmentType="RESTATEMENT"),
        filing("2026-09-30", "2026-11-15", 60),
    )
    events = holding_events(CIK, records, "aapl.us")
    assert events[1].change_percent == 20  # not 50% using the future restatement
    assert events[2].shares == 80 and events[2].amendment
    assert events[3].previous_shares == 120 and events[3].change_percent == -50


def test_additive_amendments_keep_base_rows_and_are_not_used_without_a_base():
    addition = filing(shares=50, published="2026-05-20", amendment=True,
                      amendmentType="NEW HOLDINGS")
    assert holding_events(CIK, state(addition), "aapl.us") == []
    records = state(filing(), addition)
    events = holding_events(CIK, records, "aapl.us")
    assert events[1].shares == 150
    assert records["filings"][0]["holdings"][CUSIP]["shares"] == 100


async def test_failed_refresh_retains_last_good_snapshot_and_has_retry_cooldown(monkeypatch):
    monkeypatch.setattr(settings, "institutional_manager_ciks", CIK)
    repo = InstitutionalRepository()
    saved = {**state(filing()), "updatedAt": "2026-11-01T10:00:00+00:00"}
    await repo.save(CIK, saved)
    service = InstitutionalService(repo)
    client = AsyncMock()
    client.submissions.side_effect = httpx.ConnectError("SEC offline")
    await service.refresh_manager(CIK, client)
    result = await service.response("aapl.us")
    assert not result.refreshing
    assert result.holdings[0].shares == 100
    assert result.managers[0].updated_at == saved["updatedAt"]
    assert result.managers[0].warnings == ["fetch_failed"]


async def test_refresh_reuses_stored_filings_and_identifier_mappings():
    repo = InstitutionalRepository()
    existing = filing()
    await repo.save(CIK, state(existing))
    client = AsyncMock()
    client.submissions.return_value = ("Berkshire Hathaway", [existing])
    client.map_cusips.return_value = {CUSIP: "aapl.us"}
    service = InstitutionalService(repo)
    await service.refresh_manager(CIK, client)
    client.filing.assert_not_awaited()
    client.map_cusips.assert_awaited_once_with([], {CUSIP: "aapl.us"})
    assert (await repo.load(CIK))["filings"] == [existing]


async def test_sec_archive_pages_and_raw_cover_attachment_paths():
    meta = {
        "form": ["13F-HR"], "reportDate": ["2026-03-31"],
        "accessionNumber": ["0001193125-26-000001"], "filingDate": ["2026-05-15"],
        "acceptanceDateTime": ["2026-05-15T20:05:00Z"],
        "primaryDocument": ["xslForm13F_X02/primary_doc.xml"],
    }
    cover = (b'<edgarSubmission><reportCalendarOrQuarter>03-31-2026</reportCalendarOrQuarter>'
             b'<tableEntryTotal>1</tableEntryTotal></edgarSubmission>')
    seen = []

    class FixtureClient(Sec13FClient):
        async def request(self, url, **kwargs):
            seen.append(url)
            if url.endswith(f"CIK{CIK}.json"):
                return json.dumps({"name": "Berkshire", "filings": {"recent": {}, "files": [{
                    "name": f"CIK{CIK}-submissions-001.json", "filingTo": "2026-06-30",
                }]}}).encode()
            if "submissions-001" in url:
                return json.dumps(meta).encode()
            if url.endswith("/primary_doc.xml"):
                return cover
            if url.endswith("/index.json"):
                return b'{"directory":{"item":[{"name":"primary_doc.xml"},{"name":"info.xml"}]}}'
            if url.endswith("/info.xml"):
                return table(table_row())
            raise AssertionError(url)

    client = FixtureClient(None, "test")
    name, rows = await client.submissions(CIK, date(2026, 1, 1))
    assert name == "Berkshire" and len(rows) == 1
    result = await client.filing(CIK, rows[0])
    assert result["holdings"][CUSIP]["shares"] == 100
    assert not any("xslForm" in url for url in seen)
    assert result["acceptedAt"] == "2026-05-15T20:05:00+00:00"


async def test_openfigi_exact_matching_rejects_ambiguous_share_classes():
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        def result(symbol):
            return {"ticker": symbol, "marketSector": "Equity", "exchCode": "US"}
        return httpx.Response(200, json=[
            {"data": [result("AAPL")]}, {"data": [result("BRK/A"), result("BRK/B")]},
            {"data": [result("BRK/B")]},
        ])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = Sec13FClient(http, "StockSignal test")
        result = await client.map_cusips([CUSIP, "111111111", "222222222"], {})
    assert result == {CUSIP: "aapl.us", "222222222": "brk-b.us"}
    assert requests[0][0]["idType"] == "ID_CUSIP"


async def test_api_returns_cached_payload_while_one_background_refresh_runs(monkeypatch):
    monkeypatch.setattr(settings, "institutional_manager_ciks", CIK)
    monkeypatch.setattr(settings, "institutional_enabled", True)
    monkeypatch.setattr(settings, "markets", "all")
    service = InstitutionalService()
    monkeypatch.setattr(institutional, "service", service)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def slow_refresh():
        entered.set()
        await finish.wait()
        service._refresh_task = None

    monkeypatch.setattr(service, "_refresh", slow_refresh)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        first = await asyncio.wait_for(http.get("/api/stocks/aapl.us/institutional-holdings"), 2)
        await entered.wait()
        second = await http.get("/api/stocks/aapl.us/institutional-holdings")
        assert first.status_code == second.status_code == 200
        assert first.json()["refreshing"] is True
        assert len(first.json()["managers"]) == 1
        for ticker in ("kgh", "btc-usd.us"):
            unsupported = await http.get(f"/api/stocks/{ticker}/institutional-holdings")
            assert unsupported.json()["supported"] is False
        assert (await http.get("/api/stocks/unknown.us/institutional-holdings")).status_code == 404
    await service.stop()


async def test_disabled_service_does_not_start_downloads(monkeypatch):
    monkeypatch.setattr(settings, "institutional_enabled", False)
    service = InstitutionalService()
    result = await service.response("aapl.us")
    assert result.enabled is False and result.refreshing is False
    assert service._refresh_task is None


async def test_repository_returns_independent_json_snapshots():
    repo = InstitutionalRepository()
    original = state(filing())
    await repo.save(CIK, original)
    original["filings"].clear()
    restored = await repo.load(CIK)
    assert restored["filings"][0]["holdings"][CUSIP]["shares"] == 100
    restored["filings"].clear()
    assert len((await repo.load(CIK))["filings"]) == 1


async def test_repository_snapshot_survives_new_repository_instance():
    engine = create_engine("sqlite://")
    InstitutionalManagerRow.__table__.create(engine)

    class AsyncSessionAdapter:
        async def __aenter__(self):
            self.session = Session(engine)
            return self

        async def __aexit__(self, *args):
            self.session.close()

        @asynccontextmanager
        async def begin(self):
            with self.session.begin():
                yield

        async def merge(self, row):
            return self.session.merge(row)

        async def scalar(self, query):
            return self.session.scalar(query)

    repo = InstitutionalRepository(AsyncSessionAdapter)
    await repo.save(CIK, state(filing()))
    restored = await InstitutionalRepository(AsyncSessionAdapter).load(CIK)
    assert restored["filings"][0]["holdings"][CUSIP]["shares"] == 100
    await repo.save(CIK, state(filing(shares=200)))
    assert (await repo.load(CIK))["filings"][0]["holdings"][CUSIP]["shares"] == 200
    engine.dispose()
