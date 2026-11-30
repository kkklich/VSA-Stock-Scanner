"""Optimized history must agree with the shared accounting engine on every date."""

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.services import portfolio_summary as summary
from app.services.portfolio import XTB_RECONCILIATION, holdings


def trade(ticker, day, *, currency="PLN", side="buy", quantity="1", **kwargs):
    return {
        "ticker": ticker, "date": day, "currency": currency, "side": side,
        "quantity": quantity, "price": "12.345", "fees": "0.19", **kwargs,
    }


def reference_values(wallets, history, days):
    values = []
    for day in days:
        positions = {}
        for wallet in wallets:
            ledger = [t for t in wallet["ledger"] if t["date"] <= day.isoformat()]
            for position in holdings(ledger, wallet["costMethod"]):
                if not position["quantity"]:
                    continue
                quotes = [q for q in history.get(position["ticker"], []) if q["date"] <= day]
                quote = quotes[-1] if quotes else None
                value = None
                if (
                    quote and (day - quote["date"]).days <= summary.MAX_PRICE_AGE_DAYS
                    and quote["currency"] == position["currency"]
                ):
                    value = position["quantity"] * quote["price"]
                positions[wallet["id"], position["ticker"], position["currency"]] = value
        values.append((day, positions))
    return values


@pytest.mark.parametrize("cost_method", ["fifo", "moving_average"])
def test_grouped_history_preserves_checkpoints_currencies_dates_and_closed_positions(cost_method):
    ledger = [
        trade("abc", "2026-01-02", quantity="3.75"),
        trade("abc", "2026-01-02", currency="EUR", quantity="2"),
        trade("xyz", "2026-01-02", quantity="4"),
        trade("abc", "2026-01-03", side="sell", quantity="1.25"),
        {
            "kind": XTB_RECONCILIATION, "date": "2026-01-04", "positions": [
                {"ticker": "abc", "currency": "PLN", "quantity": "9", "cost": "90",
                 "lots": [{"quantity": "9", "cost": "90"}]},
                {"ticker": "xyz", "currency": "PLN", "quantity": "0", "cost": "0",
                 "lots": []},
                {"ticker": "snapshot-only", "currency": "EUR", "quantity": "2", "cost": "20",
                 "lots": [{"quantity": "2", "cost": "20"}]},
            ],
        },
        trade("abc", "2026-01-05", side="sell", quantity="9"),
        trade("abc", "2026-01-06", side="sell", quantity="2", currency="EUR",
              executedAt="2026-01-06T15:00:00+01:00"),
        trade("abc", "2026-01-06", quantity="1", currency="EUR",
              executedAt="2026-01-06T09:00:00Z"),
        trade("abc", "2026-01-07", quantity="0.0007"),
    ]
    wallets = [
        {"id": "first", "ledger": ledger, "costMethod": cost_method},
        {"id": "second", "ledger": [trade("abc", "2026-01-03")], "costMethod": cost_method},
        {"id": "empty", "ledger": [], "costMethod": cost_method},
    ]
    quotes = {
        "abc": [{"date": date(2026, 1, 2), "price": Decimal("13.2"), "currency": "PLN"}],
        "xyz": [{"date": date(2026, 1, 2), "price": Decimal("8.51"), "currency": "PLN"}],
    }
    original = deepcopy(wallets)
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(13)]
    # Also tolerate callers revisiting an earlier date after a later snapshot.
    days.extend([date(2026, 1, 3), date(2026, 1, 6)])
    assert list(summary._historical_values(wallets, quotes, days)) == reference_values(
        wallets, quotes, days,
    )
    assert wallets == original


def test_a_trade_replays_only_the_affected_position(monkeypatch):
    ledger = [trade(f"stock-{i}", "2026-01-01") for i in range(30)]
    ledger.extend(trade("stock-0", f"2026-01-{i:02}") for i in range(2, 22))
    wallets = [{"id": "wallet", "ledger": ledger, "costMethod": "fifo"}]
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(21)]
    work = []

    def counted(trades, method):
        work.append(len(trades))
        return holdings(trades, method)

    monkeypatch.setattr(summary, "holdings", counted)
    actual = list(summary._historical_values(wallets, {}, days))
    assert actual == reference_values(wallets, {}, days)
    # The former wallet-wide replay processed 30 + 31 + ... + 50 = 840 entries.
    assert sum(work) == 29 + sum(range(1, 22)) == 260
