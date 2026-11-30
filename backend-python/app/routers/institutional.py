"""Stock-page reads never await SEC or OpenFIGI network requests."""

from fastapi import APIRouter, HTTPException

from app.config import settings
from app.dependencies import get_quote_repository, gpw_company_service
from app.markets import BITCOIN_TICKER, market_of, normalize_ticker
from app.models.institutional import InstitutionalResponse
from app.services.institutional_service import InstitutionalService

router = APIRouter(prefix="/api/stocks", tags=["Institutional holdings"])
service = InstitutionalService()


@router.get("/{ticker}/institutional-holdings", response_model=InstitutionalResponse)
async def institutional_holdings(ticker: str) -> InstitutionalResponse:
    canonical = normalize_ticker(ticker)
    if canonical is None or gpw_company_service.find(canonical) is None:
        raise HTTPException(404, "Unknown ticker")
    if market_of(canonical).id != "us" or canonical == BITCOIN_TICKER:
        return InstitutionalResponse(ticker=canonical, supported=False)
    if settings.db_enabled and get_quote_repository() is None:
        raise HTTPException(503, "Database is starting up")
    return await service.response(canonical)
