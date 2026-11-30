"""Slow providers must never hold up stock pages or duplicate background work."""

import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest

from app.db.repository import QuoteRepository
from app.models.stocks import InsiderTransactionItem
from app.routers import stocks
from app.services.cache import TTLCache
from app.services.yahoo_finance_client import YahooFinanceClient


@pytest.fixture(autouse=True)
async def isolated_refreshes(monkeypatch):
    monkeypatch.setattr(stocks, "_insider_refresh_tasks", {})
    yield
    await stocks.stop_insider_refreshes()
    assert stocks._insider_refresh_tasks == {}


def trade(day=date(2026, 11, 20)):
    return InsiderTransactionItem(
        publication_date=day, transaction_type="buy", is_open_market=True,
        shares=100, price=10, currency="PLN", source="espi",
    )


async def load(cache, *, ticker="TEST", **kwargs):
    return await stocks._load_ticker_insider_transactions(
        ticker, company=None, market="gpw", currency="PLN", repo=None,
        stooq=None, cache=cache, **kwargs,
    )


async def finish(cache, ticker="TEST"):
    await stocks._insider_refresh_tasks[cache, ticker]
    await asyncio.sleep(0)  # Let the task's completion callback release its slot.


async def test_stored_rows_return_before_provider_finishes_and_requests_share_one_task(monkeypatch):
    cache = TTLCache()
    saved, fresh = trade(), trade(date(2026, 11, 24))
    repo = AsyncMock(spec=QuoteRepository)
    repo.get_insider_transactions.return_value = [saved]
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(**kwargs):
        started.set()
        await release.wait()
        repo.get_insider_transactions.return_value = [saved, fresh]
        stocks._espi_client.warnings = []
        return [fresh]

    fetch_mock = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(stocks._espi_client, "get_company_insider_transactions", fetch_mock)
    kwargs = dict(
        company=None, market="gpw", currency="PLN", repo=repo, stooq=None, cache=cache,
    )
    result = await asyncio.wait_for(stocks._load_ticker_insider_transactions("TEST", **kwargs), 1)
    assert result == [saved]
    await asyncio.wait_for(started.wait(), 1)
    # Repeated page loads, filter toggles and manual refreshes all reuse this job.
    for refresh in [False, True, False, True]:
        assert await stocks._load_ticker_insider_transactions(
            "TEST", refresh=refresh, **kwargs,
        ) == [saved]
    fetch_mock.assert_awaited_once()
    assert len(stocks._insider_refresh_tasks) == 1

    release.set()
    await finish(cache)
    assert await stocks._load_ticker_insider_transactions("TEST", **kwargs) == [saved, fresh]
    repo.upsert_insider_transactions.assert_awaited_once_with("TEST", [fresh])
    fetch_mock.assert_awaited_once()


async def test_cold_load_returns_immediately_and_keeps_unfiltered_cached_data(monkeypatch):
    cache = TTLCache()
    rows = [trade(date(2026, 11, 1)), trade()]
    monkeypatch.setattr(
        stocks._espi_client, "get_company_insider_transactions", AsyncMock(return_value=rows),
    )
    stocks._espi_client.warnings = []
    assert await load(cache, from_date=date(2026, 11, 10)) == []
    await finish(cache)
    assert await load(cache, from_date=date(2026, 11, 10)) == rows[1:]
    assert await load(cache) == rows


async def test_timeout_preserves_saved_rows_and_delays_automatic_retry(monkeypatch):
    cache = TTLCache()
    rows = [trade()]
    cache.set("insider-data:TEST", rows, 86400)
    cancelled = asyncio.Event()

    async def slow(**kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    fetch = AsyncMock(side_effect=slow)
    monkeypatch.setattr(stocks._espi_client, "get_company_insider_transactions", fetch)
    monkeypatch.setattr(stocks, "_INSIDER_REFRESH_TIMEOUT_SECONDS", 0.01)
    assert await load(cache) == rows
    await asyncio.wait_for(finish(cache), 1)
    assert cancelled.is_set()
    assert cache.get("insider-checked:TEST") is True
    assert any("Nie udało się odświeżyć" in w for w in cache.get("insider-warnings:TEST"))
    assert await load(cache) == rows
    fetch.assert_awaited_once()
    # An explicit retry is still possible during the automatic retry cooldown.
    await load(cache, refresh=True)
    await finish(cache)
    assert fetch.await_count == 2


async def test_background_queue_is_bounded_and_shutdown_cancels_pending_work(monkeypatch):
    cache = TTLCache()
    monkeypatch.setattr(stocks, "_INSIDER_MAX_PENDING_REFRESHES", 2)
    async def slow(**kwargs):
        await asyncio.Event().wait()

    fetch = AsyncMock(side_effect=slow)
    monkeypatch.setattr(stocks._espi_client, "get_company_insider_transactions", fetch)
    for ticker in ["AAA", "BBB", "CCC"]:
        assert await load(cache, ticker=ticker) == []
    assert len(stocks._insider_refresh_tasks) == 2
    assert (cache, "CCC") not in stocks._insider_refresh_tasks
    assert cache.get("insider-warnings:CCC")
    await asyncio.sleep(0)
    await stocks.stop_insider_refreshes()
    assert not stocks._insider_refresh_tasks
    assert cache.get("insider-checked:AAA") is None


async def test_yahoo_refresh_also_runs_in_background(monkeypatch):
    cache = TTLCache()
    client = YahooFinanceClient()
    rows = [trade()]
    fetch = AsyncMock(return_value=rows)
    monkeypatch.setattr(client, "get_insider_transactions", fetch)
    kwargs = dict(
        company=None, market="us", currency="USD", repo=None, stooq=client, cache=cache,
    )
    assert await stocks._load_ticker_insider_transactions("aapl.us", **kwargs) == []
    await finish(cache, "aapl.us")
    assert await stocks._load_ticker_insider_transactions("aapl.us", **kwargs) == rows
    fetch.assert_awaited_once_with("aapl.us")
