"""Bounded, throttled EDGAR downloads and exact CUSIP-to-US-symbol mapping."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, date, datetime, time
from decimal import Decimal
from time import monotonic
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from defusedxml.ElementTree import fromstring

NY = ZoneInfo("America/New_York")
ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")
SAFE_FILE = re.compile(r"[A-Za-z0-9_.-]+")
MAX_BYTES = 20 * 1024 * 1024


def text(root, name: str, default: str = "") -> str:
    return next(
        ((node.text or "").strip() for node in root.iter()
         if node.tag.rsplit("}", 1)[-1] == name), default
    )


def integer(value: str) -> int:
    number = Decimal(value.replace(",", ""))
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        raise ValueError("Invalid 13F quantity/value")
    return int(number)


def parse_information_table(content: bytes, multiplier: int = 1) -> dict[str, dict]:
    root = fromstring(content, forbid_dtd=True)
    if root.tag.rsplit("}", 1)[-1] != "informationTable":
        raise ValueError("Not a 13F information table")
    holdings: dict[str, dict] = {}
    for row in root:
        if row.tag.rsplit("}", 1)[-1] != "infoTable":
            continue
        # Options, debt principal and warrants are not ordinary share holdings.
        if text(row, "putCall") or text(row, "sshPrnamtType").upper() != "SH":
            continue
        if "WARRANT" in text(row, "titleOfClass").upper():
            continue
        cusip = text(row, "cusip").upper()
        if not re.fullmatch(r"[0-9A-Z*@#]{9}", cusip):
            raise ValueError("Invalid CUSIP in information table")
        item = holdings.setdefault(cusip, {
            "cusip": cusip, "issuer": text(row, "nameOfIssuer"), "shares": 0, "value": 0,
        })
        item["shares"] += integer(text(row, "sshPrnamt"))
        item["value"] += integer(text(row, "value")) * multiplier
    return holdings


def filing_rows(columns: dict, cutoff: date) -> list[dict]:
    rows = []
    for index, form in enumerate(columns.get("form", [])):
        if form not in {"13F-HR", "13F-HR/A"}:
            continue
        def field(name, i=index):
            values = columns.get(name, [])
            return values[i] if i < len(values) else ""
        report = field("reportDate")
        if not report or date.fromisoformat(report) < cutoff:
            continue
        accession = field("accessionNumber")
        if not ACCESSION.fullmatch(accession):
            raise ValueError("Invalid SEC accession")
        published = field("filingDate")
        accepted = field("acceptanceDateTime")
        # Without a known acceptance time, conservatively use end of filing day.
        stamp = datetime.fromisoformat(accepted.replace("Z", "+00:00")) if accepted else (
            datetime.combine(date.fromisoformat(published), time.max, NY)
        )
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=NY)
        rows.append({
            "accession": accession, "reportDate": report, "publicationDate": published,
            "acceptedAt": stamp.astimezone(UTC).isoformat(), "form": form,
            "primaryDocument": field("primaryDocument"),
        })
    return rows


class Sec13FClient:
    def __init__(self, http: httpx.AsyncClient, user_agent: str):
        self.http = http
        self.user_agent = user_agent
        self._last_sec = 0.0
        self._last_figi = 0.0

    async def request(self, url: str, *, jobs: list[dict] | None = None):
        # Sequential background work: at most 4 SEC requests/s and 20 FIGI/min.
        is_figi = jobs is not None
        last = self._last_figi if is_figi else self._last_sec
        interval = 3.1 if is_figi else 0.26
        await asyncio.sleep(max(0, interval - (monotonic() - last)))
        if is_figi:
            self._last_figi = monotonic()
        else:
            self._last_sec = monotonic()
        async with self.http.stream(
            "POST" if is_figi else "GET", url,
            headers={"User-Agent": self.user_agent}, json=jobs,
        ) as response:
            response.raise_for_status()
            parts = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("SEC/FIGI response exceeds size limit")
                parts.append(chunk)
            return b"".join(parts)

    async def submissions(self, cik: str, cutoff: date) -> tuple[str, list[dict]]:
        payload = json.loads(await self.request(f"https://data.sec.gov/submissions/CIK{cik}.json"))
        rows = filing_rows(payload["filings"]["recent"], cutoff)
        archives = payload["filings"].get("files", [])
        relevant = [item for item in archives if item.get("filingTo", "") >= cutoff.isoformat()]
        if len(relevant) > 10:
            raise ValueError("Too many SEC submission archives")
        for item in relevant:
            name = item["name"]
            if not re.fullmatch(r"CIK\d{10}-submissions-\d+\.json", name):
                raise ValueError("Invalid SEC archive name")
            archived = json.loads(await self.request(f"https://data.sec.gov/submissions/{name}"))
            rows.extend(filing_rows(archived, cutoff))
        unique = {row["accession"]: row for row in rows}
        if len(unique) > 100:
            raise ValueError("Too many 13F filings in requested history")
        return payload["name"], sorted(unique.values(), key=lambda row: row["acceptedAt"])

    async def filing(self, cik: str, meta: dict) -> dict:
        accession = meta["accession"]
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
        primary = meta["primaryDocument"]
        match = re.fullmatch(r"(?:xslForm13F_X\d+/)?([A-Za-z0-9_.-]+\.xml)", primary)
        if match is None:
            raise ValueError("Expected an XML 13F cover page")
        primary = match[1]
        cover = fromstring(await self.request(f"{base}/{quote(primary)}"), forbid_dtd=True)
        report_date = text(cover, "reportCalendarOrQuarter")
        if re.fullmatch(r"\d{2}-\d{2}-\d{4}", report_date):
            report_date = datetime.strptime(report_date, "%m-%d-%Y").date().isoformat()
        if report_date != meta["reportDate"]:
            raise ValueError("13F report dates disagree")
        amendment = meta["form"] == "13F-HR/A"
        amendment_type = text(cover, "amendmentType").upper()
        if amendment and amendment_type not in {"RESTATEMENT", "NEW HOLDINGS"}:
            raise ValueError("Unknown 13F amendment type")
        directory = json.loads(await self.request(f"{base}/index.json"))
        files = [item["name"] for item in directory["directory"]["item"]
                 if item["name"].lower().endswith(".xml") and item["name"] != primary]
        if len(files) > 12:
            raise ValueError("Too many attachments in 13F")
        holdings: dict[str, dict] = {}
        found = False
        entry_count = 0
        expected_count = integer(text(cover, "tableEntryTotal"))
        multiplier = 1000 if meta["publicationDate"] < "2023-01-03" else 1
        for name in files:
            if not SAFE_FILE.fullmatch(name):
                raise ValueError("Invalid SEC attachment name")
            content = await self.request(f"{base}/{quote(name)}")
            root = fromstring(content, forbid_dtd=True)
            if root.tag.rsplit("}", 1)[-1] != "informationTable":
                continue
            found = True
            entry_count += sum(row.tag.rsplit("}", 1)[-1] == "infoTable" for row in root)
            for cusip, item in parse_information_table(content, multiplier).items():
                existing = holdings.setdefault(cusip, {**item, "shares": 0, "value": 0})
                existing["shares"] += item["shares"]
                existing["value"] += item["value"]
        if not found and expected_count != 0:
            raise ValueError("13F information table missing")
        if entry_count != expected_count:
            raise ValueError("13F information table entry count disagrees with cover page")
        return {
            **meta, "holdings": holdings, "amendment": amendment,
            "amendmentType": amendment_type,
            "confidential": text(cover, "isConfidentialOmitted").lower() in {"true", "1"},
            "sourceUrl": f"{base}/{accession}-index.html",
        }

    async def map_cusips(self, cusips: list[str], known: dict) -> dict:
        result = dict(known)
        for offset in range(0, len(cusips), 10):
            batch = cusips[offset:offset + 10]
            jobs = [{"idType": "ID_CUSIP", "idValue": cusip, "exchCode": "US",
                     "marketSecDes": "Equity", "includeUnlistedEquities": True} for cusip in batch]
            payload = json.loads(await self.request(
                "https://api.openfigi.com/v3/mapping", jobs=jobs,
            ))
            if not isinstance(payload, list) or len(payload) != len(batch):
                raise ValueError("Invalid OpenFIGI response")
            for cusip, answer in zip(batch, payload, strict=True):
                if "error" in answer:
                    raise ValueError("OpenFIGI identifier lookup failed")
                symbols = set()
                for item in answer.get("data", []):
                    symbol = item.get("ticker", "") or ""
                    if (item.get("exchCode") == "US" and item.get("marketSector") == "Equity"
                            and re.fullmatch(r"[A-Z0-9]+(?:[./ ][A-Z])?", symbol)):
                        symbols.add(symbol.replace("/", "-").replace(".", "-").replace(" ", "-"))
                # Ambiguous identifiers stay unmapped; never join by issuer-name guesses.
                if len(symbols) == 1:
                    result[cusip] = next(iter(symbols)).lower() + ".us"
        return result
