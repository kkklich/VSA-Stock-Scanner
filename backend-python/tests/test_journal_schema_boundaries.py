"""Chart evidence validation at numeric, timezone and resource boundaries."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from app.models.journal import Candle, Snapshot, time_key


def candle(**overrides):
    return {
        "time": "2026-12-01", "open": 100, "high": 110,
        "low": 90, "close": 105, "volume": 1000, **overrides,
    }


def snapshot(**overrides):
    return {
        "name": "Test", "currency": "PLN", "market": "gpw", "interval": "1d",
        "referencePrice": 105, "history": [candle()], **overrides,
    }


@pytest.mark.parametrize("field", ["open", "high", "low", "close"])
@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan")])
def test_invalid_ohlc_values_are_rejected(field, value):
    with pytest.raises(ValidationError):
        Candle.model_validate(candle(**{field: value}))


@pytest.mark.parametrize("volume", [-1, float("inf"), float("nan")])
def test_invalid_volume_is_rejected(volume):
    with pytest.raises(ValidationError):
        Candle.model_validate(candle(volume=volume))


def test_flat_zero_volume_candle_is_valid():
    bar = Candle.model_validate(candle(open=100, high=100, low=100, close=100, volume=0))
    assert bar.close == 100
    assert bar.volume == 0


@pytest.mark.parametrize("field,value", [("low", 101), ("high", 104)])
def test_candle_range_must_contain_open_and_close(field, value):
    with pytest.raises(ValidationError, match="Invalid candle range"):
        Candle.model_validate(candle(**{field: value}))


@pytest.mark.parametrize("times", [
    ["2026-12-02", "2026-12-01"],
    ["2026-12-01T10:00:00Z", "2026-12-01T11:00:00+01:00"],
])
def test_snapshot_rejects_reversed_or_duplicate_instants(times):
    with pytest.raises(ValidationError, match="unique and chronological"):
        Snapshot.model_validate(snapshot(history=[candle(time=time) for time in times]))


def test_snapshot_accepts_mixed_offsets_in_chronological_order():
    saved = Snapshot.model_validate(snapshot(interval="1h", history=[
        candle(time="2026-12-01T10:00:00+01:00"),
        candle(time="2026-12-01T10:00:00Z"),
    ]))
    assert len(saved.history) == 2


@pytest.mark.parametrize("field", ["rating", "combinedScore"])
@pytest.mark.parametrize("value", [-0.01, 100.01, float("nan"), float("inf")])
def test_snapshot_scores_are_finite_percentages(field, value):
    with pytest.raises(ValidationError):
        Snapshot.model_validate(snapshot(**{field: value}))


def test_snapshot_rejects_marker_count_over_total_limit():
    marker = {"date": "2026-12-01", "label": "Test", "type": "Watch"}
    layer = {"methodId": "test", "color": "#abcdef", "signals": [marker] * 7000}
    with pytest.raises(ValidationError, match="Too many chart markers"):
        Snapshot.model_validate(snapshot(overlays=[layer, layer, layer]))


@pytest.mark.parametrize("value", [date(2026, 12, 1), datetime(2026, 12, 1)])
def test_date_only_and_naive_evidence_timestamps_mean_utc(value):
    expected = datetime(2026, 12, 1, tzinfo=UTC).timestamp()
    assert time_key(value) == expected
