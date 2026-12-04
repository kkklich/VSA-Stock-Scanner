"""Malformed and failed NBP responses must never manufacture exchange rates."""

from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.services import portfolio_fx
from app.services.cache import LockRegistry, TTLCache

DAY = date(2026, 12, 1)


@pytest.fixture
def provider(monkeypatch):
    client = httpx.AsyncClient
    monkeypatch.setattr(portfolio_fx, "_cache", TTLCache())
    monkeypatch.setattr(portfolio_fx, "_locks", LockRegistry())

    def install(handler):
        monkeypatch.setattr(
            portfolio_fx.httpx, "AsyncClient",
            lambda: client(transport=httpx.MockTransport(handler)),
        )

    return install


@pytest.mark.parametrize("response", [None, {}, {"rates": []}, "unavailable", 123])
async def test_non_table_json_is_unavailable(provider, response):
    provider(lambda _: httpx.Response(200, json=response))
    assert await portfolio_fx.get_portfolio_fx(DAY, DAY, {"USD"}) == {}


@pytest.mark.parametrize("failure", ["timeout", "network", "invalid_json", "http_error"])
async def test_provider_failures_are_bounded_and_do_not_escape_to_portfolio(provider, failure):
    calls = []

    def broken(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("test timeout", request=request)
        if failure == "network":
            raise httpx.ConnectError("test offline", request=request)
        if failure == "invalid_json":
            return httpx.Response(200, content=b"not json")
        return httpx.Response(500)

    provider(broken)
    assert await portfolio_fx.get_portfolio_fx(DAY, DAY, {"USD"}) == {}
    assert await portfolio_fx.get_portfolio_fx(DAY, DAY, {"EUR"}) == {}
    assert len(calls) == 1  # Empty results also get a short retry cache.


async def test_invalid_rows_do_not_discard_valid_fixings(provider):
    provider(lambda _: httpx.Response(200, json=[
        None, {}, {"effectiveDate": "invalid", "rates": []},
        {"effectiveDate": "2026-12-01", "rates": None},
        {"effectiveDate": "2026-12-02", "rates": [{"code": "USD", "mid": 99}]},
        {"effectiveDate": "2026-12-01", "rates": [
            None, {}, {"code": "USD", "mid": "NaN"},
            {"code": "USD", "mid": "Infinity"}, {"code": "USD", "mid": "-1"},
            {"code": "EUR", "mid": 0}, {"code": 123, "mid": 4},
            {"code": "USD", "mid": "3.612345"},
        ]},
    ]))
    assert await portfolio_fx.get_portfolio_fx(DAY, DAY, {"USD", "EUR"}) == {
        "USD": [(DAY, Decimal("3.612345"))],
    }


async def test_caller_cannot_mutate_fixings_cached_for_another_wallet(provider):
    calls = []

    def table(request):
        calls.append(request)
        return httpx.Response(200, json=[{
            "effectiveDate": "2026-12-01", "rates": [{"code": "USD", "mid": "3.61"}],
        }])

    provider(table)
    first = await portfolio_fx.get_portfolio_fx(DAY, DAY, {"USD"})
    first["USD"].clear()
    assert await portfolio_fx.get_portfolio_fx(DAY, DAY, {"USD"}) == {
        "USD": [(DAY, Decimal("3.61"))],
    }
    assert len(calls) == 1


async def test_dates_before_nbp_history_make_no_external_request(provider):
    def unexpected(_):
        pytest.fail("No NBP data exists before the first fixing")

    provider(unexpected)
    assert await portfolio_fx.get_portfolio_fx(date(2000, 1, 1), date(2000, 1, 2), {"USD"}) == {}
