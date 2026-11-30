"""Cached 13F disclosures with point-in-time quarterly comparisons."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta

import httpx

from app.config import settings
from app.db.institutional_repository import InstitutionalRepository
from app.models.institutional import (
    InstitutionalHolding,
    InstitutionalManager,
    InstitutionalResponse,
)
from app.services.sec_13f_client import Sec13FClient

logger = logging.getLogger(__name__)
REFRESH_SECONDS = 6 * 3600
HISTORY_DAYS = 3 * 366


def manager_ciks() -> list[str]:
    values = settings.institutional_manager_ciks.split(",")
    if len(values) > 10 or any(not v.strip().isdigit() or len(v.strip()) > 10 for v in values):
        raise ValueError("13F manager list must contain 1-10 numeric SEC CIKs")
    return list(dict.fromkeys(f"{int(value.strip()):010d}" for value in values))


def previous_quarter(report: str) -> str:
    day = date.fromisoformat(report)
    start = date(day.year, ((day.month - 1) // 3) * 3 + 1, 1)
    return (start - timedelta(days=1)).isoformat()


def holding_events(cik: str, state: dict, ticker: str) -> list[InstitutionalHolding]:
    """Replay disclosures in acceptance order; future amendments never leak backwards."""
    mappings = state.get("mappings", {})
    quarters: dict[str, dict] = {}
    events = []
    for filing in sorted(state.get("filings", []), key=lambda row: row["acceptedAt"]):
        report = filing["reportDate"]
        current = filing["holdings"]
        if filing["amendmentType"] == "NEW HOLDINGS":
            base = quarters.get(report)
            if base is None:
                # An additive amendment alone cannot describe the whole portfolio.
                continue
            combined = {cusip: dict(item) for cusip, item in base["holdings"].items()}
            for cusip, item in current.items():
                aggregate = combined.setdefault(cusip, {**item, "shares": 0, "value": 0})
                aggregate["shares"] += item["shares"]
                aggregate["value"] += item["value"]
            current = combined
        confidential = filing["confidential"] or bool(
            filing["amendmentType"] == "NEW HOLDINGS" and quarters[report]["confidential"]
        )
        quarters[report] = {"holdings": current, "confidential": confidential}
        previous = quarters.get(previous_quarter(report))
        before = previous["holdings"] if previous else {}
        for cusip in sorted(current.keys() | before.keys()):
            if mappings.get(cusip) != ticker:
                continue
            now = current.get(cusip)
            prior = before.get(cusip)
            shares = now["shares"] if now else 0
            # Missing positions can be confidential or below reporting thresholds.
            # Therefore absence is never labelled a confirmed exit or a zero holding.
            old = prior["shares"] if prior else None
            change = shares - old if old is not None and now else None
            if now is None:
                status = "not_reported"
            elif previous is None:
                status = "reported"
            elif prior is None:
                status = "newly_reported"
            elif change == 0:
                status = "unchanged"
            elif change > 0:
                status = "increased"
            else:
                status = "reduced"
            events.append(InstitutionalHolding(
                manager=state["name"], cik=cik, accession=filing["accession"],
                report_date=report, publication_date=filing["publicationDate"],
                accepted_at=filing["acceptedAt"], source_url=filing["sourceUrl"], cusip=cusip,
                shares=shares if now else None, value=now["value"] if now else None,
                previous_shares=old, change_shares=change,
                change_percent=round(change / old * 100, 2) if change is not None and old else None,
                status=status, amendment=filing["amendment"],
                confidential=confidential or bool(previous and previous["confidential"]),
            ))
    return events


class InstitutionalService:
    def __init__(self, repository: InstitutionalRepository | None = None):
        self.repository = repository or InstitutionalRepository()
        self._refresh_task: asyncio.Task | None = None
        self._periodic_task: asyncio.Task | None = None

    def start(self) -> None:
        if not settings.institutional_enabled or self._periodic_task is not None:
            return
        self._periodic_task = asyncio.create_task(self._periodic(), name="13f_periodic")

    async def _periodic(self) -> None:
        while True:
            await self.ensure_refresh()
            await asyncio.sleep(REFRESH_SECONDS)

    async def ensure_refresh(self) -> None:
        if not settings.institutional_enabled or self._refresh_task is not None:
            return
        now = datetime.now(UTC)
        try:
            states = [await self.repository.load(cik) for cik in manager_ciks()]
            due = any(
                not state.get("attemptedAt") or (
                    now - datetime.fromisoformat(state["attemptedAt"])
                ).total_seconds() >= (3600 if state.get("error") else REFRESH_SECONDS)
                for state in states
            )
        except Exception:
            logger.exception("Unable to read stored 13F status")
            return
        if due and self._refresh_task is None:
            self._refresh_task = asyncio.create_task(self._refresh(), name="13f_refresh")

    async def _refresh(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
                client = Sec13FClient(http, settings.sec_user_agent)
                for cik in manager_ciks():
                    await self.refresh_manager(cik, client)
        except Exception:
            logger.exception("13F refresh failed")
        finally:
            self._refresh_task = None

    async def refresh_manager(self, cik: str, client: Sec13FClient) -> None:
        state = await self.repository.load(cik)
        attempted = datetime.now(UTC).isoformat()
        try:
            cutoff = date.today() - timedelta(days=HISTORY_DAYS)
            name, metadata = await client.submissions(cik, cutoff)
            cached = {row["accession"]: row for row in state.get("filings", [])}
            filings = []
            for meta in metadata:
                filings.append(cached.get(meta["accession"]) or await client.filing(cik, meta))
            cusips = sorted({cusip for filing in filings for cusip in filing["holdings"]})
            mappings = state.get("mappings", {})
            mappings = await client.map_cusips([c for c in cusips if c not in mappings], mappings)
            warnings = []
            if any(c not in mappings for c in cusips):
                warnings.append("unmapped")
            if not filings:
                warnings.append("no_filings")
            covered = set()
            for filing in filings:
                if (filing["amendmentType"] == "NEW HOLDINGS"
                        and filing["reportDate"] not in covered):
                    warnings.append("amendment_without_base")
                    continue
                covered.add(filing["reportDate"])
            # Save only a complete manager refresh. Failures keep the last good history.
            state = {"name": name, "filings": filings, "mappings": mappings,
                     "updatedAt": datetime.now(UTC).isoformat(),
                     "warnings": list(dict.fromkeys(warnings))}
            logger.info("13F refresh completed: %s (%s), %d filings", name, cik, len(filings))
        except Exception:
            logger.warning("13F refresh failed for manager %s; retaining stored filings", cik,
                           exc_info=True)
            state = {**state, "error": "fetch_failed"}
        state["attemptedAt"] = attempted
        await self.repository.save(cik, state)

    async def response(self, ticker: str) -> InstitutionalResponse:
        response = InstitutionalResponse(ticker=ticker, enabled=settings.institutional_enabled)
        if not settings.institutional_enabled:
            return response
        await self.ensure_refresh()
        response.refreshing = self._refresh_task is not None
        for cik in manager_ciks():
            state = await self.repository.load(cik)
            name = state.get("name") or {
                "0001067983": "Berkshire Hathaway", "0001336528": "Pershing Square",
            }.get(cik, f"CIK {int(cik)}")
            warnings = list(state.get("warnings", []))
            if state.get("error"):
                warnings.append(state["error"])
            response.managers.append(InstitutionalManager(
                cik=cik, name=name, updated_at=state.get("updatedAt"), warnings=warnings,
            ))
            response.holdings.extend(holding_events(cik, state, ticker))
        response.holdings.sort(key=lambda row: row.accepted_at, reverse=True)
        return response

    async def stop(self) -> None:
        tasks = [task for task in (self._periodic_task, self._refresh_task) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._periodic_task = self._refresh_task = None
