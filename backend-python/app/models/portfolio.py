"""Validated account portfolio commands; monetary values remain decimal strings."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.markets import normalize_ticker

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
BrokerAccountId = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, pattern=r"^[0-9]{1,32}$")
]
Amount = Annotated[
    Decimal,
    Field(gt=0, le=Decimal("1000000000000"), max_digits=24, decimal_places=8, allow_inf_nan=False),
]
CostMethod = Literal["fifo", "moving_average"]


class StockCurrencyHolding(BaseModel):
    currency: str
    quantity: float
    cost: float
    realizedPnl: float


class StockTrade(BaseModel):
    id: str
    date: date
    executedAt: str | None = None
    side: Literal["buy", "sell"]
    currency: str
    quantity: str
    price: str
    fees: str
    remainingQuantity: float | None = None
    costBasis: float | None = None
    realizedCostBasis: float | None = None
    realizedPnl: float | None = None


class StockWalletHolding(BaseModel):
    id: str
    name: str
    quantity: float
    positions: list[StockCurrencyHolding]
    trades: list[StockTrade]
    reconciled: bool


class StockHoldings(BaseModel):
    quantity: float
    wallets: list[StockWalletHolding]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PortfolioDetails(Command):
    name: Name
    broker: Name
    broker_account_id: BrokerAccountId | None = Field(default=None, alias="brokerAccountId")

    @field_validator("broker_account_id")
    @classmethod
    def validate_broker_account(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and info.data.get("broker", "").casefold() != "xtb":
            raise ValueError("An XTB account ID requires XTB as the broker")
        return value


class CreatePortfolio(PortfolioDetails):
    id: UUID
    cost_method: CostMethod = Field(default="fifo", alias="costMethod")


class UpdatePortfolio(PortfolioDetails):
    version: int = Field(ge=1)
    cost_method: CostMethod = Field(alias="costMethod")


class TransactionDetails(Command):
    ticker: str
    date: date
    side: Literal["buy", "sell"]
    quantity: Amount
    price: Amount
    fees: Decimal = Field(
        default=Decimal(0),
        ge=0,
        le=Decimal("1000000000000"),
        max_digits=24,
        decimal_places=8,
        allow_inf_nan=False,
    )
    currency: Literal["PLN", "USD", "EUR", "GBP", "GBp"]

    @field_validator("ticker")
    @classmethod
    def ticker_valid(cls, value):
        ticker = normalize_ticker(value)
        if ticker is None:
            raise ValueError("Invalid ticker")
        return ticker

    @field_validator("date")
    @classmethod
    def date_valid(cls, value):
        # The account UI records completed transactions in Warsaw calendar time.
        from datetime import datetime
        from zoneinfo import ZoneInfo

        if value > datetime.now(ZoneInfo("Europe/Warsaw")).date():
            raise ValueError("Future transactions are not supported")
        return value


class AddTransaction(TransactionDetails):
    id: UUID
    version: int = Field(ge=1)


class ImportTransaction(TransactionDetails):
    order_id: Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9]{1,64}$")] = Field(
        alias="orderId"
    )
    execution_id: (
        Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9_-]{1,80}$")] | None
    ) = Field(default=None, alias="executionId")
    executed_at: datetime | None = Field(default=None, alias="executedAt")
    # An absent commission requires review; zero must be supplied explicitly.
    fees: Decimal = Field(
        ge=0,
        le=Decimal("1000000000000"),
        max_digits=24,
        decimal_places=8,
        allow_inf_nan=False,
    )

    @field_validator("executed_at", mode="before")
    @classmethod
    def execution_timestamp_valid(cls, value):
        if value is not None and (
            not isinstance(value, str)
            or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?"
                r"(?:Z|[+-]\d{2}:\d{2})?",
                value,
            )
        ):
            raise ValueError("executedAt must be an ISO timestamp with hours and minutes")
        return value

    @model_validator(mode="after")
    def execution_date_matches(self):
        from zoneinfo import ZoneInfo

        if self.executed_at is not None:
            local = self.executed_at
            if local.tzinfo is not None:
                try:
                    local = local.astimezone(ZoneInfo("Europe/Warsaw"))
                except OverflowError as error:
                    raise ValueError("executedAt is outside the supported date range") from error
            if local.date() != self.date:
                raise ValueError("executedAt must match the transaction date in Europe/Warsaw")
        return self


class ImportTransactions(Command):
    status: Literal["ready"]
    broker_account_id: BrokerAccountId = Field(alias="brokerAccountId")
    report_date: date = Field(alias="reportDate")
    transactions: list[ImportTransaction] = Field(min_length=1, max_length=1000)


class ImportTransactionBatch(
    RootModel[Annotated[list[ImportTransactions], Field(min_length=1, max_length=100)]]
):
    @model_validator(mode="after")
    def transaction_limit(self):
        if sum(len(report.transactions) for report in self.root) > 1000:
            raise ValueError("A request can contain at most 1000 transactions")
        return self
