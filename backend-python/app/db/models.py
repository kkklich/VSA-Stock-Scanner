"""SQLAlchemy ORM models for persistent storage.

Tables:
  * ``companies``                  — static company metadata (ticker, name, sector)
  * ``daily_quotes``               — one row per (ticker, date) OHLCV bar
  * ``company_fundamentals``       — financial ratios snapshot (market cap, PE, EPS …)
  * ``company_quarterly_financials`` — quarterly income-statement history
  * ``company_cashflow``            — capex / operating cash flow per reported
                                     period (feeds the capex screen)
  * ``financial_observations``     — append-only financial fetch payloads and
                                     actual acquisition timestamps
  * ``long_term_snapshots``        — append-only ranking revisions with full
                                     inputs and comparison cohorts
  * ``rating_snapshots``           — one VSA rating per (ticker, date), written by
                                     the refresh pipeline so the rating's evolution
                                     over time can be charted
  * ``action_logs``                — audit trail: one row per API call and per
                                     background job (what was done, when, how it
                                     ended)
  * ``users``                      — registered visitors (e-mail + bcrypt password
                                     hash) for the optional sign-in

Per-request VSA signals are still computed on-the-fly from the raw OHLCV bars
(and cached in-process); only the daily rating snapshot is persisted.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class InstitutionalManagerRow(Base):
    """SEC filings and fetch status retained across application restarts."""

    __tablename__ = "institutional_managers"

    cik: Mapped[str] = mapped_column(String(10), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class PortfolioRow(Base):
    """Private trade ledger, atomically updated under an owner lock and version check."""

    __tablename__ = "portfolios"
    __table_args__ = (
        Index("uq_portfolios_user_broker_account_id", "user_id", "broker_account_id", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    broker: Mapped[str] = mapped_column(String(80), nullable=False)
    broker_account_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    broker_account_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    transactions: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list)
    cost_method: Mapped[str] = mapped_column(String(20), nullable=False, default="fifo")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JournalEntryRow(Base):
    """Immutable observation evidence plus a separately editable outcome."""

    __tablename__ = "journal_entries"
    __table_args__ = (Index("ix_journal_owner_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    confirmation: Mapped[str] = mapped_column(Text, nullable=False)
    invalidation: Mapped[str] = mapped_column(Text, nullable=False)
    observation_date: Mapped[date] = mapped_column(Date, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="observing")
    review: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WatchlistRow(Base):
    """Private named lists; tickers retain their exchange suffixes."""

    __tablename__ = "watchlists"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_watchlist_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    tickers: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)


class FilterPresetRow(Base):
    """A saved Filters screen. Browser-generated ids are unique within an account."""

    __tablename__ = "filter_presets"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    filters: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CustomCompanyRow(Base):
    """User-added listings supplementing the shipped market catalogues."""

    __tablename__ = "custom_companies"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)


class CompanyRow(Base):
    """One tracked GPW company."""

    __tablename__ = "companies"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    sector: Mapped[str | None] = mapped_column(String(100), nullable=True)


class DailyQuoteRow(Base):
    """One end-of-day OHLCV bar for a (ticker, date) pair.

    The composite UNIQUE constraint on (ticker, date) is the natural key;
    the surrogate ``id`` is kept for ORM convenience (e.g. bulk operations).
    """

    __tablename__ = "daily_quotes"
    __table_args__ = (UniqueConstraint("ticker", "date", name="uq_daily_quote"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CompanyFundamentalsRow(Base):
    """Latest financial metrics snapshot for a company (one row per ticker).

    Refreshed during the daily ingest; values reflect the most recent
    close and the last published financial statement.
    """

    __tablename__ = "company_fundamentals"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    market_cap: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    pe_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    forward_pe: Mapped[float | None] = mapped_column(Float, nullable=True)
    eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    dividend_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_revenue: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    net_income: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    shares_outstanding: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The currency revenue / net income / EPS are reported in (Yahoo
    # ``financialCurrency``), added 2026-09-17 for the non-GPW markets. Also a
    # COLUMN on an existing table — see _ADDED_COLUMNS in app/main.py.
    financial_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Profitability ratios stored as fractions (0.184 = 18.4%), added
    # 2026-07-21. These are COLUMNS on an existing table, so unlike a new
    # table they do not appear via create_all — run `alembic upgrade head`.
    return_on_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    return_on_assets: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The company's report calendar from Yahoo (last report on or before the
    # fetch day, next one after it), added 2026-09-26 for the volume-surge
    # "report" flag — alembic 008 and _ADDED_COLUMNS in app/main.py. A fetch
    # that returns no date keeps the stored one (see upsert_fundamentals).
    last_report_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_report_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    fundamental_details: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class RatingSnapshotRow(Base):
    """One VSA rating snapshot for a (ticker, date) pair.

    Written by the refresh pipeline (nightly job or the manual Refresh button)
    using the DEFAULT engine settings, so the stored history is comparable
    across days regardless of the user's current Scanner configuration.
    """

    __tablename__ = "rating_snapshots"
    __table_args__ = (UniqueConstraint("ticker", "date", name="uq_rating_snapshot"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    # VSA rating 0–100 (default engine settings).
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    # Verdict badge derived from the most recent signal, e.g. "Strong Buy".
    verdict: Mapped[str] = mapped_column(String(20), nullable=False)
    # Closing price on that day, for plotting rating vs price together.
    close: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)


class FinancialObservationRow(Base):
    """Append-only evidence of what a fetch actually returned when received.

    ``observed_at`` is acquisition time, never the statement period end or an
    inferred publication date. Restatements and repeated fetches remain distinct.
    """

    __tablename__ = "financial_observations"
    __table_args__ = (
        Index("ix_financial_observation_history", "ticker", "observed_at", "id"),
        Index("ix_financial_observation_kinds", "ticker", "kind"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class LongTermSnapshotRow(Base):
    """Immutable ranking revisions, including their full inputs and cohort."""

    __tablename__ = "long_term_snapshots"
    __table_args__ = (
        Index("ix_long_term_snapshot_history", "ticker", "recorded_at", "id"),
        Index("ix_long_term_snapshot_market", "market"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    market: Mapped[str] = mapped_column(String(20), nullable=False)
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model_version: Mapped[str] = mapped_column(String(80), nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    quality: Mapped[float | None] = mapped_column(Float, nullable=True)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    momentum: Mapped[float | None] = mapped_column(Float, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class CompanyCashflowRow(Base):
    """One reported period of cash-flow data per ticker (capex + cash flow).

    Populated during the daily ingest's fundamentals pass from Yahoo Finance
    (``cashflow`` = annual, ``quarterly_cashflow`` = quarterly). Both period
    types live in one table, distinguished by ``period_type``, because a
    company reports the same calendar date in both frames (Q4 end == year end).

    ``capex`` is stored as a POSITIVE "money spent" figure; Yahoo reports it as
    a negative cash outflow. ``currency`` is the statement's reporting currency
    — not always PLN, so it must never be assumed.
    """

    __tablename__ = "company_cashflow"
    __table_args__ = (
        UniqueConstraint("ticker", "period_end", "period_type", name="uq_cashflow"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    period_type: Mapped[str] = mapped_column(String(10), nullable=False)
    capex: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    operating_cash_flow: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    free_cash_flow: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)


class CompanyQuarterlyRow(Base):
    """One quarter of income-statement data (revenue + net income) per ticker.

    Populated during the daily ingest from Yahoo Finance
    ``quarterly_income_stmt``.  At most 8 quarters are kept per ticker.
    """

    __tablename__ = "company_quarterly_financials"
    __table_args__ = (UniqueConstraint("ticker", "period_end", name="uq_quarterly"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    total_revenue: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    net_income: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    operating_income: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    eps: Mapped[float | None] = mapped_column(Float, nullable=True)


class ActionLogRow(Base):
    """One recorded action — an API call or a background job.

    Written by ``app/services/action_log.py`` (batched, off the request path).
    Rows older than ``STOCKPILOT_ACTION_LOG_RETENTION_DAYS`` are deleted by the
    log's own periodic prune, so the table cannot grow without bound.

    Deliberately denormalised and index-light: this table is written on every
    single request, so each extra index is a cost paid ~thousands of times a
    day to speed up an admin screen opened occasionally. ``started_at`` (the
    default ordering and the retention prune's predicate) and ``action`` (the
    natural grouping) are the two that earn their place.
    """

    __tablename__ = "action_logs"
    __table_args__ = (
        Index("ix_action_logs_started_at", "started_at"),
        Index("ix_action_logs_action", "action"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # When the action STARTED, in UTC. Stored timezone-aware so the Warsaw
    # local time in the JSON-lines file and this column can never drift apart.
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Correlates a row with the X-Request-Id header the caller received, and a
    # job with the request that started it.
    request_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # "request" (an HTTP call) or "job" (refresh, ingest, scheduler).
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # The route template ("/api/stocks/{ticker}/signals") or the job name.
    action: Mapped[str] = mapped_column(String(200), nullable=False)
    # ok | client_error | server_error | started | finished | failed | skipped.
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    method: Mapped[str | None] = mapped_column(String(10), nullable=True)
    path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Sanitised: the `settings` blob is hashed and credential-like names masked.
    query: Mapped[str | None] = mapped_column(Text, nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Job counters and error text. JSON so a new job can add its own numbers
    # without a migration.
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class UserRow(Base):
    """One registered visitor.

    Accounts are optional on this site: every page can still be read signed
    out. Only the bcrypt hash of the password is stored — never the password —
    and ``token_version`` is bumped whenever the password changes, which
    invalidates every login token issued before that moment without the server
    having to remember the tokens themselves.

    ``email`` is stored lower-cased (see ``normalize_email``) and is the
    natural key; the surrogate ``id`` is what the tokens carry, so a future
    "change your e-mail address" feature cannot orphan anyone's session.
    """

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_user_email"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    # "user" or "admin". See is_admin_email() — set from STOCKPILOT_ADMIN_EMAILS
    # at registration, never by the visitor.
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    # False disables sign-in without deleting the row (and the audit trail).
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # True once the address has been confirmed. Always False today: this app
    # sends no e-mail yet (agent/ROADMAP.md #30). The column exists so turning
    # verification on later needs no migration.
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class InsiderTransactionRow(Base):
    """One reported trade in a company's shares by an insider (manager/director).

    Populated from Yahoo Finance (US/UK) or GPW ESPI current reports under
    MAR art. 19 (GPW).

    Publication date is when the market was informed about the trade — the date
    the chart marker and any signal logic sits on (to avoid lookahead bias).
    """

    __tablename__ = "insider_transactions"
    __table_args__ = (
        Index("ix_insider_transactions_ticker", "ticker"),
        Index("ix_insider_transactions_publication_date", "publication_date"),
        Index("ix_insider_transactions_ticker_pubdate", "ticker", "publication_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    market: Mapped[str] = mapped_column(String(10), nullable=False)
    trade_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    publication_date: Mapped[date] = mapped_column(Date, nullable=False)
    insider_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # "buy" | "sell" | "grant" | "option" | "gift" | "buyback" | "other"
    transaction_type: Mapped[str] = mapped_column(String(20), nullable=False)
    # True for open-market purchases and sales; False for awards, options, gifts
    is_open_market: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    shares: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    value: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

