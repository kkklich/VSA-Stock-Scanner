"""Memoization must preserve valuations and immediately notice changed inputs."""

import asyncio
from copy import deepcopy
from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.services import portfolio_summary as summary
from app.services.portfolio import valuation
from app.services.portfolio_summary_cache import PortfolioSummaryCache


@pytest.fixture
def data(monkeypatch):
    rates = {"EUR": [(date(2026, 1, 5), Decimal("4.30"))]}

    async def fx(*_):
        return rates

    monkeypatch.setattr(summary, "get_portfolio_fx", fx)
    work = Mock(wraps=summary._value_history)
    monkeypatch.setattr(summary, "_value_history", work)
    wallets = [{
        "id": "wallet", "name": "Savings", "costMethod": "fifo", "ledger": [{
            "ticker": "abc.de", "date": "2026-01-02", "currency": "EUR", "side": "buy",
            "quantity": "2", "price": "10", "fees": "0",
        }],
    }]
    history = {"abc.de": [
        {"date": date(2026, 1, 2), "price": Decimal("11"), "currency": "EUR"},
        {"date": date(2026, 1, 5), "price": Decimal("12"), "currency": "EUR"},
    ]}
    cache = PortfolioSummaryCache()

    async def read(owner=1, start=date(2026, 1, 2), baselines=None, memo=cache):
        quoted = {ticker: {**quotes[-1], "source": "close"} for ticker, quotes in history.items()}
        valued = [{**wallet, **valuation(wallet["ledger"], quoted, wallet["costMethod"])}
                  for wallet in wallets]
        return await summary.portfolio_summary(
            wallets, valued, history, date(2026, 1, 6), start, baselines or {},
            cache=memo, owner=owner,
        )

    return read, work, wallets, history, rates


async def test_reuses_identical_inputs_and_coalesces_concurrent_reads(data):
    read, work, *_ = data
    first, second = await asyncio.gather(read(), read())
    assert first == second
    assert await read() == first
    assert work.call_count == 1
    assert await read(memo=None) == first
    assert work.call_count == 2


@pytest.mark.parametrize(
    "change", ["trade", "historical_quote", "latest_quote", "fx", "cost_method"],
)
async def test_changed_data_recomputes_without_waiting_for_expiry(data, change):
    read, work, wallets, history, rates = data
    await read()
    if change == "trade":
        wallets[0]["ledger"][0]["quantity"] = "3"
    elif change == "historical_quote":
        history["abc.de"][0]["price"] = Decimal("10.5")
    elif change == "latest_quote":
        history["abc.de"][-1]["price"] = Decimal("13")
    elif change == "fx":
        rates["EUR"][-1] = (date(2026, 1, 5), Decimal("4.50"))
    else:
        wallets[0]["costMethod"] = "moving_average"
    actual = deepcopy(await read())
    assert work.call_count == 2
    assert actual == await read(memo=None)


async def test_owner_range_and_wallet_comparison_are_separate(data):
    read, work, *_ = data
    await read()
    await read(owner=2)
    await read(start=date(2026, 1, 3))
    await read(baselines={"wallet": date(2026, 1, 4)})
    assert work.call_count == 4
    await read()
    assert work.call_count == 4


async def test_failed_calculation_is_retried():
    cache = PortfolioSummaryCache()
    calls = 0

    async def compute():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("unavailable")
        return {"total": Decimal("12")}

    with pytest.raises(ValueError):
        await cache.run(1, {}, compute)
    assert await cache.run(1, {}, compute) == {"total": Decimal("12")}
    assert calls == 2
