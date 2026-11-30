"""Market-data endpoints backed by the DB (primary) and stooq.pl (fallback).

Routes under ``/api/stocks``:

    GET /api/stocks                    — tracked company list (per market)
    GET /api/stocks/markets            — the markets this deployment serves
    GET /api/stocks/ranking            — VSA-ranked stock feed
    GET /api/stocks/{ticker}/history   — raw EOD OHLCV
    GET /api/stocks/{ticker}/signals   — OHLCV + VSA overlay for charts

Data source priority per request:
    in-memory TTL cache  →  PostgreSQL (via QuoteRepository)  →  stooq.pl live

The stooq.pl fallback keeps the app functional when the DB is not configured
(STOCKPILOT_DATABASE_URL unset) and is also used on first run before bootstrap
ingest completes.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections import OrderedDict
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from threading import BoundedSemaphore
from typing import Annotated, TypeVar
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError

from app.analysis.ai_insight import analyze_stock
from app.analysis.analytics_summary import build_analytics_summary
from app.analysis.corporate_actions import detect_adjustment
from app.analysis.method_status import is_method_active
from app.analysis.methods import all_methods, get_method, method_ids
from app.analysis.returns import compute_price_returns
from app.analysis.runtime_vsa import detect_signals
from app.analysis.timeframe import (
    TimeframeSpec,
    bars_per_session,
    clamp_lookback_days,
    get_timeframe,
    group_intraday,
    timeframe_ids,
)
from app.analysis.trust_score import compute_trust_score
from app.analysis.vsa import VsaConfig, compute_rating, config_from_settings, verdict_from_signals
from app.analysis.vsa4.adapter import (
    DEFAULT_COMMISSION_BPS,
    DEFAULT_SLIPPAGE_BPS,
    Sides,
)
from app.analysis.weekly import compute_weekly_view, resample_weekly, weekly_agreement
from app.config import settings
from app.db.repository import InMemoryQuoteRepository, QuoteRepository
from app.dependencies import (
    get_gpw_company_service,
    get_history_cache,
    get_live_prices,
    get_quote_repository,
    get_ranking_cache,
    get_refresh_service,
    get_stooq_client,
)
from app.markets import (
    GPW_ID,
    INDEX_NAMES,
    PLN_PER_UNIT,
    Market,
    enabled_markets,
    listed_ticker,
    market_of,
    normalize_ticker,
    quote_currency,
    to_pln_or_none,
)
from app.models import (
    AiAnalysisResponse,
    AnalyticsSummaryResponse,
    CandleBar,
    CapexResponse,
    CapexSummary,
    CashflowPeriod,
    CompanyFundamentalsResponse,
    GpwCompany,
    HeatmapResponse,
    InsiderTransactionItem,
    InsiderTransactionsResponse,
    MarketIndexInfo,
    MarketInfo,
    MarketOverviewResponse,
    MethodBacktestResponse,
    MethodSignalGroup,
    MethodSignalItem,
    PriceReturns,
    RatingHistoryResponse,
    RefreshStatusResponse,
    SignalEffectiveness,
    StockHistoryResponse,
    StockRankingItem,
    StockSignalsResponse,
    StooqDailyQuote,
    TickerVolumeResponse,
    TradeSimulationResponse,
    TradingMethodInfo,
    TrustScoreResponse,
    VolumeSurgeResponse,
    VsaSettings,
    VsaSignalResponse,
)
from app.services.action_log import _client_ip
from app.services.auth import LoginThrottle
from app.services.cache import LockRegistry, TTLCache
from app.services.capex_service import build_capex_screen, sum_ttm, summarize_capex
from app.services.espi_client import EspiClient
from app.services.exceptions import NoIntradayDataError, StooqAccessError
from app.services.gpw_company_service import GpwCompanyService
from app.services.heatmap_service import compute_heatmap
from app.services.insider_screen_service import InsiderActivity, screen_insider_activity
from app.services.insider_service import build_insider_response
from app.services.live_prices import LivePriceService
from app.services.market_overview import DEFAULT_MOVERS, build_market_overview
from app.services.method_backtest_service import (
    DEFAULT_FORWARD_SESSIONS,
    compute_method_backtest,
)
from app.services.ranking_service import (
    CONTEXT_HISTORY_DAYS,
    compute_ranking,
    ranking_cache_key,
)
from app.services.refresh_service import (
    RATING_LOOKBACK_DAYS,
    RefreshService,
    build_rating_points,
)
from app.services.scan_work import ScanWorkBudget
from app.services.scanner_service import compute_scanner_stats
from app.services.stooq_client import StooqClient
from app.services.trade_simulation_service import build_trade_simulation
from app.services.volume_surge_service import (
    DEFAULT_BASELINE_DAYS,
    DEFAULT_BASELINE_WEEKS,
    DEFAULT_MIN_RATIO,
    DEFAULT_RECENT_DAYS,
    DEFAULT_RECENT_WEEKS,
    compute_surge_metrics,
    compute_volume_surge,
)
from app.services.yahoo_finance_client import YahooFinanceClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/stocks", tags=["stocks"])

# Shared across public ranking, overview, heatmap, volume and scanner requests.
# A third cold page can run alongside two others; excess new scans fail fast.
_scan_work = ScanWorkBudget()

_SIGNALS_DEFAULT_DAYS = 365

# The VSA method's chart overlay already ships as ``vsa_signals`` on the signals
# response, so it is skipped when building the other methods' ``method_signals``
# (re-sending it would duplicate the markers and bloat the payload).
_VSA_METHOD_ID = "vsa"

# Extra history fetched *before* the displayed range when evaluating method
# overlays. Trend-following methods need a long run-up (Minervini's 200-day
# moving average needs ~220 prior sessions), so without this their markers
# would only appear near the chart's right edge — or not at all on a short
# range. ~400 calendar days comfortably covers 220 trading sessions plus gaps.
_METHOD_LOOKBACK_DAYS = 400

# Bars of run-up fetched *before* an intraday chart's display window, so the
# VSA engine's rolling context (20-bar averages) is warm by the first bar the
# user actually sees, instead of the left edge being silently marker-free.
_INTRADAY_WARMUP_BARS = 30

# How long a fetched intraday series is reused. The shared history cache holds
# end-of-day bars for a day, which is right for data that changes once a day and
# badly wrong here: a 30-minute chart cached that long would show yesterday's
# session until tomorrow. Five minutes keeps the chart current through the
# trading day while a user flipping between bar sizes still gets cache hits.
_INTRADAY_CACHE_SECONDS = 5 * 60

# "Yahoo has no intraday history for this ticker" is cached too, for the same
# five minutes. Without it, every request for a company Yahoo cannot serve goes
# all the way upstream to be told "no" again — and since only successes were
# ever cached, a user leaving such a chart open re-asked on every poll. The
# answer is stable (a listing does not acquire intraday history mid-session),
# but the TTL is kept short anyway so a genuine upstream hiccup misread as
# "nothing here" corrects itself within minutes rather than hours.
_INTRADAY_MISS_SECONDS = 5 * 60


class _NoIntradayMarker:
    """Cached in place of a bar list to remember an empty answer.

    A plain empty list will not do: the cache reports a miss as ``None`` and an
    empty list is a legitimate value elsewhere, so caching ``[]`` would make the
    endpoint answer 200 with a blank chart instead of repeating the 404.
    """


_NO_INTRADAY = _NoIntradayMarker()

# The chart timeframe that is the app's own native one: everything else is
# derived from it (weekly) or fetched just for the chart (intraday).
_DAILY_TIMEFRAME_ID = "1d"


def _bar_day(item) -> date:
    """Calendar date of a bar or signal, whether it is dated or timestamped.

    Daily/weekly bars carry a ``date``; intraday ones carry a ``datetime``.
    Comparing the two directly raises, so window clipping goes through here.
    """
    value = item.date
    return value.date() if isinstance(value, datetime) else value


# ── Helpers ───────────────────────────────────────────────────────────────────

# Sortable ranking columns: camelCase key (as the frontend sends it) → the
# StockRankingItem attribute name. Anything outside this whitelist is rejected
# so a bad client can't probe arbitrary attributes.
_INSIDER_SORT_KEYS = {
    "insiderLatestTransaction": "latest_transaction_date",
    "insiderTotalValue": "total_value_pln",
    "insiderValueLast30Days": "value_last30_days_pln",
}
_INSIDER_SORT_ATTRS = {f"insider_activity.{attr}" for attr in _INSIDER_SORT_KEYS.values()}

_RANKING_SORT_KEYS: dict[str, str] = {
    **{key: f"insider_activity.{attr}" for key, attr in _INSIDER_SORT_KEYS.items()},
    "ticker": "ticker",
    "name": "name",
    "lastPrice": "last_price",
    "priceChangePct": "price_change_pct",
    "currentRating": "current_rating",
    "ratingChange": "rating_change",
    "lastSignal": "last_signal",
    "daysSinceSignal": "days_since_signal",
    "volume": "volume",
    "sector": "sector",
    "aiConfidence": "ai_confidence",
    "distFrom52wHighPct": "dist_from_52w_high_pct",
    "distFrom52wLowPct": "dist_from_52w_low_pct",
    # Weekly (multi-timeframe) VSA rating.
    "weeklyRating": "weekly_rating",
    # Combined cross-method score (mean of the selected methods' scores).
    "combinedScore": "combined_score",
}

# Verdict ordering so "Last Signal" sorts by conviction (Strong Buy → Strong
# Sell) rather than alphabetically.
_SIGNAL_RANK: dict[str, int] = {
    "Strong Buy": 5,
    "Buy": 4,
    "Hold": 3,
    "Sell": 2,
    "Strong Sell": 1,
}


# Columns whose values are amounts of money, in each row's OWN quote currency.
# One market is not always one currency — London quotes most lines in pence but
# Compass and IHG in dollars and Metlen in euros — and pooled markets bring
# five: 17,760 (pence, ~906 PLN) would outrank 6,242 (dollars, ~23,720 PLN)
# purely because a pound is a hundred pence. So they are compared in one
# currency (see ``_price_in`` and ``_money_sort_value``).
_MONEY_COLUMNS = frozenset({"last_price"})
# Columns counted in SHARES. A share is the same unit everywhere, so the raw
# number is comparable across markets — but a 15-pound London line and a 5-złoty
# GPW line trade wildly different share counts for the same money, so a pooled
# ordering by share count is economically meaningless. Sorted by the money that
# changed hands (shares × last close, in złoty) when markets are pooled.
_SHARE_COUNT_COLUMNS = frozenset(
    {"volume", "recent_avg_volume", "baseline_avg_volume"}
)


def _price_in(value: float, currency: str | None, unit: str) -> float | None:
    """``value`` quoted in ``currency``, restated in ``unit`` (``None``: no rate).

    Returned as it is when it already is in ``unit`` — every row of a
    single-currency market — so those keep their exact figures. Otherwise it is
    converted through the fixed złoty rates the quality floors use
    (``PLN_PER_UNIT``).
    """
    if currency == unit:
        return value
    pln = to_pln_or_none(value, currency)
    rate = PLN_PER_UNIT.get(unit)
    return None if pln is None or not rate else pln / rate


def _money_sort_value(
    item: object, attr: str, value: float | None, unit: str
) -> object:
    """A sort key for one money (or share-count) column, expressed in ``unit``.

    The DISPLAYED figure is untouched — this only decides the ordering, so that
    "most expensive first" means most expensive rather than "quoted in the
    smallest unit first". A row whose currency has no rate sorts as a missing
    value rather than failing the whole listing.
    """
    if value is None:
        return float("-inf")
    if attr in _SHARE_COUNT_COLUMNS:
        # Share count → the money it represents, so the column compares like
        # for like across markets.
        last_price = getattr(item, "last_price", None)
        if last_price is None:
            return float("-inf")
        value = value * float(last_price)
    converted = _price_in(float(value), getattr(item, "currency", None), unit)
    return float("-inf") if converted is None else converted


def _sort_value(
    item: object, attr: str, *, pooled: bool = False, price_unit: str | None = None
) -> object:
    """Return a type-consistent, comparable key for one column.

    Shared by the ranking and volume-surge feeds (both carry ``last_signal``,
    optional ``sector`` and otherwise numeric/string columns).

    ``pooled`` says the list mixes markets (``market=all``); it switches the
    money and share-count columns onto a common złoty scale. ``price_unit`` is
    the currency one market's money columns compare in (its own quote
    currency): a row quoted in another — a London line in dollars — is
    converted to it, and a row already in it keeps its exact figure. Without
    either, every key is exactly what it always was.
    """
    if attr in _INSIDER_SORT_ATTRS:
        summary = getattr(item, "insider_activity", None)
        value = getattr(summary, attr.split(".")[1], None)
        if isinstance(value, date):
            return value.toordinal()
        return float("-inf") if value is None else value
    value = getattr(item, attr)
    if attr == "last_signal":
        return _SIGNAL_RANK.get(value, 0)
    if pooled and (attr in _MONEY_COLUMNS or attr in _SHARE_COUNT_COLUMNS):
        return _money_sort_value(item, attr, value, "PLN")
    if price_unit is not None and attr in _MONEY_COLUMNS:
        return _money_sort_value(item, attr, value, price_unit)
    if value is None:
        # Missing sector sorts as an empty string; a missing value in an
        # optional NUMERIC column (the 52-week distances) must sort as a
        # number or Python would refuse to compare it with the real floats.
        return "" if attr == "sector" else float("-inf")
    if isinstance(value, str):
        return value.casefold()
    return value


_SortRow = TypeVar("_SortRow")

# How many columns one request may sort by. Two covers the common "group by
# sector, best rating first"; three leaves room for a tie-break inside that.
# Deeper than that nobody can read off a table, and each level costs one more
# pass over the rows.
MAX_SORT_LEVELS = 3


def _parse_sort_levels(
    sort_by: str,
    sort_dir: str,
    allowed: dict[str, str],
    *,
    default_dir: str = "desc",
) -> list[tuple[str, bool]]:
    """Parse ``sortBy``/``sortDir`` into ordered ``(attribute, reverse)`` levels.

    Both parameters are comma-separated lists, so "sector first, then rating"
    is ``sortBy=sector,currentRating&sortDir=asc,desc``. A single value in each
    is exactly what it always was, which is what every older client sends.

    A direction is optional per level and falls back to ``default_dir`` — the
    endpoint's own default — so ``sortBy=sector,currentRating`` alone is valid.
    A repeated column is kept once, at its first position (mentioning a column
    again could never change the order). Everything else is a 400 naming what
    was wrong: an unknown column, a direction that is not asc/desc, more
    directions than columns, or more than ``MAX_SORT_LEVELS`` columns.
    """
    keys = [k.strip() for k in sort_by.split(",") if k.strip()]
    for key in keys:
        if key not in allowed:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Invalid 'sortBy' value '{key}'. "
                    f"Allowed: {', '.join(allowed)}."
                ),
            )
    if not keys:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "'sortBy' must name at least one column. "
                f"Allowed: {', '.join(allowed)}."
            ),
        )

    dirs: list[str] = []
    for raw in sort_dir.split(","):
        value = raw.strip().casefold()
        if not value:
            continue
        if value not in ("asc", "desc"):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid 'sortDir' value '{value}'. Allowed: asc, desc.",
            )
        dirs.append(value)
    # Checked against the columns AS SENT, before duplicates are dropped below:
    # the two lists are positional, so the client's own pairing is what has to
    # line up.
    if len(dirs) > len(keys):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                f"'sortDir' has {len(dirs)} values but 'sortBy' names "
                f"{len(keys)} column(s)."
            ),
        )

    levels: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for i, key in enumerate(keys):
        if key in seen:
            continue
        seen.add(key)
        direction = dirs[i] if i < len(dirs) else default_dir
        levels.append((allowed[key], direction != "asc"))
    if len(levels) > MAX_SORT_LEVELS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                f"'sortBy' accepts at most {MAX_SORT_LEVELS} columns, "
                f"got {len(levels)}."
            ),
        )
    return levels


def _apply_sort(
    rows: Iterable[_SortRow],
    levels: list[tuple[str, bool]],
    key_fn: Callable[[_SortRow, str], object],
) -> list[_SortRow]:
    """Order ``rows`` by several columns at once (level 1 is the outer order).

    Python's sort is stable, so sorting by the LEAST significant level first and
    working backwards leaves each level breaking only the ties of the one before
    it. Doing it in passes is also what lets every level keep its own direction,
    which one tuple key under a single ``reverse`` flag cannot express.
    """
    ordered = list(rows)
    for attr, reverse in reversed(levels):
        ordered.sort(key=lambda row, a=attr: key_fn(row, a), reverse=reverse)
        if attr in _INSIDER_SORT_ATTRS:
            # Keep missing dates/amounts last in either direction, stably so
            # secondary sort levels continue to break ties.
            ordered.sort(key=lambda row, a=attr: key_fn(row, a) == float("-inf"))
    return ordered


def _with_combined_score(
    row: StockRankingItem, selected_methods: list[str] | None
) -> StockRankingItem:
    """Attach the combined cross-method score to a row (mean of method scores).

    Averages the ``score`` of the selected methods that are actually available
    on this row (unavailable methods — too little history — are skipped).
    ``None`` when no selected method can be evaluated, so such a row sorts to
    the bottom of a combined-score sort. Default (``selected_methods`` is
    ``None``) uses every method present on the row.
    """
    results = row.method_results
    ids = selected_methods if selected_methods is not None else list(results.keys())
    scores = [results[m].score for m in ids
              if is_method_active(m) and m in results and results[m].available]
    combined = round(sum(scores) / len(scores)) if scores else None
    return row.model_copy(update={"combined_score": combined})


def _query_ranking(
    items: list[StockRankingItem],
    *,
    q: str | None,
    min_rating: int,
    max_rating: int = 100,
    signal: str | None,
    sector: str | None = None,
    max_days_since_signal: int | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    min_volume: int | None = None,
    max_volume: int | None = None,
    min_price_change_pct: float | None = None,
    max_price_change_pct: float | None = None,
    min_combined_score: int | None = None,
    max_combined_score: int | None = None,
    max_dist_from_52w_high_pct: float | None = None,
    max_dist_from_52w_low_pct: float | None = None,
    new_52w_high: bool = False,
    new_52w_low: bool = False,
    weekly_confirms: bool = False,
    tickers: set[str] | None,
    selected_methods: list[str] | None = None,
    sort: list[tuple[str, bool]],
    pooled: bool = False,
    price_unit: str | None = None,
) -> list[StockRankingItem]:
    """Filter → search → sort the full ranking (pagination is applied later).

    Kept pure and separate from the endpoint so it is trivially unit-testable
    and so the expensive ranking computation stays fully cached: only this cheap
    in-memory pass runs per request. ``selected_methods`` chooses which
    per-method scores fold into each row's combined score (default: all methods
    present on the row). ``sort`` is the ordered list of ``(attribute,
    reverse)`` levels from ``_parse_sort_levels``: the first one is the visible
    order and the rest only break its ties.

    ``pooled`` says the rows come from more than one market (``market=all``),
    so money is denominated in several currencies: the price bounds are then
    read as złoty and the money columns sort on a złoty scale. ``price_unit``
    is the currency a single market's price bounds and price sort are stated
    in — its own quote currency; the odd row quoted in another (a London line
    in dollars) is converted to it, every other row keeps its exact figure.
    """
    # Older saved filters must not make the active-method ranking disappear
    # merely because Classic VSA no longer publishes a rating or verdict.
    if not is_method_active("vsa"):
        min_rating, max_rating = 0, 100
        signal, max_days_since_signal, weekly_confirms = None, None, False
        sort = [(key, desc) for key, desc in sort if key not in {
            "current_rating", "rating_change", "last_signal", "days_since_signal", "ai_confidence"
        }] or [("combined_score", True)]
    rows = items
    if tickers is not None:
        rows = [r for r in rows if r.ticker.casefold() in tickers]
    if q:
        needle = q.strip().casefold()
        if needle:
            listing = listed_ticker(needle)
            rows = [
                r
                for r in rows
                if r.ticker.casefold() == listing
                or needle in r.ticker.casefold()
                or needle in r.name.casefold()
            ]
    if min_rating > 0:
        rows = [r for r in rows if r.current_rating >= min_rating]
    if max_rating < 100:
        rows = [r for r in rows if r.current_rating <= max_rating]
    if signal and signal.casefold() != "all":
        rows = [r for r in rows if r.last_signal == signal]
    if sector and sector.casefold() != "all":
        wanted = sector.strip().casefold()
        rows = [r for r in rows if (r.sector or "").casefold() == wanted]
    if max_days_since_signal is not None:
        # days_since_signal is 999 when no signal ever fired, so a recency
        # filter naturally drops signal-less stocks too.
        rows = [r for r in rows if r.days_since_signal <= max_days_since_signal]
    if min_price is not None or max_price is not None:
        # A bound is one amount in one currency. "At least 100" would otherwise
        # mean 100 złoty, 100 dollars or 100 *pence* depending on the row —
        # across pooled markets, and even within London — so each row is
        # converted to the bound's currency: złoty when markets are pooled, the
        # market's own quote currency otherwise.
        bound_unit = "PLN" if pooled else price_unit

        def price_key(row: StockRankingItem) -> float | None:
            if bound_unit is None:
                return row.last_price
            return _price_in(row.last_price, row.currency, bound_unit)

        if min_price is not None:
            rows = [
                r for r in rows
                if (v := price_key(r)) is not None and v >= min_price
            ]
        if max_price is not None:
            rows = [
                r for r in rows
                if (v := price_key(r)) is not None and v <= max_price
            ]
    if min_volume is not None:
        rows = [r for r in rows if r.volume >= min_volume]
    if max_volume is not None:
        rows = [r for r in rows if r.volume <= max_volume]
    if min_price_change_pct is not None:
        rows = [r for r in rows if r.price_change_pct >= min_price_change_pct]
    if max_price_change_pct is not None:
        rows = [r for r in rows if r.price_change_pct <= max_price_change_pct]
    if max_dist_from_52w_high_pct is not None:
        # "Within N% of the 52-week high": the stored distance is ≤ 0
        # (percent below the high), so within-N means distance ≥ −N.
        rows = [
            r
            for r in rows
            if r.dist_from_52w_high_pct is not None
            and r.dist_from_52w_high_pct >= -max_dist_from_52w_high_pct
        ]
    if max_dist_from_52w_low_pct is not None:
        # "Within N% of the 52-week low": the stored distance is ≥ 0
        # (percent above the low).
        rows = [
            r
            for r in rows
            if r.dist_from_52w_low_pct is not None
            and r.dist_from_52w_low_pct <= max_dist_from_52w_low_pct
        ]
    if new_52w_high:
        rows = [r for r in rows if r.is_new_52w_high]
    if new_52w_low:
        rows = [r for r in rows if r.is_new_52w_low]
    if weekly_confirms:
        # Only stocks whose weekly VSA verdict agrees with their daily one —
        # the higher-timeframe confirmation a VSA trader looks for.
        rows = [r for r in rows if r.weekly_agreement == "confirms"]

    # Attach the combined cross-method score only to the rows that survived the
    # filters above (no filter reads it; the sort below does). Doing it here
    # instead of up-front avoids copying rows that were just filtered out.
    rows = [_with_combined_score(r, selected_methods) for r in rows]
    if min_combined_score is not None:
        rows = [r for r in rows if r.combined_score is not None
                and r.combined_score >= min_combined_score]
    if max_combined_score is not None:
        rows = [r for r in rows if r.combined_score is not None
                and r.combined_score <= max_combined_score]

    return _apply_sort(
        rows,
        sort,
        lambda r, attr: _sort_value(r, attr, pooled=pooled, price_unit=price_unit),
    )


def _require_classic_vsa() -> None:
    # Archived endpoints stay in source, but cannot trigger expensive legacy
    # calculations or publish old cached ratings while the method is inactive.
    if not is_method_active("vsa"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Classic VSA is inactive.")


def _parse_vsa_settings(raw: str | None) -> VsaConfig:
    """Parse the optional ``settings`` query parameter (URL-encoded JSON).

    The Scanner page sends its saved VSA engine configuration here so the
    detection thresholds and signal toggles actually drive the calculation.
    Returns the default config when the parameter is absent; raises 400 on
    malformed input so a broken client can't poison the cache.
    """
    if not raw or not raw.strip():
        return VsaConfig.default()
    try:
        payload = VsaSettings.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid 'settings' parameter: {exc.error_count()} validation error(s).",
        ) from exc
    return config_from_settings(payload)


def _scan_vsa_config(config: VsaConfig) -> VsaConfig:
    """Inactive Classic VSA thresholds cannot change a full-market scan."""
    return config if is_method_active("vsa") else VsaConfig.default()


def _scan_client(request: Request | None) -> str | None:
    # Direct/internal calls retain the global work ceiling without impersonating
    # an HTTP client. FastAPI supplies Request on every public endpoint call.
    return (_client_ip(request) or "unknown") if request is not None else None


# ``market=all`` on the screens that can combine markets.
_ALL_MARKETS = "all"

# The query parameter every market-aware list endpoint takes. Absent means the
# GPW — what every screen showed before other markets existed — so an older
# client keeps getting exactly the answer it always got.
MarketParam = Annotated[
    str | None,
    Query(
        max_length=16,
        description=(
            "Market id (gpw, us, de, fr, nl, uk — only those this deployment "
            "serves), or 'all' where the screen can combine them. Default: gpw."
        ),
    ),
]


def _resolve_markets(market: str | None, *, allow_all: bool) -> list[Market]:
    """The enabled markets a request asked for, or a 400 naming the valid ones.

    ``all`` means every enabled market, and only where the screen can combine
    them — a heatmap sized by market cap, or a capex list sorted by amounts,
    cannot mix currencies, so those take exactly one market.
    """
    served = enabled_markets()
    wanted = (market or GPW_ID).strip().casefold()
    if wanted == _ALL_MARKETS and allow_all:
        return list(served)
    for candidate in served:
        if candidate.id == wanted:
            return [candidate]
    choices = [m.id for m in served] + ([_ALL_MARKETS] if allow_all else [])
    raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown market '{market}'. Choose one of: {', '.join(choices)}.",
    )


def _scope_id(markets: list[Market]) -> str:
    """Cache-key fragment for a set of markets: one id, or ``all``."""
    return markets[0].id if len(markets) == 1 else _ALL_MARKETS


def _market_companies(
    companies: GpwCompanyService, markets: list[Market]
) -> list[GpwCompany]:
    """Every tracked company on the given markets, in market order."""
    return [c for m in markets for c in companies.get_companies(m.id)]


def _resolve_ticker(ticker: str, companies: GpwCompanyService) -> str:
    """The canonical ticker for a path parameter, or the right HTTP error.

    400 when the value is not a ticker at all. A GPW code is served exactly as
    before — including one missing from the seed list, which the app has
    always fetched on demand. A ticker from any other market (``aapl.us``) must
    be a tracked company on a market this deployment has switched on, or the
    answer is 404: the app must not become a way to make the server download,
    and store, whatever symbol a visitor types.
    """
    normalized = normalize_ticker(ticker)
    if normalized is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid ticker format.")
    if market_of(normalized).id != GPW_ID and companies.find(normalized) is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"'{ticker.strip().upper()}' is not a tracked company.",
        )
    return listed_ticker(normalized)


def _stock_identity(
    normalized: str, company: GpwCompany | None
) -> dict[str, str | None]:
    """Market, quote currency and venue for a stock-page payload."""
    market = market_of(normalized)
    return {
        "market": market.id,
        "currency": quote_currency(company) if company else market.currency,
        "exchange": (company.exchange if company else None) or market.exchange,
    }


# Stored history counts as covering a request when its first bar is at most
# this many days after the requested from_date (weekends / market holidays).
_BACKFILL_TOLERANCE_DAYS = 14
# (ticker, from_date) pairs already backfilled from stooq in this process, so
# stocks whose full history simply starts later (listed after from_date) are
# not re-fetched on every request.
#
# Bounded, and an OrderedDict rather than a set, because ``from_date`` comes
# from the caller's own ``fromDate``/``from`` query parameter: every distinct
# date a visitor (or a crawler) asks for adds an entry that nothing ever
# removes. 4096 is far more than a real session produces — ~290 companies × a
# handful of chart ranges each — and the oldest entry is the right one to
# forget: the cost of forgetting is one extra backfill attempt, nothing worse.
_BACKFILL_MEMO_MAX = 4096
_backfill_attempted: OrderedDict[tuple[str, date], None] = OrderedDict()
_quote_tasks: dict[tuple[TTLCache, str, int, asyncio.AbstractEventLoop], asyncio.Task] = {}


def _quote_finished(key: tuple, task: asyncio.Task) -> None:
    if _quote_tasks.get(key) is task:
        del _quote_tasks[key]
    if not task.cancelled():
        # A caller may disconnect while other cards still need this load.
        task.exception()


async def stop_quote_loads() -> None:
    """Cancel shared history reads before the app closes its HTTP/DB clients."""
    loop = asyncio.get_running_loop()
    tasks = [task for key, task in list(_quote_tasks.items()) if key[3] is loop]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _note_backfill_attempt(key: tuple[str, date]) -> None:
    """Remember that ``(ticker, from_date)`` has been backfilled once already."""
    _backfill_attempted[key] = None
    _backfill_attempted.move_to_end(key)
    while len(_backfill_attempted) > _BACKFILL_MEMO_MAX:
        _backfill_attempted.popitem(last=False)  # oldest first


async def _get_quotes(
    ticker: str,
    from_date: date,
    to_date: date | None,
    cache: TTLCache,
    cache_ttl: int,
    repo: QuoteRepository | None,
    stooq: StooqClient,
) -> list[StooqDailyQuote]:
    """Fetch OHLCV for a single ticker using the cache → repo → stooq priority.

    When the stored history starts later than ``from_date`` (the ingest only
    bootstraps ~400 days), the missing older bars are fetched from stooq once
    and persisted, permanently backfilling the DB for that ticker.
    """
    cache_key = f"history:{ticker}:{from_date}:{to_date}"
    cached: list[StooqDailyQuote] | None = cache.get(cache_key)
    if cached is not None:
        return cached

    # Cards on the same stock page share their cold history/backfill request.
    # A refresh starts a new generation, which must not join older work.
    generation = cache.generation
    task_key = (cache, cache_key, generation, asyncio.get_running_loop())
    task = _quote_tasks.get(task_key)
    if task is None:
        task = asyncio.create_task(
            _load_quotes_uncached(
                ticker, from_date, to_date, cache, cache_ttl, repo, stooq,
                cache_key=cache_key, generation=generation,
            ),
            name=f"history:{ticker}",
        )
        _quote_tasks[task_key] = task
        task.add_done_callback(lambda done: _quote_finished(task_key, done))
    # All callers receive the same result or provider error. Cancelling one
    # chart request must not cancel work still needed by the other cards.
    return await asyncio.shield(task)


async def _load_quotes_uncached(
    ticker: str, from_date: date, to_date: date | None, cache: TTLCache,
    cache_ttl: int, repo: QuoteRepository | None, stooq: StooqClient,
    *, cache_key: str, generation: int,
) -> list[StooqDailyQuote]:
    stored: list[StooqDailyQuote] = []
    if repo is not None:
        stored = await repo.get_quotes(ticker, from_date, to_date)
    covers_range = (
        bool(stored) and (stored[0].date - from_date).days <= _BACKFILL_TOLERANCE_DAYS
    )
    if stored and (covers_range or (ticker, from_date) in _backfill_attempted):
        cache.set_if_generation(cache_key, stored, cache_ttl, generation)
        return stored

    try:
        fetched = await stooq.get_daily_history(ticker, from_date, to_date)
    except StooqAccessError as exc:
        if stored:
            logger.warning(
                "stooq.pl backfill for %s failed (%s); serving stored history.",
                ticker,
                exc,
            )
            cache.set_if_generation(cache_key, stored, cache_ttl, generation)
            return stored
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail=f"Upstream data provider (stooq.pl) unavailable: {exc}",
        ) from exc

    if repo is not None:
        _note_backfill_attempt((ticker, from_date))

    # Keep the ingested (Yahoo) bars where the ranges overlap; stooq only
    # supplies the older prefix the DB does not have yet.
    #
    # Splicing the two halves is only sound while they are on the same price
    # scale. A split or a dividend restates everything the provider serves, so
    # after one the fresh prefix and the stored suffix measure the stock in
    # different units, and joining them draws a crash that never happened. When
    # the overlap says that has happened, serve the fetched series alone — it is
    # internally consistent by construction — and write nothing: the stored bars
    # are left exactly as they are so tonight's ingest still sees the mismatch
    # and rebuilds the whole history properly (app/analysis/corporate_actions.py).
    if stored and detect_adjustment(stored, fetched).adjusted:
        logger.warning(
            "%s: stored bars disagree with the data provider (a split or "
            "dividend adjustment). Serving freshly fetched prices; the nightly "
            "ingest will rebuild the stored history.",
            ticker.upper(),
        )
        cache.set_if_generation(cache_key, fetched, cache_ttl, generation)
        return fetched

    if stored:
        new_bars = [q for q in fetched if q.date < stored[0].date]
        quotes = new_bars + stored
    else:
        new_bars = fetched
        quotes = fetched

    if repo is not None and new_bars:
        try:
            await repo.upsert_quotes(ticker, new_bars)
        except Exception:
            logger.exception(
                "Failed to persist %s quotes to DB; serving live data.", ticker
            )

    cache.set_if_generation(cache_key, quotes or [], cache_ttl, generation)
    return quotes or []


# ── Endpoint 1: company list ──────────────────────────────────────────────────


@router.get(
    "",
    response_model=list[GpwCompany],
    # The long company descriptions are the bulk of this payload and nothing
    # that lists companies shows them (the stock page reads its own through
    # /{ticker}/fundamentals), so a list of a thousand stays small.
    response_model_exclude={"__all__": {"description"}},
    summary="Tracked companies (one market, or all served markets)",
)
async def get_companies(
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    market: MarketParam = None,
) -> list[GpwCompany]:
    return _market_companies(companies, _resolve_markets(market, allow_all=True))


@router.get(
    "/markets",
    response_model=list[MarketInfo],
    response_model_by_alias=True,
    summary="The stock markets this deployment serves",
)
async def get_markets(
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
) -> list[MarketInfo]:
    """Every market switched on (``STOCKPILOT_MARKETS``), GPW first.

    The frontend's market switcher reads this; it shows itself only when more
    than one market is served.
    """
    return [
        MarketInfo(
            id=m.id,
            name=m.name,
            short_name=m.short_name,
            country=m.country,
            region=m.region,
            exchange=m.exchange,
            currency=m.currency,
            major_currency=m.major_currency,
            timezone=m.timezone,
            ticker_suffix=m.ticker_suffix,
            refresh_run=m.refresh_run,
            company_count=len(companies.get_companies(m.id)),
            indices=[MarketIndexInfo(id=i, name=INDEX_NAMES[i]) for i in m.indices],
        )
        for m in enabled_markets()
    ]


# ── Endpoint: trading-method catalogue ────────────────────────────────────────


@router.get(
    "/methods",
    response_model=list[TradingMethodInfo],
    response_model_by_alias=True,
    summary="Available trading methods (for the dashboard method selector)",
)
async def get_methods() -> list[TradingMethodInfo]:
    """Every registered trading method (VSA plus the pluggable ones).

    The dashboard's method selector reads this to know which columns it can
    show; each entry carries the method's plain-language description and its
    evidence source. In display order (VSA first).
    """
    return [
        TradingMethodInfo(
            id=m.id,
            name=m.name,
            description=m.description,
            source=m.source,
            source_url=m.source_url,
            direction=m.direction,
        )
        for m in all_methods()
    ]


# ── Endpoint: trading-method GPW back-test (the "gate") ───────────────────────

# One computation per (method, horizon, settings) at a time, with the same
# generation guard the heatmap/volume-surge use so a scan racing the nightly
# refresh is served but not cached stale.
_method_backtest_locks = LockRegistry()
_method_backtest_gate = BoundedSemaphore(1)
_method_backtest_budget = LoginThrottle(max_failures=2, window_seconds=60)


def _backtest_finished(task: asyncio.Task) -> None:
    # A disconnected caller cannot release admission while its worker still runs.
    _method_backtest_gate.release()
    if not task.cancelled():
        task.exception()  # Observe errors even if every caller disconnected.


@router.get(
    "/methods/{method_id}/backtest",
    response_model=MethodBacktestResponse,
    response_model_by_alias=True,
    summary="Back-test one trading method on stored GPW history (the gate)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Unknown method id"}},
)
async def get_method_backtest(
    method_id: str,
    request: Request = None,
    forward_sessions: Annotated[
        int, Query(alias="forwardSessions", ge=3, le=30)
    ] = DEFAULT_FORWARD_SESSIONS,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    stooq: Annotated[StooqClient, Depends(get_stooq_client)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    history_cache: Annotated[TTLCache, Depends(get_history_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
) -> MethodBacktestResponse:
    """Prove one method on GPW history before its score is trusted with money.

    Every long firing of the method across the tracked universe is judged: its
    return over the next ``forwardSessions`` sessions versus the stock's own
    median forward move (baseline). The gate **passes** when the setup beats that
    baseline more than half the time with a positive average edge, **fails** when
    it does not, and is **insufficient** when too few firings are old enough to
    judge. A full scan is heavy (it fetches multi-year history), so the first
    call is slow and later calls are instant until the next data refresh.
    """
    method = get_method(method_id)
    if method is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"Unknown method id '{method_id}'."
        )

    # One market per back-test: the gate asks whether a method worked on that
    # market's own history, and a multi-year scan of every market at once
    # would not fit in memory.
    [scope] = _resolve_markets(market, allow_all=False)
    config = _parse_vsa_settings(vsa_settings)
    if not method.uses_vsa_settings:
        config = VsaConfig()
    cache_key = (
        f"method-backtest:{scope.id}:{method_id}:{forward_sessions}"
        f"{config.cache_suffix()}"
    )
    result: MethodBacktestResponse | None = cache.get(cache_key)

    if result is None:
        lock = _method_backtest_locks.get(cache_key)
        async with lock:
            result = cache.get(cache_key)
            if result is None:
                if not _method_backtest_gate.acquire(blocking=False):
                    raise HTTPException(
                        status.HTTP_429_TOO_MANY_REQUESTS,
                        "A back-test is already running. Please try again shortly.",
                        headers={"Retry-After": "5"},
                    )
                if request is not None:
                    client_key = _client_ip(request) or "unknown"
                    if not _method_backtest_budget.admit(client_key):
                        _method_backtest_gate.release()
                        raise HTTPException(
                            status.HTTP_429_TOO_MANY_REQUESTS,
                            "Too many uncached back-tests. Please try again shortly.",
                            headers={"Retry-After": str(
                                _method_backtest_budget.retry_after_seconds(client_key)
                            )},
                        )

                async def compute_and_cache() -> MethodBacktestResponse:
                    generation = cache.generation
                    logger.info("Method back-test cold — computing for %s.", method_id)
                    stats = await compute_method_backtest(
                        method=method,
                        companies=companies.get_companies(scope.id),
                        stooq=stooq,
                        history_cache=history_cache,
                        history_cache_ttl=settings.history_cache_seconds,
                        repo=repo,
                        config=config,
                        forward_sessions=forward_sessions,
                    )
                    result = MethodBacktestResponse(
                        method_id=stats.method_id,
                        name=stats.name,
                        market=scope.id,
                        as_of=stats.as_of,
                        forward_sessions=stats.forward_sessions,
                        scanned_count=stats.scanned_count,
                        signal_count=stats.signal_count,
                        evaluated_count=stats.evaluated_count,
                        win_count=stats.win_count,
                        win_rate_pct=stats.win_rate_pct,
                        avg_forward_return_pct=stats.avg_forward_return_pct,
                        baseline_return_pct=stats.baseline_return_pct,
                        avg_excess_return_pct=stats.avg_excess_return_pct,
                        reward_risk=stats.reward_risk,
                        passes=stats.passes,
                        grade=stats.grade,
                        summary=stats.summary,
                        engine=stats.engine,
                    )
                    if not cache.set_if_generation(
                        cache_key, result, settings.history_cache_seconds, generation
                    ):
                        logger.info(
                            "Method back-test cache invalidated mid-compute — not cached."
                        )
                    return result

                task = asyncio.create_task(compute_and_cache())
                task.add_done_callback(_backtest_finished)
                result = await asyncio.shield(task)
    return result


# ── Endpoint 2: VSA ranking ───────────────────────────────────────────────────

# Shared admission deduplicates a cache key and bounds different keys together.
# The generation guard below also prevents stale write-back after a refresh.


@router.get(
    "/ranking",
    response_model=list[StockRankingItem],
    response_model_by_alias=True,
    summary="VSA-ranked stock feed",
    responses={status.HTTP_502_BAD_GATEWAY: {"description": "stooq.pl unavailable"}},
)
async def get_ranking(
    response: Response,
    request: Request = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500, alias="pageSize")] = 25,
    sort_by: Annotated[str, Query(alias="sortBy", max_length=128)] = "currentRating",
    sort_dir: Annotated[str, Query(alias="sortDir", max_length=32)] = "desc",
    q: Annotated[str | None, Query(max_length=64)] = None,
    min_rating: Annotated[int, Query(alias="minRating", ge=0, le=100)] = 0,
    max_rating: Annotated[int, Query(alias="maxRating", ge=0, le=100)] = 100,
    signal: Annotated[str | None, Query(max_length=32)] = None,
    sector: Annotated[str | None, Query(max_length=64)] = None,
    max_days_since_signal: Annotated[
        int | None, Query(alias="maxDaysSinceSignal", ge=0, le=999)
    ] = None,
    min_price: Annotated[float | None, Query(alias="minPrice", ge=0)] = None,
    max_price: Annotated[float | None, Query(alias="maxPrice", ge=0)] = None,
    min_volume: Annotated[int | None, Query(alias="minVolume", ge=0)] = None,
    max_volume: Annotated[int | None, Query(alias="maxVolume", ge=0)] = None,
    min_price_change_pct: Annotated[
        float | None, Query(alias="minPriceChangePct", ge=-100, allow_inf_nan=False)
    ] = None,
    max_price_change_pct: Annotated[
        float | None, Query(alias="maxPriceChangePct", ge=-100, allow_inf_nan=False)
    ] = None,
    min_combined_score: Annotated[int | None, Query(alias="minCombinedScore", ge=0, le=100)] = None,
    max_combined_score: Annotated[int | None, Query(alias="maxCombinedScore", ge=0, le=100)] = None,
    max_dist_from_52w_high_pct: Annotated[
        float | None, Query(alias="maxDistFrom52wHighPct", ge=0, le=100)
    ] = None,
    max_dist_from_52w_low_pct: Annotated[
        float | None, Query(alias="maxDistFrom52wLowPct", ge=0)
    ] = None,
    new_52w_high: Annotated[bool, Query(alias="new52wHigh")] = False,
    new_52w_low: Annotated[bool, Query(alias="new52wLow")] = False,
    weekly_confirms: Annotated[bool, Query(alias="weeklyConfirms")] = False,
    insider_activity: Annotated[InsiderActivity, Query(alias="insiderActivity")] = "all",
    insider_days: Annotated[int, Query(alias="insiderDays", ge=1, le=365)] = 100,
    insider_end: Annotated[date | None, Query(alias="insiderEnd")] = None,
    min_insider_value: Annotated[
        float | None, Query(alias="minInsiderValue", ge=0, allow_inf_nan=False)
    ] = None,
    min_insider_trades: Annotated[int | None, Query(alias="minInsiderTrades", ge=1)] = None,
    max_insider_trade_age: Annotated[
        int | None, Query(alias="maxInsiderTradeAge", ge=0, le=365)
    ] = None,
    min_insider_value_last30_days: Annotated[
        float | None, Query(alias="minInsiderValueLast30Days", ge=0, allow_inf_nan=False)
    ] = None,
    tickers: Annotated[str | None, Query(max_length=4000)] = None,
    methods: Annotated[str | None, Query(max_length=512)] = None,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    stooq: Annotated[StooqClient, Depends(get_stooq_client)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    history_cache: Annotated[TTLCache, Depends(get_history_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
    live: Annotated[LivePriceService | None, Depends(get_live_prices)] = None,
) -> list[StockRankingItem]:
    sort = _parse_sort_levels(sort_by, sort_dir, _RANKING_SORT_KEYS)

    markets = _resolve_markets(market, allow_all=True)
    config = _parse_vsa_settings(vsa_settings)
    # ``all`` is the per-market rankings side by side: each is computed (and
    # cached) within its own market, which is where its relative-strength
    # ranks mean something. One market at a time keeps the work bounded.
    full_ranking: list[StockRankingItem] = []
    for scope in markets:
        full_ranking.extend(
            await _market_ranking(
                scope, config, companies, stooq, cache, history_cache, repo,
                request=request,
            )
        )

    # Today's prices, for the stocks whose exchange is trading (live_prices.py):
    # laid over the cached rows BEFORE the filters and the sort, so the price
    # bounds and a sort by price or by change read the same figures the rows
    # show. The ratings underneath stay the finished session's.
    if live is not None:
        full_ranking = live.overlay_rows(full_ranking)

    # Optional allow-list of tickers (used by the "favorites only" view).
    ticker_set: set[str] | None = None
    if tickers is not None:
        ticker_set = {listed_ticker(t.strip().casefold()) for t in tickers.split(",") if t.strip()}

    # Which methods fold into the combined cross-method score. Unknown ids are
    # dropped (a stale client can't change the maths); an empty/absent value
    # means "all methods", so the combined column is always populated.
    selected_methods: list[str] | None = None
    if methods is not None:
        known = set(method_ids())
        chosen = [m.strip() for m in methods.split(",") if m.strip() in known]
        selected_methods = chosen or None

    filtered = _query_ranking(
        full_ranking,
        q=q,
        min_rating=min_rating,
        max_rating=max_rating,
        signal=signal,
        sector=sector,
        max_days_since_signal=max_days_since_signal,
        min_price=min_price,
        max_price=max_price,
        min_volume=min_volume,
        max_volume=max_volume,
        min_price_change_pct=min_price_change_pct,
        max_price_change_pct=max_price_change_pct,
        min_combined_score=min_combined_score,
        max_combined_score=max_combined_score,
        max_dist_from_52w_high_pct=max_dist_from_52w_high_pct,
        max_dist_from_52w_low_pct=max_dist_from_52w_low_pct,
        new_52w_high=new_52w_high,
        new_52w_low=new_52w_low,
        weekly_confirms=weekly_confirms,
        tickers=ticker_set,
        selected_methods=selected_methods,
        sort=sort,
        pooled=len(markets) > 1,
        price_unit=markets[0].currency if len(markets) == 1 else None,
    )

    insider_sort = any(attr in _INSIDER_SORT_ATTRS for attr, _ in sort)
    if (insider_activity != "all" or insider_end is not None or min_insider_value is not None
            or insider_sort or min_insider_trades is not None or max_insider_trade_age is not None
            or min_insider_value_last30_days is not None):
        if repo is None:
            raise HTTPException(503, "Insider screening requires stored transaction data.")
        today = datetime.now(ZoneInfo("Europe/Warsaw")).date()
        period_end = insider_end or today
        if not date(1900, 1, 1) <= period_end <= today:
            raise HTTPException(422, "Insider period end must be between 1900-01-01 and today.")
        try:
            transactions = await repo.get_insider_transactions_bulk(
                [r.ticker for r in filtered],
                period_end - timedelta(days=max(insider_days, 30) - 1), period_end,
            )
        except Exception as exc:
            logger.exception("Insider screener database lookup failed.")
            raise HTTPException(
                503, "Insider transaction data is temporarily unavailable."
            ) from exc
        period_start = period_end - timedelta(days=insider_days - 1)
        last30_start = period_end - timedelta(days=29)
        filtered = screen_insider_activity(
            filtered,
            {ticker: [tx for tx in items if tx.effective_trade_date >= period_start]
             for ticker, items in transactions.items()},
            insider_activity, min_insider_value,
            {ticker: [tx for tx in items if tx.effective_trade_date >= last30_start]
             for ticker, items in transactions.items()},
            min_trades=min_insider_trades,
            max_trade_age=max_insider_trade_age,
            min_value_last30=min_insider_value_last30_days,
            as_of=period_end,
        )
        if insider_sort:
            filtered = _apply_sort(
                filtered, sort,
                lambda r, attr: _sort_value(
                    r, attr, pooled=len(markets) > 1,
                    price_unit=markets[0].currency if len(markets) == 1 else None,
                ),
            )

    # Total matching rows before pagination — the frontend reads this to build
    # its pager. Exposed to the browser via CORS (see main.py).
    response.headers["X-Total-Count"] = str(len(filtered))

    start = (page - 1) * page_size
    return filtered[start : start + page_size]


async def _market_ranking(
    scope: Market,
    config: VsaConfig,
    companies: GpwCompanyService,
    stooq: StooqClient,
    cache: TTLCache,
    history_cache: TTLCache,
    repo: QuoteRepository | None,
    request: Request = None,
) -> list[StockRankingItem]:
    """One market's full ranking, from the cache or computed once."""
    config = _scan_vsa_config(config)
    cache_key = ranking_cache_key(scope.id, config)
    full_ranking: list[StockRankingItem] | None = cache.get(cache_key)
    if full_ranking is not None:
        return full_ranking

    async def compute_and_cache() -> list[StockRankingItem]:
        generation = cache.generation
        logger.info("Ranking cache cold — computing the %s ranking.", scope.id)
        full_ranking = await compute_ranking(
            companies=companies.get_companies(scope.id),
            stooq=stooq,
            history_cache=history_cache,
            history_cache_ttl=settings.history_cache_seconds,
            repo=repo,
            config=config,
        )
        # If the nightly ingest cleared the cache while we were computing, this
        # list was built from pre-refresh data — serve it to this caller but
        # don't store it, or the dashboard would show yesterday's ranking as
        # today's for the whole TTL.
        if not cache.set_if_generation(
            cache_key,
            full_ranking,
            settings.history_cache_seconds,
            generation,
            pinned=config.is_default(),
        ):
            logger.info("Ranking cache invalidated during computation — not cached.")
        logger.info(
            "Ranking ready (%s): %d stocks passed pre-filters.",
            scope.id,
            len(full_ranking),
        )
        return full_ranking

    return await _scan_work.run(
        cache, cache_key, compute_and_cache, client_key=_scan_client(request)
    )


@router.get(
    "/market-overview",
    response_model=MarketOverviewResponse,
    response_model_by_alias=True,
    summary="Market breadth and the biggest rating movers",
)
async def get_market_overview(
    request: Request = None,
    limit: Annotated[int, Query(ge=1, le=25)] = DEFAULT_MOVERS,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    stooq: Annotated[StooqClient, Depends(get_stooq_client)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    history_cache: Annotated[TTLCache, Depends(get_history_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
    live: Annotated[LivePriceService | None, Depends(get_live_prices)] = None,
) -> MarketOverviewResponse:
    """The Dashboard's top-down read: how the market leans and who moved most.

    A tally over the same cached ranking rows the list shows (nothing extra is
    downloaded or stored): the verdict split, how many stocks rose or fell, how
    many set a new 52-week extreme, and the ``limit`` stocks whose VSA rating
    rose / fell the most since the previous session. ``market=all`` tallies the
    served markets together — a rating has no unit, so they can share a count.
    """
    markets = _resolve_markets(market, allow_all=True)
    config = _parse_vsa_settings(vsa_settings)
    rows: list[StockRankingItem] = []
    for scope in markets:
        rows.extend(
            await _market_ranking(
                scope, config, companies, stooq, cache, history_cache, repo,
                request=request,
            )
        )
    # Today's price moves while an exchange trades; the ratings underneath (and
    # so the verdict split and the rating movers) stay the finished session's.
    if live is not None:
        rows = live.overlay_rows(rows)
    return build_market_overview(rows, market=_scope_id(markets), limit=limit)


# ── Endpoints: manual data refresh ────────────────────────────────────────────


@router.post(
    "/refresh",
    response_model=RefreshStatusResponse,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a data refresh (Yahoo ingest → ranking → rating snapshots)",
)
async def trigger_refresh(
    request: Request,
    refresh: Annotated[RefreshService | None, Depends(get_refresh_service)],
    live: Annotated[LivePriceService | None, Depends(get_live_prices)] = None,
) -> RefreshStatusResponse:
    """Kick off the refresh pipeline in the background and return its status.

    This is the only way (besides the nightly runs) that fresh data is pulled
    from Yahoo Finance for the whole universe; it refreshes every served
    market. If a refresh is already running, the in-flight run is kept and its
    status is returned — pressing the button twice never starts two downloads.
    """
    # Prevent cross-site request forgery via simple cross-site requests
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site.strip().lower() == "cross-site":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Cross-site triggering of data refresh is forbidden.",
        )
    content_type = request.headers.get("content-type", "").lower()
    if "form-urlencoded" in content_type or "multipart/form-data" in content_type:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="HTML form submissions are not supported for data refresh.",
        )

    if refresh is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Refresh service not initialised yet — try again in a moment.",
        )
    # Pass the action log's id for THIS call down into the job, so the button
    # press and everything it sets off share one id in the audit trail.
    started = refresh.start(request_id=getattr(request.state, "request_id", None))
    if started:
        logger.info("Manual refresh triggered via POST /api/stocks/refresh.")
    else:
        logger.info("Manual refresh requested but one is already running.")
    return _status_with_live(refresh.status(), live)


def _status_with_live(
    status_: RefreshStatusResponse, live: LivePriceService | None
) -> RefreshStatusResponse:
    """The refresh status plus when today's live prices last changed.

    A page left open polls this one endpoint to learn that there is something
    new to show — the evening refresh or an hourly live-price run alike.
    """
    if live is None:
        return status_
    return status_.model_copy(
        update={
            "live_prices_at": (
                live.last_update_at.isoformat() if live.last_update_at else None
            ),
            "live_markets": {m: at.isoformat() for m, at in live.market_times().items()},
        }
    )


@router.get(
    "/refresh/status",
    response_model=RefreshStatusResponse,
    response_model_by_alias=True,
    summary="Status of the data-refresh pipeline",
)
async def get_refresh_status(
    refresh: Annotated[RefreshService | None, Depends(get_refresh_service)],
    live: Annotated[LivePriceService | None, Depends(get_live_prices)] = None,
) -> RefreshStatusResponse:
    if refresh is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Refresh service not initialised yet — try again in a moment.",
        )
    return _status_with_live(refresh.status(), live)


# ── Endpoint 3: scanner back-test statistics ─────────────────────────────────

# Same in-flight/staleness discipline as the ranking above: the back-test is
# another full-universe scan, so it shares public scan admission and keeps
# the generation guard against stale write-back after a refresh.


@router.get(
    "/scanner/stats",
    response_model=list[SignalEffectiveness],
    response_model_by_alias=True,
    summary="Back-test effectiveness stats for each VSA signal type",
)
async def get_scanner_stats(
    request: Request = None,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    stooq: Annotated[StooqClient, Depends(get_stooq_client)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    history_cache: Annotated[TTLCache, Depends(get_history_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
) -> list[SignalEffectiveness]:
    # ``all`` pools every served market into one back-test: each signal is
    # judged against its own stock's baseline, so pooling mixes nothing.
    _require_classic_vsa()
    markets = _resolve_markets(market, allow_all=True)
    config = _parse_vsa_settings(vsa_settings)
    cache_key = f"scanner:stats:{_scope_id(markets)}{config.cache_suffix()}"
    cached: list[SignalEffectiveness] | None = cache.get(cache_key)
    if cached is not None:
        return cached

    async def compute_and_cache() -> list[SignalEffectiveness]:
        generation = cache.generation
        logger.info("Scanner stats cache cold — computing.")
        raw = await compute_scanner_stats(
            companies=_market_companies(companies, markets),
            stooq=stooq,
            history_cache=history_cache,
            history_cache_ttl=settings.history_cache_seconds,
            repo=repo,
            config=config,
        )
        result = [
            SignalEffectiveness(
                signal=r.signal,
                count=r.count,
                success_pct=r.success_pct,
                reward_risk=r.reward_risk,
                active_count=r.active_count,
            )
            for r in raw
        ]
        # Built from pre-refresh data if the nightly ingest cleared the cache
        # meanwhile — serve it, but don't remember it as current.
        if not cache.set_if_generation(
            cache_key,
            result,
            settings.history_cache_seconds,
            generation,
            pinned=config.is_default(),
        ):
            logger.info(
                "Scanner stats cache invalidated during computation — not cached."
            )
        logger.info("Scanner stats ready: %d signal types.", len(result))
        return result

    return await _scan_work.run(
        cache, cache_key, compute_and_cache, client_key=_scan_client(request)
    )


# ── Endpoint: sector heatmap ──────────────────────────────────────────────────

# Heatmap uses the same bounded registry as ranking and volume scans.


@router.get(
    "/heatmap",
    response_model=HeatmapResponse,
    response_model_by_alias=True,
    summary="Sector heatmap tiles (market cap, VSA rating, price changes)",
)
async def get_heatmap(
    request: Request = None,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    stooq: Annotated[StooqClient, Depends(get_stooq_client)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    history_cache: Annotated[TTLCache, Depends(get_history_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
    live: Annotated[LivePriceService | None, Depends(get_live_prices)] = None,
) -> HeatmapResponse:
    """Data behind the Sector heatmap page (Finviz-style treemap).

    One tile per stock that passes the ranking pre-filters: tile size comes
    from the market cap, tile colour from the VSA rating or from the price
    change over the selected horizon (1D / 1M / 1Y / MAX of stored history).
    While the market trades, the price and the changes are measured from
    today's live price; the rating stays the finished session's.
    """
    # One market: tiles are sized by market cap, and caps in different
    # currencies cannot share one treemap.
    [scope] = _resolve_markets(market, allow_all=False)
    config = _scan_vsa_config(_parse_vsa_settings(vsa_settings))
    cache_key = f"heatmap:{scope.id}{config.cache_suffix()}"
    cached: HeatmapResponse | None = cache.get(cache_key)
    if cached is not None:
        return _with_live_tiles(cached, live)

    async def compute_and_cache() -> HeatmapResponse:
        generation = cache.generation
        logger.info("Heatmap cache cold — computing.")
        result = await compute_heatmap(
            companies=companies.get_companies(scope.id),
            stooq=stooq,
            history_cache=history_cache,
            history_cache_ttl=settings.history_cache_seconds,
            repo=repo,
            config=config,
        )
        # If the nightly ingest cleared the cache while we were computing,
        # this result was built from pre-refresh data — serve it to this
        # caller but don't cache it, or it would look fresh for hours.
        if not cache.set_if_generation(
            cache_key,
            result,
            settings.history_cache_seconds,
            generation,
            pinned=config.is_default(),
        ):
            logger.info("Heatmap cache invalidated during computation — not cached.")
        logger.info("Heatmap ready: %d tiles.", len(result.items))
        return result

    result = await _scan_work.run(
        cache, cache_key, compute_and_cache, client_key=_scan_client(request)
    )
    return _with_live_tiles(result, live)


def _with_live_tiles(
    result: HeatmapResponse, live: LivePriceService | None
) -> HeatmapResponse:
    """The heatmap with today's prices laid over its tiles.

    The cached response is shared by every request, so the overlay builds a
    new one and leaves the cached tiles as they were computed.
    """
    if live is None:
        return result
    return result.model_copy(update={"items": live.overlay_tiles(result.items)})


# ── Endpoint: volume-surge scanner ────────────────────────────────────────────

# Same in-flight/staleness discipline as the heatmap: one computation per cache
# key at a time, and a result computed while the nightly refresh cleared the
# cache is served but not cached (nothing re-warms this cache after a refresh,
# so a stale write would look fresh for hours).

# Sortable volume-surge columns: camelCase key (as the frontend sends it) →
# the VolumeSurgeItem attribute name (same whitelist idea as the ranking).
_SURGE_SORT_KEYS: dict[str, str] = {
    "ticker": "ticker",
    "name": "name",
    "sector": "sector",
    "lastPrice": "last_price",
    "recentAvgVolume": "recent_avg_volume",
    "baselineAvgVolume": "baseline_avg_volume",
    "volumeRatio": "volume_ratio",
    "lastDayRatio": "last_day_ratio",
    "daysAboveBaseline": "days_above_baseline",
    "peakVolumeRatio": "peak_volume_ratio",
    "priceChangePct": "price_change_pct",
    "currentRating": "current_rating",
    "lastSignal": "last_signal",
}


@router.get(
    "/volume-surge",
    response_model=VolumeSurgeResponse,
    response_model_by_alias=True,
    summary="Stocks trading on unusually high volume (multi-day relative volume)",
)
async def get_volume_surge(
    request: Request = None,
    recent_days: Annotated[int, Query(alias="recentDays", ge=1, le=20)] = (
        DEFAULT_RECENT_DAYS
    ),
    baseline_days: Annotated[int, Query(alias="baselineDays", ge=10, le=250)] = (
        DEFAULT_BASELINE_DAYS
    ),
    recent_weeks: Annotated[int | None, Query(alias="recentWeeks", ge=1, le=12)] = None,
    baseline_weeks: Annotated[int | None, Query(alias="baselineWeeks", ge=4, le=52)] = None,
    min_ratio: Annotated[float, Query(alias="minRatio", ge=1.0, le=10.0)] = (
        DEFAULT_MIN_RATIO
    ),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500, alias="pageSize")] = 25,
    sort_by: Annotated[str, Query(alias="sortBy", max_length=128)] = "volumeRatio",
    sort_dir: Annotated[str, Query(alias="sortDir", max_length=32)] = "desc",
    tickers: Annotated[str | None, Query(max_length=4000)] = None,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    stooq: Annotated[StooqClient, Depends(get_stooq_client)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    history_cache: Annotated[TTLCache, Depends(get_history_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
) -> VolumeSurgeResponse:
    """Companies whose recent trading volume is unusually high.

    Multi-day relative volume (RVOL): the average volume of the last
    ``recentDays`` sessions divided by the typical (median) volume of the
    ``baselineDays`` sessions before them. Stocks at or above ``minRatio`` are
    returned, each with its VSA rating and verdict, the age of its latest
    signal, the spread and close of the session that carried the surge, any
    break of the reference-period range, and a report date when one falls in
    the window — so the surge can be read in VSA terms rather than from the
    price move alone. Server-side sorted (default: strongest surge first) and
    paginated; ``totalCount`` carries the matching-row total.

    Supplying ``recentWeeks`` or ``baselineWeeks`` selects weekly candles and
    overrides the daily windows. The weekly defaults are 1 and 13. The
    latest candle includes volume from sessions available so far this week.

    ``tickers`` narrows the cached scan to a comma-separated favorites list
    before sorting and pagination. Omitted means all; empty matches nothing.

    ``sortBy``/``sortDir`` accept up to ``MAX_SORT_LEVELS`` comma-separated
    columns, each with its own direction, so "sector A→Z, biggest surge first"
    is ``sortBy=sector,volumeRatio&sortDir=asc,desc``.
    """
    sort = _parse_sort_levels(sort_by, sort_dir, _SURGE_SORT_KEYS)
    weekly_windows = None
    if recent_weeks is not None or baseline_weeks is not None:
        weekly_windows = (
            recent_weeks or DEFAULT_RECENT_WEEKS,
            baseline_weeks or DEFAULT_BASELINE_WEEKS,
        )

    markets = _resolve_markets(market, allow_all=True)
    config = _parse_vsa_settings(vsa_settings)
    # A relative-volume ratio has no unit, so ``all`` simply puts the per-market
    # scans side by side; each is computed and cached on its own.
    scans = [
        await _market_volume_surge(
            scope,
            config,
            recent_days,
            baseline_days,
            min_ratio,
            companies,
            stooq,
            cache,
            history_cache,
            repo,
            request=request,
            weekly_windows=weekly_windows,
        )
        for scope in markets
    ]
    full = scans[0]
    if len(scans) > 1:
        full = full.model_copy(
            update={
                "as_of": max((x.as_of for x in scans if x.as_of), default=None),
                "scanned_count": sum(x.scanned_count for x in scans),
                "total_count": sum(x.total_count for x in scans),
                "items": [item for x in scans for item in x.items],
            }
        )

    # Cheap per-request pass over the cached full scan — same split as the
    # ranking: the expensive computation stays fully cached, only this
    # in-memory filter + sort + slice runs per request.
    items = full.items
    if tickers is not None:
        ticker_set = {listed_ticker(t.strip().casefold()) for t in tickers.split(",") if t.strip()}
        items = [item for item in items if item.ticker.casefold() in ticker_set]
    pooled = len(markets) > 1
    price_unit = markets[0].currency if len(markets) == 1 else None
    ordered = _apply_sort(
        items,
        sort,
        lambda i, attr: _sort_value(i, attr, pooled=pooled, price_unit=price_unit),
    )
    start = (page - 1) * page_size
    return full.model_copy(
        update={"total_count": len(ordered), "items": ordered[start : start + page_size]}
    )


async def _market_volume_surge(
    scope: Market,
    config: VsaConfig,
    recent_days: int,
    baseline_days: int,
    min_ratio: float,
    companies: GpwCompanyService,
    stooq: StooqClient,
    cache: TTLCache,
    history_cache: TTLCache,
    repo: QuoteRepository | None,
    request: Request = None,
    *,
    weekly_windows: tuple[int, int] | None = None,
) -> VolumeSurgeResponse:
    """One market's full volume-surge scan, from the cache or computed once."""
    config = _scan_vsa_config(config)
    window_key = (
        f"weekly:{weekly_windows[0]}:{weekly_windows[1]}"
        if weekly_windows
        else f"{recent_days}:{baseline_days}"
    )
    cache_key = f"volume-surge:{scope.id}:{window_key}:{min_ratio}{config.cache_suffix()}"
    full: VolumeSurgeResponse | None = cache.get(cache_key)
    if full is not None:
        return full

    async def compute_and_cache() -> VolumeSurgeResponse:
        generation = cache.generation
        logger.info("Volume-surge cache cold — computing the %s scan.", scope.id)
        full = await compute_volume_surge(
            companies=companies.get_companies(scope.id),
            stooq=stooq,
            history_cache=history_cache,
            history_cache_ttl=settings.history_cache_seconds,
            repo=repo,
            config=config,
            recent_days=recent_days,
            baseline_days=baseline_days,
            weekly_windows=weekly_windows,
            min_ratio=min_ratio,
        )
        if not cache.set_if_generation(
            cache_key, full, settings.history_cache_seconds, generation
        ):
            logger.info("Volume-surge cache invalidated during computation — not cached.")
        logger.info(
            "Volume surge ready (%s): %d of %d scanned stocks above ratio %.2f.",
            scope.id,
            len(full.items),
            full.scanned_count,
            min_ratio,
        )
        return full

    return await _scan_work.run(
        cache, cache_key, compute_and_cache, client_key=_scan_client(request)
    )


# ── Endpoint: capital-expenditure screen ─────────────────────────────────────

# Sortable capex columns: camelCase key (as the frontend sends it) → the
# CapexItem attribute name (same whitelist idea as the ranking).
_CAPEX_SORT_KEYS: dict[str, str] = {
    "ticker": "ticker",
    "name": "name",
    "sector": "sector",
    "capex": "capex",
    "capexTtm": "capex_ttm",
    "capexAnnual": "capex_annual",
    "capexGrowthYoyPct": "capex_growth_yoy_pct",
    "capexToRevenuePct": "capex_to_revenue_pct",
    "capexToOcfPct": "capex_to_ocf_pct",
    "operatingCashFlow": "operating_cash_flow",
}

_capex_locks = LockRegistry()


@router.get(
    "/capex",
    response_model=CapexResponse,
    response_model_by_alias=True,
    summary="How much each company invests in itself (capital expenditure)",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Stored investment data could not be read"
        },
    },
)
async def get_capex(
    q: Annotated[str | None, Query(max_length=50)] = None,
    sector: Annotated[str | None, Query()] = None,
    currency: Annotated[str | None, Query(max_length=8)] = None,
    with_data: Annotated[bool, Query(alias="withData")] = True,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500, alias="pageSize")] = 25,
    sort_by: Annotated[str, Query(alias="sortBy", max_length=128)] = "capex",
    sort_dir: Annotated[str, Query(alias="sortDir", max_length=32)] = "desc",
    market: MarketParam = None,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)] = ...,
    cache: Annotated[TTLCache, Depends(get_ranking_cache)] = ...,
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)] = ...,
) -> CapexResponse:
    """Companies ranked by how much money they invest in their own business.

    Capital expenditure (capex) is the cash spent on plants, machines,
    buildings and software. Figures come from the stored Yahoo cash-flow
    statements (refreshed with the weekly fundamentals pass), never from a
    live fetch — the screen covers the whole universe at once.

    One market per request (``market``, default the GPW). ``currency``
    defaults to that market's own currency (PLN for the GPW, USD for the US,
    EUR for Germany/France/Netherlands, GBP for the UK) because amounts in
    different currencies do not compare: a Hungarian issuer reporting in
    forint would top a zloty-sorted list on unit size alone. ``currency=all``
    lifts the filter (the percentage columns stay comparable either way).

    ``withData=false`` keeps companies Yahoo has no capex for; they carry null
    figures rather than zeros, because "not reported" is not "invested
    nothing". Server-side sorted (default: biggest investor first) and
    paginated; ``totalCount`` carries the matching-row total. ``sortBy`` and
    ``sortDir`` accept up to ``MAX_SORT_LEVELS`` comma-separated columns, each
    with its own direction, so later columns break the first one's ties.

    A failed database read answers 503 rather than an empty screen, so a
    momentary outage is never remembered as "this app has no capex data".
    """
    sort = _parse_sort_levels(sort_by, sort_dir, _CAPEX_SORT_KEYS)

    [scope] = _resolve_markets(market, allow_all=False)
    cache_key = f"capex:{scope.id}:full"
    full: CapexResponse | None = cache.get(cache_key)
    if full is None:
        async with _capex_locks.get(cache_key):
            # A concurrent request may have finished computing while we waited.
            full = cache.get(cache_key)
            if full is None:
                generation = cache.generation
                loaded = await _load_capex(companies.get_companies(scope.id), repo)
                if loaded is None:
                    # The database read failed. Caching the empty screen here
                    # would tell every visitor for the next cache lifetime that
                    # the app has no investment data at all, and send them to a
                    # Refresh button that cannot fix a database outage. Fail
                    # loudly instead — the page shows the error and a Retry.
                    raise HTTPException(
                        status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=(
                            "Could not read the stored investment data. "
                            "Please try again in a moment."
                        ),
                    )
                full = loaded
                if not cache.set_if_generation(
                    cache_key, full, settings.history_cache_seconds, generation
                ):
                    logger.info("Capex cache invalidated during load — not cached.")

    # Cheap per-request pass over the cached screen: filter → sort → slice.
    # Both text filters are stripped ONCE and the stripped value is used for
    # the "all" sentinel as well as the comparison — otherwise "%20all%20"
    # would slip past the sentinel and then match nothing.
    wanted_currency = (currency or scope.major_currency).strip().upper()
    wanted_sector = (sector or "").strip().casefold()
    rows = full.items
    if with_data:
        rows = [r for r in rows if r.capex is not None]
    if wanted_currency.casefold() != "all":
        # The currency filter exists so amounts stay comparable, so it only
        # judges rows that HAVE an amount: a company with no reported capex has
        # nothing to compare and must survive into the withData=false view.
        rows = [r for r in rows if r.capex is None or r.currency == wanted_currency]
    if q and q.strip():
        needle = q.strip().casefold()
        listing = listed_ticker(needle)
        rows = [
            r
            for r in rows
            if r.ticker.casefold() == listing
            or needle in r.ticker.casefold()
            or needle in r.name.casefold()
        ]
    if wanted_sector and wanted_sector != "all":
        rows = [r for r in rows if (r.sector or "").casefold() == wanted_sector]

    ordered = _apply_sort(rows, sort, _sort_value)
    start = (page - 1) * page_size
    return full.model_copy(
        update={
            "items": ordered[start : start + page_size],
            "total_count": len(ordered),
        }
    )


async def _load_capex(
    tracked: list[GpwCompany],
    repo: QuoteRepository | None,
) -> CapexResponse | None:
    """Read stored cash-flow + revenue data and build the full screen.

    Without a database there is nothing to read: the figures only ever arrive
    through the ingest job, so the screen comes back empty (the page tells the
    user to run a refresh) rather than triggering ~200 live Yahoo calls. That
    is a stable state, so the caller may cache it.

    Returns ``None`` when the database read itself failed. "The query blew up"
    and "nobody has any capex" look identical once both are an empty screen,
    and the caller must never cache the first as if it were the second.
    """
    if repo is None:
        logger.info("Capex screen requested without a database — returning empty.")
        return CapexResponse(scanned_count=len(tracked))

    try:
        cashflow = await repo.get_all_cashflow()
        revenue = await repo.get_all_revenue()
    except Exception:
        logger.exception("Capex screen: DB read failed.")
        return None

    screen = build_capex_screen(tracked, cashflow, revenue)
    logger.info(
        "Capex screen ready: %d of %d companies have capex data.",
        screen.with_data_count,
        screen.scanned_count,
    )
    return screen


# ── Endpoint 4: raw EOD history ───────────────────────────────────────────────


@router.get(
    "/{ticker}/history",
    response_model=StockHistoryResponse,
    summary="End-of-day OHLCV history for a ticker",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker or date range"},
        status.HTTP_502_BAD_GATEWAY: {"description": "stooq.pl unavailable"},
    },
)
async def get_history(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: Annotated[date | None, Query()] = None,
) -> StockHistoryResponse:
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")
    if from_ is not None and to is not None and from_ > to:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "'from' must not be later than 'to'.")

    normalized = _resolve_ticker(ticker, companies)

    company = companies.find(normalized)

    # For the history endpoint, cache the full StockHistoryResponse object.
    resp_cache_key = f"resp:history:{normalized}:{from_}:{to}"
    cached_resp: StockHistoryResponse | None = cache.get(resp_cache_key)
    if cached_resp is not None:
        return cached_resp

    quotes = await _get_quotes(
        normalized,
        from_date=from_ or (date.today() - timedelta(days=365)),
        to_date=to,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )

    response = StockHistoryResponse(
        ticker=normalized.upper(),
        name=company.name if company else None,
        quotes=quotes,
    )
    cache.set(resp_cache_key, response, settings.history_cache_seconds)
    return response


def _no_intraday_detail(spec: TimeframeSpec, ticker: str) -> str:
    """The message shown when a stock simply has no intraday history.

    Written for the reader, not the developer: the chart is fine, the company
    is fine, this particular bar size just is not available for it — and the
    daily chart, which is what the rest of the page is built on, still is.
    """
    return (
        f"No {spec.label} intraday data is available for {ticker.upper()}. "
        "Yahoo Finance does not publish intraday bars for every GPW listing — "
        "the daily and weekly charts still work."
    )


async def _timeframe_bars(
    spec: TimeframeSpec,
    ticker: str,
    from_date: date,
    to_date: date | None,
    daily_context: list[StooqDailyQuote],
    cache: TTLCache,
    stooq: StooqClient,
) -> list:
    """Chart bars for one non-daily timeframe, *including* run-up context.

    The full series is returned — context bars before ``from_date`` as well as
    the displayed ones — because the VSA engine needs a warm rolling window to
    detect anything. The caller runs the engine over all of it and then clips
    both bars and markers to the display window, the same way the per-method
    overlays already work.

    Weekly bars are aggregated from the daily history the endpoint has already
    fetched (no new request). Intraday bars are not stored by this app at all,
    so they are fetched live from Yahoo and cached briefly per (ticker,
    interval, window).
    """
    if not spec.intraday:
        # 1w — the stock's own daily bars, aggregated into ISO-week candles.
        return resample_weekly(daily_context)

    # Enough extra calendar days for the engine's rolling context to be warm by
    # the first displayed bar (plus slack for weekends/holidays).
    warmup_days = math.ceil(_INTRADAY_WARMUP_BARS / bars_per_session(spec)) + 5
    requested_days = (date.today() - from_date).days + warmup_days
    days = clamp_lookback_days(spec, requested_days)

    cache_key = f"intraday:{ticker}:{spec.id}:{days}"
    bars = cache.get(cache_key)

    # A remembered "there is nothing here" — answer without touching Yahoo.
    if bars is _NO_INTRADAY:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=_no_intraday_detail(spec, ticker)
        )

    if bars is None:
        try:
            raw = await stooq.get_intraday_history(
                ticker, spec.yahoo_interval or spec.id, days
            )
        except NoIntradayDataError as exc:
            # The provider answered, and the answer was "this company has no
            # intraday history". That is permanent, so it must NOT come back as
            # a 502: the frontend retries those five times over ~15 seconds,
            # which asks Yahoo the same settled question six times. A 404 says
            # "the thing you asked for does not exist", which no sane client
            # retries — and caching the refusal stops the next page view from
            # re-asking either.
            logger.info(
                "No %s intraday data for %s: %s", spec.label, ticker.upper(), exc
            )
            cache.set(cache_key, _NO_INTRADAY, _INTRADAY_MISS_SECONDS)
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, detail=_no_intraday_detail(spec, ticker)
            ) from exc
        except StooqAccessError as exc:
            # The provider itself could not be reached. Temporary — 502, which
            # the frontend is right to retry.
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                detail=(
                    f"Could not reach the intraday data provider for "
                    f"'{ticker.upper()}' ({spec.label}): {exc}"
                ),
            ) from exc
        # Yahoo has no 4-hour bar, so it is built from the hourly ones.
        bars = group_intraday(raw, spec.group)
        cache.set(cache_key, bars, _INTRADAY_CACHE_SECONDS)

    if to_date is not None:
        bars = [b for b in bars if b.date.date() <= to_date]
    return bars


# ── Endpoint 5: OHLCV + VSA signals ──────────────────────────────────────────


@router.get(
    "/{ticker}/signals",
    response_model=StockSignalsResponse,
    response_model_by_alias=True,
    summary="OHLCV history and VSA signal overlay for a ticker",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker, date range or interval"},
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "This stock has no intraday history at the requested interval "
                "(permanent — do not retry; the daily/weekly charts still work)"
            )
        },
        status.HTTP_502_BAD_GATEWAY: {"description": "Data provider unavailable"},
    },
)
async def get_signals(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    from_date: Annotated[date | None, Query(alias="fromDate")] = None,
    to_date: Annotated[date | None, Query(alias="toDate")] = None,
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
    interval: Annotated[str | None, Query(alias="interval")] = None,
    live_prices: Annotated[LivePriceService | None, Depends(get_live_prices)] = None,
) -> StockSignalsResponse:
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")
    spec = get_timeframe(interval)
    if spec is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Unknown interval '{interval}'. Supported: {', '.join(timeframe_ids())}.",
        )
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "'fromDate' must not be later than 'toDate'."
        )

    config = _parse_vsa_settings(vsa_settings)

    normalized = _resolve_ticker(ticker, companies)

    effective_from = from_date or (date.today() - timedelta(days=_SIGNALS_DEFAULT_DAYS))
    effective_to = to_date

    # Fetch the display window PLUS a long run-up in a single call. Trend-
    # following method overlays (Minervini's 200-day MA, …) need far more
    # history than a short display range holds, so we fetch the wider window
    # once and slice the display bars from it — the candles, VSA overlay and
    # rating below run on the exact requested window, unchanged, while
    # ``overlay_quotes`` feeds the per-method overlays further down.
    overlay_quotes = await _get_quotes(
        normalized,
        from_date=effective_from - timedelta(days=_METHOD_LOOKBACK_DAYS),
        to_date=effective_to,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    quotes = [q for q in overlay_quotes if q.date >= effective_from]

    company = companies.find(normalized)

    # Daily bars the rating is read from. On a daily chart that is simply the
    # requested window, exactly as before. On an intraday one it must NOT be:
    # those windows are short by nature (five days of 30-minute candles is five
    # daily bars — fewer than the engine's rolling lookback), which would detect
    # nothing and collapse the page's rating to a neutral 50 the moment someone
    # switched timeframe. So a non-daily chart rates the stock over the standard
    # ~1-year daily window instead, keeping the header rating the same number
    # the dashboard and the summary cards show.
    rating_quotes = quotes
    if spec.id != _DAILY_TIMEFRAME_ID and overlay_quotes:
        cutoff = overlay_quotes[-1].date - timedelta(days=_SIGNALS_DEFAULT_DAYS)
        rating_quotes = [q for q in overlay_quotes if q.date >= cutoff]

    signals = detect_signals(rating_quotes, config)

    # Ratings are keyed to the last session date, not the wall-clock date, so
    # identical data yields identical ratings regardless of when it is viewed;
    # ratingChange measures what the newest session changed (see ranking).
    if rating_quotes:
        as_of = rating_quotes[-1].date
        rating = compute_rating(signals, as_of)
        if len(rating_quotes) >= 2:
            prior_signals = [s for s in signals if s.date < as_of]
            rating_change = rating - compute_rating(prior_signals, rating_quotes[-2].date)
        else:
            rating_change = 0
    else:
        rating = 50
        rating_change = 0

    # ── Multi-timeframe (weekly) confirmation ────────────────────────────────
    # The same weekly read the ranking rows carry, so the stock page and the
    # dashboard's "1W" chip agree. It is computed from ``overlay_quotes`` — the
    # WIDEST daily window this request already holds — for two reasons: the
    # weekly engine needs ~30 weekly bars of context (a 3-month chart range
    # would starve it), and ``compute_weekly_view`` caps itself at the last 52
    # weekly bars, so a wider fetch cannot move the answer. That cap is what
    # makes this identical to the ranking's read despite the different windows.
    #
    # The agreement compares it against THIS page's daily verdict (derived from
    # the same decayed score as the header rating), not the ranking's, so the
    # card can never contradict the number printed next to it.
    weekly = compute_weekly_view(overlay_quotes, config)
    weekly_agree: str | None = None
    if weekly.available and weekly.verdict is not None and rating_quotes:
        daily_verdict, _ = verdict_from_signals(signals, rating_quotes[-1].date)
        weekly_agree = weekly_agreement(daily_verdict, weekly.verdict)

    last_close = float(rating_quotes[-1].close) if rating_quotes else 0.0
    prev_close = (
        float(rating_quotes[-2].close) if len(rating_quotes) >= 2 else last_close
    )
    price_change_pct = (
        round((last_close - prev_close) / prev_close * 100, 2) if prev_close else 0.0
    )

    # Today's price while the exchange trades — the header's price and change,
    # and the chart's forming candle. Only on a chart that reaches today: a
    # window ending in the past is a look at that past, and today's price has
    # no place in it. The rating above stays the finished session's.
    live = live_prices.get(normalized) if live_prices is not None else None
    if (
        live is None
        or to_date is not None
        or not rating_quotes
        or live.session_date <= rating_quotes[-1].date
    ):
        live = None
    else:
        last_close = live.price
        if live.change_pct is not None:
            price_change_pct = live.change_pct

    # ── Chart series ─────────────────────────────────────────────────────────
    # Everything above is the DAILY read of the stock and stays daily whatever
    # the chart shows: the rating, verdict and price in the page header are the
    # same numbers the dashboard, the ranking and every other card use, and a
    # 30-minute chart must not quietly redefine them.
    #
    # What the timeframe selector changes is the chart itself — the candles and
    # the VSA markers on them. VSA is timeframe-agnostic (the same spread/volume
    # relationships are read on any bar size), so the unchanged engine simply
    # runs over the chosen series.
    chart_bars: list = quotes
    chart_signals = [s for s in signals if s.date >= (quotes[0].date if quotes else effective_from)]
    if spec.id != _DAILY_TIMEFRAME_ID:
        all_bars = await _timeframe_bars(
            spec, normalized, effective_from, effective_to, overlay_quotes, cache, stooq
        )
        all_signals = detect_signals(all_bars, config)
        # Clip context bars (and their markers) back off, so the user gets the
        # window they asked for — with markers that had real history behind them.
        chart_bars = [b for b in all_bars if _bar_day(b) >= effective_from]
        cutoff = _bar_day(chart_bars[0]) if chart_bars else effective_from
        chart_signals = [s for s in all_signals if _bar_day(s) >= cutoff]

    history = [
        CandleBar(
            time=b.date,
            open=float(b.open),
            high=float(b.high),
            low=float(b.low),
            close=float(b.close),
            volume=b.volume,
        )
        for b in chart_bars
    ]

    vsa_signal_responses = [
        VsaSignalResponse(
            date=s.date,
            signal_name=s.signal_name.value,
            type=s.type.value,  # type: ignore[arg-type]
        )
        for s in chart_signals
    ]

    # Per-method chart overlays for every OTHER registered method (Minervini,
    # …). VSA is skipped — its overlay is already ``vsa_signals`` above.
    #
    # These run on ``overlay_quotes`` (the wide window fetched up front, with the
    # ~400-day run-up trend-following methods like Minervini's 200-day MA need)
    # and the resulting markers are clipped to the displayed range, so the
    # candles, VSA overlay and rating stay exactly the requested window. One
    # method raising must never take the whole chart down — failures degrade to
    # an empty overlay for that method.
    display_start = quotes[0].date if quotes else effective_from

    method_signals: list[MethodSignalGroup] = []
    # Only on the daily chart. Minervini's template is built on a 200-*day*
    # moving average and the breakout on a 50-*day* base; run over 30-minute
    # bars those become a 200-bar (≈ 2-week) MA and a two-day "base" — a
    # different rule wearing the method's name. Better no layer than a wrong
    # one, so the chart shows VSA alone on non-daily timeframes.
    for method in all_methods() if spec.id == _DAILY_TIMEFRAME_ID else ():
        if method.id == _VSA_METHOD_ID:
            continue
        try:
            fired = method.signals(overlay_quotes, config)
        except Exception:
            logger.exception(
                "Method '%s' overlay failed for %s.", method.id, normalized
            )
            fired = []
        method_signals.append(
            MethodSignalGroup(
                method_id=method.id,
                name=method.name,
                direction=method.direction,
                signals=[
                    MethodSignalItem(date=s.date, label=s.label, type=s.type)
                    for s in fired
                    if s.date >= display_start
                ],
            )
        )

    return StockSignalsResponse(
        ticker=normalized.upper(),
        name=company.name if company else None,
        sector=company.sector if company else None,
        **_stock_identity(normalized, company),
        last_price=last_close,
        price_change_pct=price_change_pct,
        current_rating=rating,
        rating_change=rating_change,
        history=history,
        vsa_signals=vsa_signal_responses,
        method_signals=method_signals,
        interval=spec.id,
        intraday=spec.intraday,
        history_start=_bar_day(chart_bars[0]) if chart_bars else None,
        weekly_rating=weekly.rating,
        weekly_signal=weekly.verdict,
        weekly_agreement=weekly_agree,  # type: ignore[arg-type]
        live=live,
    )


# ── Endpoint: VSA rating history ─────────────────────────────────────────────


@router.get(
    "/{ticker}/rating-history",
    response_model=RatingHistoryResponse,
    response_model_by_alias=True,
    summary="Stored daily VSA rating snapshots for a ticker",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker or date range"},
    },
)
async def get_rating_history(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    from_date: Annotated[date | None, Query(alias="fromDate")] = None,
    to_date: Annotated[date | None, Query(alias="toDate")] = None,
) -> RatingHistoryResponse:
    """How the stock's VSA rating (its "attractiveness") evolved over time.

    Primary source: the ``rating_snapshots`` table, written by the refresh
    pipeline (one point per trading day, DEFAULT engine settings). When no
    snapshots exist yet — first run, or the app has no database — the history
    is derived on-the-fly from the stored OHLCV bars instead, so the chart
    always has data.
    """
    _require_classic_vsa()
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "'fromDate' must not be later than 'toDate'."
        )

    normalized = _resolve_ticker(ticker, companies)

    company = companies.find(normalized)
    currency = quote_currency(company) if company else market_of(normalized).currency
    effective_from = from_date or (date.today() - timedelta(days=_SIGNALS_DEFAULT_DAYS))

    # 1. Stored snapshots (the persisted "attractiveness" history).
    if repo is not None:
        try:
            points = await repo.get_rating_history(normalized, effective_from, to_date)
        except Exception:
            logger.exception("Rating-history DB lookup failed for %s.", normalized)
            points = []
        if points:
            return RatingHistoryResponse(
                ticker=normalized.upper(),
                name=company.name if company else None,
                currency=currency,
                points=points,
                source="db",
            )

    # Fetch context before the displayed range so changing the chart range
    # cannot change the rating for the same session.
    quotes = await _get_quotes(
        normalized,
        from_date=effective_from - timedelta(days=RATING_LOOKBACK_DAYS),
        to_date=to_date,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    snapshot_dates = {
        q.date for q in quotes
        if q.date >= effective_from and (to_date is None or q.date <= to_date)
    }
    points = await asyncio.to_thread(
        build_rating_points, quotes, currency, snapshot_dates=snapshot_dates,
    )
    return RatingHistoryResponse(
        ticker=normalized.upper(),
        name=company.name if company else None,
        currency=currency,
        points=points,
        source="computed",
    )


# ── Endpoint 6: AI second-opinion analysis ───────────────────────────────────


@router.get(
    "/{ticker}/ai-analysis",
    response_model=AiAnalysisResponse,
    response_model_by_alias=True,
    summary="AI insight analysis of the stock's VSA picture",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
        status.HTTP_404_NOT_FOUND: {"description": "No price history for this ticker"},
        status.HTTP_502_BAD_GATEWAY: {"description": "stooq.pl unavailable"},
    },
)
async def get_ai_analysis(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
) -> AiAnalysisResponse:
    """Chart-context second opinion on the rule-detected VSA signals.

    Computed locally by the built-in insight engine (``app/analysis/ai_insight``)
    from the same data the chart uses — no external AI services involved. The
    rule engine stays the source of truth for detection; this endpoint judges
    each signal by its follow-through, volume behaviour, trend background and
    historical track record on this stock, then explains it in plain language.
    """
    _require_classic_vsa()
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)

    config = _parse_vsa_settings(vsa_settings)

    quotes = await _get_quotes(
        normalized,
        from_date=date.today() - timedelta(days=_SIGNALS_DEFAULT_DAYS),
        to_date=None,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    if not quotes:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No price history available for '{normalized}'.",
        )

    signals = detect_signals(quotes, config)
    # Keyed to the last session date (not the calendar day) — see /signals.
    rating = compute_rating(signals, quotes[-1].date)
    company = companies.find(normalized)

    return analyze_stock(
        ticker=normalized,
        name=company.name if company else None,
        quotes=quotes,
        signals=signals,
        rating=rating,
        currency=_stock_identity(normalized, company)["currency"] or "PLN",
    )


# ── Endpoint: VSA trust score (prediction accuracy) ──────────────────────────


@router.get(
    "/{ticker}/trust-score",
    response_model=TrustScoreResponse,
    response_model_by_alias=True,
    summary="Prediction-accuracy (trust) score of the VSA engine on this stock",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
        status.HTTP_404_NOT_FOUND: {"description": "No price history for this ticker"},
        status.HTTP_502_BAD_GATEWAY: {"description": "stooq.pl unavailable"},
    },
)
async def get_trust_score(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
) -> TrustScoreResponse:
    """How trustworthy the VSA engine's strong calls have been on this stock.

    Runs the same signal detection as the chart, then back-tests every
    historical Strong Buy / Strong Sell verdict (forward return over the next
    10 sessions vs. the stock's own baseline move) and folds the results into
    a single 0–100 trust score. Computed locally by
    ``app/analysis/trust_score.py``; deterministic, no external services.
    """
    _require_classic_vsa()
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)

    config = _parse_vsa_settings(vsa_settings)

    quotes = await _get_quotes(
        normalized,
        from_date=date.today() - timedelta(days=_SIGNALS_DEFAULT_DAYS),
        to_date=None,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    if not quotes:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No price history available for '{normalized}'.",
        )

    signals = detect_signals(quotes, config)
    company = companies.find(normalized)

    return compute_trust_score(
        ticker=normalized,
        name=company.name if company else None,
        quotes=quotes,
        signals=signals,
    )


# ── Endpoint: consolidated analytics opinion summary ─────────────────────────


@router.get(
    "/{ticker}/opinion-summary",
    response_model=AnalyticsSummaryResponse,
    response_model_by_alias=True,
    summary="Consolidated 'bottom line' fusing every per-stock analytics opinion",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
        status.HTTP_404_NOT_FOUND: {"description": "No price history for this ticker"},
        status.HTTP_502_BAD_GATEWAY: {"description": "stooq.pl unavailable"},
    },
)
async def get_opinion_summary(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    vsa_settings: Annotated[str | None, Query(alias="settings")] = None,
) -> AnalyticsSummaryResponse:
    """One consolidated read that pulls the app's separate opinions together.

    Fuses the VSA rating/verdict, the AI Insight second opinion, the Signal
    Trust Score and every trading method into a single stance, an agreement
    score and a plain-language reconciliation — where the signals agree, where
    they disagree, and the bottom line. Computed locally by
    ``app/analysis/analytics_summary.py`` from the same engines the individual
    cards use, so it can never contradict them; no external AI services.
    """
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)

    config = _parse_vsa_settings(vsa_settings)

    # Two windows from one fetch. The VSA / AI / trust part reads one year,
    # like the cards it summarises; the trading methods read the window the
    # ranking gives them (CONTEXT_HISTORY_DAYS), so each method row agrees with
    # its Dashboard column. One year alone is ~250 sessions, under the 252
    # Minervini needs — it read "unavailable" on every stock page.
    today = date.today()
    method_quotes = await _get_quotes(
        normalized,
        from_date=today - timedelta(days=max(CONTEXT_HISTORY_DAYS, _SIGNALS_DEFAULT_DAYS)),
        to_date=None,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    year_from = today - timedelta(days=_SIGNALS_DEFAULT_DAYS)
    quotes = [q for q in method_quotes if q.date >= year_from]
    if not quotes:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No price history available for '{normalized}'.",
        )

    company = companies.find(normalized)

    def compute_summary() -> AnalyticsSummaryResponse:
        signals = detect_signals(quotes, config)
        return build_analytics_summary(
            ticker=normalized,
            name=company.name if company else None,
            quotes=quotes,
            signals=signals,
            config=config,
            method_quotes=method_quotes,
        )

    return await asyncio.to_thread(compute_summary)


# ── Endpoint: single-stock volume (RVOL) reading ─────────────────────────────


@router.get(
    "/{ticker}/volume",
    response_model=TickerVolumeResponse,
    response_model_by_alias=True,
    summary="Multi-day relative-volume (RVOL) reading for one stock",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
        status.HTTP_404_NOT_FOUND: {"description": "No price history for this ticker"},
        status.HTTP_502_BAD_GATEWAY: {"description": "stooq.pl unavailable"},
    },
)
async def get_ticker_volume(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    recent_days: Annotated[
        int, Query(alias="recentDays", ge=1, le=10)
    ] = DEFAULT_RECENT_DAYS,
    baseline_days: Annotated[
        int, Query(alias="baselineDays", ge=10, le=60)
    ] = DEFAULT_BASELINE_DAYS,
) -> TickerVolumeResponse:
    """This one stock's unusual-volume reading, matching the /volume-surge screen.

    The single-ticker form of the volume-surge scanner: the same multi-day
    relative volume (RVOL) — the average volume of the last ``recentDays``
    sessions divided by the typical (median) volume of the ``baselineDays``
    sessions before them — computed with the shared ``compute_surge_metrics``
    helper, so a
    stock's page and the scanner can never disagree. ``available`` is False
    (and the figures null) when the stored history is shorter than the two
    windows combined.
    """
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)

    quotes = await _get_quotes(
        normalized,
        from_date=date.today() - timedelta(days=_SIGNALS_DEFAULT_DAYS),
        to_date=None,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    if not quotes:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No price history available for '{normalized}'.",
        )

    metrics = compute_surge_metrics(quotes, recent_days, baseline_days)
    if metrics is None:
        # Too little history to score — report the shape with nulls rather than
        # 404, so the card can say "not enough data" instead of erroring.
        return TickerVolumeResponse(
            ticker=normalized.upper(),
            as_of=quotes[-1].date,
            recent_days=recent_days,
            baseline_days=baseline_days,
            available=False,
            last_volume=quotes[-1].volume,
        )

    return TickerVolumeResponse(
        ticker=normalized.upper(),
        as_of=quotes[-1].date,
        recent_days=recent_days,
        baseline_days=baseline_days,
        available=True,
        recent_avg_volume=metrics.recent_avg_volume,
        baseline_avg_volume=metrics.baseline_avg_volume,
        volume_ratio=round(metrics.volume_ratio, 2),
        last_day_ratio=round(metrics.last_day_ratio, 2),
        days_above_baseline=metrics.days_above_baseline,
        price_change_pct=metrics.price_change_pct,
        last_volume=quotes[-1].volume,
    )


# ── Endpoint 7: company fundamentals ─────────────────────────────────────────

# How far back the fundamentals endpoint asks for bars, to cover the 5-year
# price return. `_get_quotes` backfills and PERSISTS anything the DB is
# missing, so opening a stock page deepens that ticker's stored history once.
_RETURNS_HISTORY_DAYS = 5 * 365 + 30
# How long "Yahoo has no cash-flow statement for this company" is remembered.
# Roughly one GPW company in twenty is permanently in that state, and each
# check costs two network round trips, so without a marker every single view of
# such a stock's page repeats the whole fetch to learn nothing. A day is safe:
# these figures only move when a company publishes a report, and the nightly
# refresh clears this cache anyway.
_CAPEX_MISS_TTL_SECONDS = 24 * 60 * 60


@router.get(
    "/{ticker}/fundamentals",
    response_model=CompanyFundamentalsResponse,
    response_model_by_alias=True,
    summary="Company description, financial ratios and quarterly reports",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
        status.HTTP_404_NOT_FOUND: {"description": "No fundamentals data stored yet"},
    },
)
async def get_fundamentals(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
) -> CompanyFundamentalsResponse:
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)

    company = companies.find(normalized)

    # Try DB first (populated by daily ingest).
    fundamentals: CompanyFundamentalsResponse | None = None
    if repo is not None:
        try:
            fundamentals = await repo.get_fundamentals(normalized)
        except Exception:
            logger.exception("DB fundamentals lookup failed for %s.", normalized)

    # On cache miss (DB empty or no DB), fetch live from Yahoo Finance.
    if fundamentals is None and isinstance(stooq, YahooFinanceClient):
        try:
            metrics = await stooq.get_fundamentals(normalized)
            quarterly = await stooq.get_quarterly_reports(normalized)
            fundamentals = CompanyFundamentalsResponse(
                ticker=normalized.upper(),
                metrics=metrics,
                quarterly_reports=quarterly,
            )
            # Persist so the next request is served from DB.
            if repo is not None:
                await repo.upsert_fundamentals(normalized, metrics)
                if quarterly:
                    await repo.upsert_quarterly(normalized, quarterly)
        except Exception:
            logger.exception("Live fundamentals fetch failed for %s.", normalized)

    if fundamentals is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No fundamentals data available for '{normalized}'.",
        )

    # Trailing price returns, computed from the same stored EOD bars the
    # charts use (never an external "1Y return" field), so the figures always
    # agree with what the user sees on the chart. A price-history failure must
    # not take the whole card down — the rest of the payload is still useful.
    price_returns: PriceReturns | None = None
    try:
        quotes = await _get_quotes(
            normalized,
            from_date=date.today() - timedelta(days=_RETURNS_HISTORY_DAYS),
            to_date=None,
            cache=cache,
            cache_ttl=settings.history_cache_seconds,
            repo=repo,
            stooq=stooq,
        )
        if quotes:
            price_returns = compute_price_returns(quotes)
    except Exception:
        logger.exception("Price returns unavailable for %s.", normalized)

    # Capital expenditure — how much the company invests in itself.
    ttm_revenue = sum_ttm(fundamentals.quarterly_reports, "total_revenue")
    capex = await _load_ticker_capex(
        normalized,
        repo=repo,
        stooq=stooq,
        cache=cache,
        # Prefer the summed quarters (same basis as the capex figure); fall
        # back to Yahoo's own trailing-12-month revenue when the quarterly
        # income statements are incomplete.
        ttm_revenue=ttm_revenue
        or (fundamentals.metrics.total_revenue if fundamentals.metrics else None),
    )

    # Merge static company metadata (description, industry, …) from the service.
    return CompanyFundamentalsResponse(
        ticker=fundamentals.ticker,
        name=company.name if company else fundamentals.name,
        sector=company.sector if company else fundamentals.sector,
        description=company.description if company else None,
        industry=company.industry if company else fundamentals.industry,
        employees=company.employees if company else None,
        website=company.website if company else None,
        country=company.country if company else None,
        **_stock_identity(normalized, company),
        metrics=fundamentals.metrics,
        quarterly_reports=fundamentals.quarterly_reports,
        price_returns=price_returns,
        ttm_revenue=ttm_revenue,
        ttm_net_income=sum_ttm(fundamentals.quarterly_reports, "net_income"),
        capex=capex,
    )


async def _load_ticker_capex(
    ticker: str,
    *,
    repo: QuoteRepository | None,
    stooq: StooqClient,
    cache: TTLCache,
    ttm_revenue: int | None,
) -> CapexSummary | None:
    """Capex summary for one stock: stored data first, live Yahoo as fallback.

    Unlike the whole-universe ``/capex`` screen, a single ticker is cheap
    enough to fetch on demand, so opening a stock page shows its investment
    figures even before the weekly fundamentals pass has run. Anything fetched
    is persisted, so the next request is served from the database.

    A company Yahoo simply has no cash-flow statement for persists nothing, so
    without help the fetch would repeat on every single page view forever. That
    "there is nothing to find" answer is therefore remembered in the shared
    history cache for ``_CAPEX_MISS_TTL_SECONDS``, and the nightly refresh
    clears that cache — so a statement Yahoo publishes later is still picked up.
    """
    periods: list[CashflowPeriod] = []
    if repo is not None:
        try:
            periods = await repo.get_cashflow(ticker)
        except Exception:
            logger.exception("DB cash-flow lookup failed for %s.", ticker)

    miss_key = f"capex-miss:{ticker}"
    if (
        not periods
        and isinstance(stooq, YahooFinanceClient)
        and cache.get(miss_key) is None
    ):
        try:
            periods = await stooq.get_cashflow_periods(ticker)
            if periods:
                if repo is not None:
                    await repo.upsert_cashflow(ticker, periods)
            else:
                cache.set(miss_key, True, _CAPEX_MISS_TTL_SECONDS)
        except Exception:
            logger.exception("Live cash-flow fetch failed for %s.", ticker)

    if not periods:
        return None
    return summarize_capex(periods, ttm_revenue)


# ── Endpoint: VSA V4 trade simulation (the owner's program) ──────────────────


@router.get(
    "/{ticker}/trade-simulation",
    response_model=TradeSimulationResponse,
    response_model_by_alias=True,
    summary="The owner's VSA program (VSA V4) and its own trade simulator on this stock",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
        status.HTTP_404_NOT_FOUND: {"description": "No price history for this ticker"},
        status.HTTP_502_BAD_GATEWAY: {"description": "Data provider unavailable"},
    },
)
async def get_trade_simulation(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    sides: Annotated[Sides, Query()] = "long",
    commission_bps: Annotated[
        float, Query(alias="commissionBps", ge=0, le=200)
    ] = DEFAULT_COMMISSION_BPS,
    slippage_bps: Annotated[
        float, Query(alias="slippageBps", ge=0, le=200)
    ] = DEFAULT_SLIPPAGE_BPS,
) -> TradeSimulationResponse:
    """Replay the VSA V4 program over this stock's stored history.

    Runs the owner's program (``app/analysis/vsa4``) exactly as it ships —
    its sequence detection and its own simulator: entry at the open after a
    confirmed setup, a structural stop, a target 3x the stop distance, one
    position at a time, 1% of the account at risk per trade. ``sides=long``
    (the default) ignores the program's short setups; ``both`` is the program
    unmodified. Costs default to stock-like 0.20% commission + 0.05% slippage
    per side (the program's own 0.01% defaults are for futures).

    Reads the same ~5-year window the fundamentals card does, so the two share
    one fetch (and its one-off backfill). Deterministic, no external services.
    """
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)
    quotes = await _get_quotes(
        normalized,
        from_date=date.today() - timedelta(days=_RETURNS_HISTORY_DAYS),
        to_date=None,
        cache=cache,
        cache_ttl=settings.history_cache_seconds,
        repo=repo,
        stooq=stooq,
    )
    company = companies.find(normalized)
    result = (
        await asyncio.to_thread(
            build_trade_simulation,
            normalized,
            quotes,
            currency=_stock_identity(normalized, company)["currency"],
            sides=sides,
            commission_bps=commission_bps,
            slippage_bps=slippage_bps,
        )
        if quotes
        else None
    )
    if result is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No price history available for '{normalized}'.",
        )
    return result


# ── Endpoint: Insider transactions (Yahoo Finance + GPW ESPI MAR Art. 19) ────

_INSIDER_MISS_TTL_SECONDS = 24 * 60 * 60
_INSIDER_RETRY_TTL_SECONDS = 5 * 60
_INSIDER_REFRESH_TIMEOUT_SECONDS = 60
_INSIDER_MAX_PENDING_REFRESHES = 16
# Keep tasks alive independently of HTTP requests. Include the cache identity
# so separate application/test lifetimes cannot join one another's work.
_insider_refresh_tasks: dict[tuple[TTLCache, str], asyncio.Task] = {}
# Read the warnings immediately after this serialized client's fetch returns.
# The next ticker cannot reset its mutable diagnostics before that snapshot.
_espi_client = EspiClient(max_concurrent=1)


@router.get(
    "/{ticker}/insider-transactions",
    response_model=InsiderTransactionsResponse,
    response_model_by_alias=True,
    summary="Reported insider purchases and sales for this company",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid ticker"},
    },
)
async def get_insider_transactions(
    ticker: str,
    companies: Annotated[GpwCompanyService, Depends(get_gpw_company_service)],
    stooq: Annotated[StooqClient, Depends(get_stooq_client)],
    cache: Annotated[TTLCache, Depends(get_history_cache)],
    repo: Annotated[QuoteRepository | None, Depends(get_quote_repository)],
    include_all: Annotated[bool, Query(alias="includeAll")] = False,
    from_date: Annotated[date | None, Query(alias="fromDate")] = None,
    refresh: Annotated[bool, Query()] = False,
) -> InsiderTransactionsResponse:
    """Return insider trades, summary statistics, and daily chart markers.

    Data source depends on market:
    - US & UK listings: Yahoo Finance (`yfinance.Ticker.insider_transactions`)
    - GPW (Polish) listings: Official GPW ESPI reports under MAR Art. 19

    By default (`includeAll=false`), only open-market purchases and sales are
    returned; share grants, option exercises, gifts, and share buybacks are
    excluded unless `includeAll=true`.
    """
    if not ticker.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A ticker is required.")

    normalized = _resolve_ticker(ticker, companies)
    company = companies.find(normalized)
    identity = _stock_identity(normalized, company)

    transactions = await _load_ticker_insider_transactions(
        normalized,
        company=company,
        market=identity["market"],
        currency=identity["currency"],
        repo=repo,
        stooq=stooq,
        cache=cache,
        from_date=from_date,
        refresh=refresh,
    )

    warnings = list(cache.get(f"insider-warnings:{normalized}") or [])
    if identity["market"] == GPW_ID:
        warnings.append(
            "Odczyt ESPI obejmuje do 50 ostatnich raportów emitenta i do 15 "
            "powiadomień MAR. Starsze raporty i skany bez tekstu mogą nie być odczytane."
        )

    result = build_insider_response(
        normalized.upper(),
        name=company.name if company else None,
        market=identity["market"],
        currency=identity["currency"],
        transactions=transactions,
        include_all=include_all,
        warnings=warnings,
    )
    return result.model_copy(update={
        "refreshing": (cache, normalized) in _insider_refresh_tasks,
    })


async def stop_insider_refreshes() -> None:
    """Stop request-started refreshes before the shared DB/HTTP clients close."""
    tasks = list(_insider_refresh_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _start_insider_refresh(
    ticker: str, *, company: GpwCompany | None, market: str,
    repo: QuoteRepository | None, stooq: StooqClient, cache: TTLCache,
) -> None:
    key = (cache, ticker)
    if key in _insider_refresh_tasks:
        return
    if len(_insider_refresh_tasks) >= _INSIDER_MAX_PENDING_REFRESHES:
        cache.set(f"insider-warnings:{ticker}", [
            "Odświeżanie transakcji insiderów jest zajęte. Spróbuj ponownie później."
        ], _INSIDER_RETRY_TTL_SECONDS)
        return
    task = asyncio.create_task(
        _refresh_ticker_insider_transactions(
            ticker, company=company, market=market, repo=repo, stooq=stooq, cache=cache,
        ),
        name=f"insider-refresh:{ticker}",
    )
    _insider_refresh_tasks[key] = task

    def finished(done: asyncio.Task) -> None:
        if _insider_refresh_tasks.get(key) is done:
            del _insider_refresh_tasks[key]
        if not done.cancelled() and done.exception() is not None:
            logger.error("Insider refresh task failed for %s.", ticker, exc_info=done.exception())

    task.add_done_callback(finished)


async def _load_ticker_insider_transactions(
    ticker: str,
    *,
    company: GpwCompany | None,
    market: str,
    currency: str,
    repo: QuoteRepository | None,
    stooq: StooqClient,
    cache: TTLCache,
    from_date: date | None = None,
    refresh: bool = False,
) -> list[InsiderTransactionItem]:
    """Return stored transactions immediately; refresh stale data in one task."""
    fallback_key = f"insider-live-fallback:{ticker}"
    # Retain successful live reads even when persistence failed. Otherwise the
    # next includeAll toggle would see an empty DB and a checked-for-24h marker.
    stored: list[InsiderTransactionItem] = cache.get(fallback_key) or []
    data_key = f"insider-data:{ticker}"
    if repo is None:
        stored = cache.get(data_key) or []
    if repo is not None and not stored:
        try:
            stored = await repo.get_insider_transactions(
                ticker,
                from_date=from_date,
                open_market_only=False,
            )
        except Exception:
            logger.exception("DB insider transaction lookup failed for %s.", ticker)

    checked_key = f"insider-checked:{ticker}"
    needs_live_check = refresh or (
        cache.get(checked_key) is None
        and (not stored or not isinstance(repo, InMemoryQuoteRepository))
    )
    if needs_live_check:
        _start_insider_refresh(
            ticker, company=company, market=market, repo=repo, stooq=stooq, cache=cache,
        )

    if from_date is not None:
        stored = [tx for tx in stored if tx.publication_date >= from_date]
    return stored


async def _refresh_ticker_insider_transactions(
    ticker: str, *, company: GpwCompany | None, market: str,
    repo: QuoteRepository | None, stooq: StooqClient, cache: TTLCache,
) -> None:
    fetched: list[InsiderTransactionItem] = []
    fetch_warnings: list[str] = []
    fetch_failed = False
    try:
        # Includes waiting for the shared ESPI slot and persistence, rather
        # than allowing every report/PDF to consume a separate full timeout.
        async with asyncio.timeout(_INSIDER_REFRESH_TIMEOUT_SECONDS):
            if market == GPW_ID:
                fetched = await _espi_client.get_company_insider_transactions(
                    company_name=company.name if (company and company.name) else ticker,
                    ticker=ticker,
                )
                # No await before copying: this client's semaphore serializes
                # the producer and prevents another ticker resetting warnings.
                fetch_warnings = list(_espi_client.warnings)
                fetch_failed = any(
                    warning.startswith(("Nie udało się", "Nie odczytano"))
                    for warning in fetch_warnings
                )
            elif isinstance(stooq, YahooFinanceClient):
                fetched = await stooq.get_insider_transactions(ticker)
            if fetched:
                if repo is None:
                    cache.set(f"insider-data:{ticker}", fetched, _INSIDER_MISS_TTL_SECONDS)
                else:
                    # Publish before persistence so a failed/timed-out write or
                    # delayed DB read cannot hide a successful provider read.
                    cache.set(
                        f"insider-live-fallback:{ticker}", fetched, _INSIDER_MISS_TTL_SECONDS
                    )
                    await repo.upsert_insider_transactions(ticker, fetched)
                    stored = await repo.get_insider_transactions(ticker, open_market_only=False)
                    if stored:
                        cache.set(f"insider-live-fallback:{ticker}", [], _INSIDER_MISS_TTL_SECONDS)
    except Exception:
        logger.exception("Live insider transactions refresh failed for %s.", ticker)
        fetch_failed = True
        fetch_warnings.append(
            "Nie udało się odświeżyć transakcji insiderów. "
            "Pokazano wcześniej zapisane dane, jeśli były dostępne."
        )

    check_ttl = _INSIDER_RETRY_TTL_SECONDS if fetch_failed else _INSIDER_MISS_TTL_SECONDS
    cache.set(f"insider-checked:{ticker}", True, check_ttl)
    cache.set(f"insider-warnings:{ticker}", fetch_warnings, _INSIDER_MISS_TTL_SECONDS)

