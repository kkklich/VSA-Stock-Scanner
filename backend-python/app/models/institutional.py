"""Public institutional holdings; changes are disclosures, never trade records."""

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class PublicModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class InstitutionalHolding(PublicModel):
    manager: str
    cik: str
    accession: str
    report_date: str
    publication_date: str
    accepted_at: str
    source_url: str
    cusip: str
    shares: int | None
    value: int | None
    previous_shares: int | None = None
    change_shares: int | None = None
    change_percent: float | None = None
    status: str
    amendment: bool = False
    confidential: bool = False


class InstitutionalManager(PublicModel):
    cik: str
    name: str
    updated_at: str | None = None
    warnings: list[str] = Field(default_factory=list)


class InstitutionalResponse(PublicModel):
    ticker: str
    supported: bool = True
    enabled: bool = True
    refreshing: bool = False
    managers: list[InstitutionalManager] = Field(default_factory=list)
    holdings: list[InstitutionalHolding] = Field(default_factory=list)
