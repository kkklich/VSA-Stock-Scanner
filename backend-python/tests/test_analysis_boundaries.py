"""Price-return and corporate-action boundaries that can change chart conclusions."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.analysis.corporate_actions import detect_adjustment
from app.analysis.returns import baseline_close, compute_price_returns, pct_change
from app.models import StooqDailyQuote


def quote(day, close):
    price = Decimal(str(close))
    return StooqDailyQuote(date=day, open=price, high=price, low=price, close=price, volume=100)


@pytest.mark.parametrize("days,field", [(365, "y1_pct"), (365 * 3, "y3_pct"), (365 * 5, "y5_pct")])
def test_horizon_accepts_oldest_allowed_baseline_but_rejects_one_day_older(days, field):
    end = date(2026, 12, 1)
    oldest = end - timedelta(days=days * 2)
    accepted = compute_price_returns([quote(oldest, 100), quote(end, 120)])
    rejected = compute_price_returns([quote(oldest - timedelta(days=1), 100), quote(end, 120)])
    assert getattr(accepted, field) == 20
    assert getattr(rejected, field) is None
    assert rejected.max_pct == 20  # MAX has no horizon freshness constraint.


def test_baseline_includes_cutoff_and_does_not_peek_at_a_later_bar():
    cutoff = date(2026, 11, 1)
    bars = [quote(cutoff - timedelta(days=1), 90), quote(cutoff, 100),
            quote(cutoff + timedelta(days=1), 500)]
    assert baseline_close(bars, cutoff, cutoff) == 100


@pytest.mark.parametrize("baseline", [0, -1, -100])
def test_nonpositive_baseline_never_produces_a_return(baseline):
    assert pct_change(100, baseline) is None


def test_split_detection_is_independent_of_provider_response_order():
    days = [date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)]
    stored = [quote(day, 100) for day in days]
    fetched = [quote(day, 25) for day in days]
    expected = detect_adjustment(stored, fetched)
    assert detect_adjustment(list(reversed(stored)), list(reversed(fetched))) == expected
    assert expected.ratio == 0.25
    assert (expected.first_date, expected.last_date) == (days[0], days[-1])


def test_price_rounding_at_tolerance_does_not_trigger_a_full_repair():
    day = date(2026, 12, 1)
    assert not detect_adjustment([quote(day, 100)], [quote(day, 100.5)]).adjusted
    assert detect_adjustment([quote(day, 100)], [quote(day, 100.51)]).adjusted
