"""Share cold histories and keep the API responsive during stock calculations."""

import asyncio
from collections import OrderedDict
from datetime import date
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.db.repository import QuoteRepository
from app.models import StooqDailyQuote
from app.routers import stocks
from app.services.cache import TTLCache
from app.services.exceptions import StooqAccessError
from app.services.gpw_company_service import GpwCompanyService

DAY = date(2026, 11, 20)


def quotes(price=100):
    value = Decimal(price)
    return [StooqDailyQuote(date=DAY, open=value, high=value, low=value, close=value, volume=1000)]


@pytest.fixture(autouse=True)
async def isolate_history_work(monkeypatch):
    monkeypatch.setattr(stocks, "_quote_tasks", {})
    monkeypatch.setattr(stocks, "_backfill_attempted", OrderedDict())
    yield
    await stocks.stop_quote_loads()
    assert stocks._quote_tasks == {}


async def load(cache, client, repo=None, ticker="kgh"):
    return await stocks._get_quotes(ticker, DAY, None, cache, 60, repo, client)


async def test_sixteen_cold_card_requests_download_and_persist_history_once():
    rows = quotes()

    async def download(*args):
        await asyncio.sleep(0.01)
        return rows

    client = SimpleNamespace(get_daily_history=AsyncMock(side_effect=download))
    repo = AsyncMock(spec=QuoteRepository)
    repo.get_quotes.return_value = []
    cache = TTLCache()
    results = await asyncio.gather(*(load(cache, client, repo) for _ in range(16)))
    assert results == [rows] * 16
    client.get_daily_history.assert_awaited_once_with("kgh", DAY, None)
    repo.get_quotes.assert_awaited_once()
    repo.upsert_quotes.assert_awaited_once_with("kgh", rows)


async def test_history_work_is_isolated_by_cache_and_ticker():
    async def download(ticker, *args):
        await asyncio.sleep(0.01)
        return quotes(100 if ticker == "kgh" else 200)

    client = SimpleNamespace(get_daily_history=AsyncMock(side_effect=download))
    first, second = TTLCache(), TTLCache()
    result = await asyncio.gather(
        load(first, client), load(second, client),
        load(first, client, ticker="pko"), load(second, client, ticker="pko"),
    )
    assert [r[0].close for r in result] == [100, 100, 200, 200]
    assert client.get_daily_history.await_count == 4


async def test_refresh_does_not_join_or_recache_pre_refresh_history():
    started, release = asyncio.Event(), asyncio.Event()
    old, fresh = quotes(100), quotes(200)

    async def download(*args):
        if not started.is_set():
            started.set()
            await release.wait()
            return old
        return fresh

    client = SimpleNamespace(get_daily_history=AsyncMock(side_effect=download))
    cache = TTLCache()
    task = asyncio.create_task(load(cache, client))
    try:
        await asyncio.wait_for(started.wait(), 1)
        waiter = asyncio.create_task(load(cache, client))
        await asyncio.sleep(0)
        cache.clear()
        assert await asyncio.wait_for(load(cache, client), 1) == fresh
    finally:
        release.set()
        assert await task == old
    assert await waiter == old
    assert await load(cache, client) == fresh
    assert client.get_daily_history.await_count == 2


async def test_provider_failure_releases_the_key_for_a_successful_retry():
    client = SimpleNamespace(get_daily_history=AsyncMock(side_effect=[
        StooqAccessError("offline"), quotes(),
    ]))
    cache = TTLCache()
    with pytest.raises(HTTPException) as error:
        await load(cache, client)
    assert error.value.status_code == 502
    assert await load(cache, client) == quotes()
    assert client.get_daily_history.await_count == 2


async def test_simultaneous_provider_failures_are_shared_instead_of_retried_in_a_queue():
    async def offline(*args):
        await asyncio.sleep(0.01)
        raise StooqAccessError("offline")

    client = SimpleNamespace(get_daily_history=AsyncMock(side_effect=offline))
    cache = TTLCache()
    results = await asyncio.gather(
        *(load(cache, client) for _ in range(16)), return_exceptions=True,
    )
    assert all(isinstance(error, HTTPException) and error.status_code == 502 for error in results)
    client.get_daily_history.assert_awaited_once()
    client.get_daily_history.side_effect = None
    client.get_daily_history.return_value = quotes()
    assert await load(cache, client) == quotes()
    assert client.get_daily_history.await_count == 2


async def test_cancelling_one_card_does_not_cancel_another_cards_history():
    started, release = asyncio.Event(), asyncio.Event()

    async def download(*args):
        started.set()
        await release.wait()
        return quotes()

    client = SimpleNamespace(get_daily_history=AsyncMock(side_effect=download))
    cache = TTLCache()
    first = asyncio.create_task(load(cache, client))
    second = asyncio.create_task(load(cache, client))
    try:
        await asyncio.wait_for(started.wait(), 1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not second.done()
    finally:
        release.set()
    assert await second == quotes()
    client.get_daily_history.assert_awaited_once()


@pytest.mark.parametrize("endpoint", ["simulation", "opinion"])
async def test_stock_computation_allows_other_requests_to_progress(monkeypatch, endpoint):
    started, release = Event(), Event()
    sentinel = object()

    def heavy_calculation(*args, **kwargs):
        started.set()
        assert release.wait(2), "The event loop was blocked by the calculation"
        return sentinel

    monkeypatch.setattr(stocks, "_get_quotes", AsyncMock(return_value=quotes()))
    kwargs = dict(
        ticker="kgh", companies=GpwCompanyService(), stooq=None, cache=TTLCache(), repo=None,
    )
    if endpoint == "simulation":
        monkeypatch.setattr(stocks, "build_trade_simulation", heavy_calculation)
        operation = stocks.get_trade_simulation(
            **kwargs, sides="long", commission_bps=20, slippage_bps=5,
        )
    else:
        monkeypatch.setattr(stocks, "build_analytics_summary", heavy_calculation)
        operation = stocks.get_opinion_summary(**kwargs, vsa_settings=None)
    task = asyncio.create_task(operation)
    try:
        assert await asyncio.wait_for(asyncio.to_thread(started.wait, 1), 2)
        # A concurrent request can execute and the calculation is still running.
        assert not task.done()
        await asyncio.wait_for(asyncio.sleep(0), 0.1)
    finally:
        release.set()
    assert await task is sentinel
