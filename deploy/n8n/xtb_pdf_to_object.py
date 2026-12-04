"""Paste into a native Python Code node in Run Once for Each Item mode.

Append: return {"json": transform_item(_item["json"])}
Input comes from Extract From File, with pdfBase64 as its destination field.
The Python runner supplies STOCKPILOT_XTB_STATEMENT_PASSWORD through its environment.
"""

import base64
import os
import re
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from uuid import NAMESPACE_URL, uuid5

from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 40
MAX_ORDERS = 1000

# Zero commission confirmed by the user for these orders in this report only.
# A commission printed in the PDF, or supplied explicitly, takes precedence.
CONFIRMED_SUMMARY_FEES = {
    ("51412920", "2026-12-01", "2977963993"): "0",
    ("51412920", "2026-12-01", "2978117909"): "0",
}

# Execution times verified against the full DailyStatement supplied by the user.
# Short summaries without a time column cannot supply times for other reports.
CONFIRMED_SUMMARY_TIMES = {
    ("51412920", "2026-12-01", "2977963993"): "12:36:46",
    ("51412920", "2026-12-01", "2978117909"): "13:14:10",
}


def plain(value):
    value = value.replace("ł", "l").replace("Ł", "L")
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()


def polish_datetime(value):
    if not re.fullmatch(r"\d{2}\.\d{2}\.\d{4}(?: \d{2}:\d{2}(?::\d{2})?)?", value):
        raise ValueError("A report date or execution time could not be read reliably.")
    date_text, separator, time_text = value.partition(" ")
    day, month, year = date_text.split(".")
    iso_value = f"{year}-{month}-{day}"
    if separator:
        iso_value += "T" + time_text
    return datetime.fromisoformat(iso_value)


def number(value, *, positive=False, absolute=False):
    cleaned = re.sub(r"\s+", "", value).replace("\u2212", "-")
    if not re.fullmatch(r"[+-]?\d+(?:[,.]\d+)?", cleaned):
        raise ValueError("A numeric cell could not be read reliably.")
    result = Decimal(cleaned.replace(",", "."))
    if absolute:
        result = abs(result)
    if result < 0 or (positive and result == 0):
        raise ValueError("A transaction contains an invalid quantity, price or fee.")
    if result > Decimal("1000000000000") or result.as_tuple().exponent < -8:
        raise ValueError("A transaction exceeds the portfolio API's numeric limits.")
    return result


def header_columns(line):
    labels = {
        re.sub(r"\s+", " ", plain(part.group().strip())): part.start()
        for part in re.finditer(r"\S(?:.*?\S)?(?=\s{2,}|$)", line)
    }
    if "symbol, ktorego" in labels:
        labels["symbol"] = labels["symbol, ktorego"]
    required = {
        "symbol": ("symbol", "nazwa"),
        "quantity": ("wolumen", "data i czas"),
        "time": ("data i czas", "zlecenie"),
        "price": ("cena", "cena calkowita"),
        "asset": ("klasa aktywow", "waluta"),
        "currency": ("waluta", "kurs"),
        "fx": ("koszty", "prowizja"),
        "fees": ("prowizja", "laczne koszty"),
    }
    missing = sorted({label for pair in required.values() for label in pair} - labels.keys())
    if missing:
        raise ValueError("Unrecognized transaction columns: " + ", ".join(missing))
    columns = {key: slice(labels[start], labels[end]) for key, (start, end) in required.items()}
    if any(column.start >= column.stop for column in columns.values()):
        raise ValueError("The transaction columns overlap in the extracted PDF text.")
    return columns


def account_summary(lines):
    pattern = re.compile(r"\b(?:konto|numer rachunku)\s{2,}(waluta rachunku)\s{2,}(saldo)")
    for index, line in enumerate(lines[:-1]):
        match = pattern.search(plain(line))
        if match:
            values = lines[index + 1]
            account = values[match.start() : match.start(1)].strip()
            currency = values[match.start(1) : match.start(2)].strip()
            if not re.fullmatch(r"\d{1,32}", account):
                raise ValueError("The XTB account number could not be read reliably.")
            if not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError("The account currency could not be read reliably.")
            return account, currency
    return None


def transaction_row(order, line, continuation, columns, report_date, account_currency, side):
    values = {key: line[column].strip() for key, column in columns.items()}
    time_continuation = continuation[columns["time"]].strip()
    if re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", time_continuation):
        values["time"] += " " + time_continuation
    asset_continuation = continuation[columns["asset"]].strip()
    if plain(asset_continuation).startswith("dot"):
        values["asset"] += " " + asset_continuation
    asset = re.sub(r"[^a-z]", "", plain(values["asset"]))
    if asset not in {"akcja", "akcje", "prawaulamkowedotakcji", "prawoulamkowedotakcji"}:
        raise ValueError("An asset type requires manual review: " + values["asset"])

    executed = polish_datetime(values["time"])
    if executed.date() != report_date:
        raise ValueError("A transaction date differs from the report date.")
    symbol = values["symbol"].upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,29}", symbol):
        raise ValueError("A stock symbol could not be read reliably.")
    ticker = symbol.lower()
    for suffix, replacement in {
        ".pl": "",
        ".wa": "",
        ".fr": ".pa",
        ".nl": ".as",
        ".uk": ".l",
    }.items():
        if ticker.endswith(suffix):
            ticker = ticker[: -len(suffix)] + replacement
            break

    currency = values["currency"]
    if currency not in {"PLN", "USD", "EUR", "GBP", "GBp"}:
        raise ValueError("Unsupported or unreadable stock currency: " + currency)
    fees = number(values["fees"], absolute=True)
    if fees and currency != account_currency:
        raise ValueError("The fee currency differs from the stock currency and needs review.")
    fx_cost = number(values["fx"], absolute=True) if values["fx"] else Decimal(0)
    execution_key = executed.isoformat(timespec="seconds").replace("-", "").replace(":", "")
    reference = f"xtb:daily/{order}/{execution_key}/{symbol}:{side}"
    return {
        "orderId": order,
        "sourceId": reference,
        **(
            {"executedAt": executed.isoformat(timespec="microseconds")}
            if " " in values["time"] else {}
        ),
        "transaction": {
            "id": str(uuid5(NAMESPACE_URL, reference)),
            "ticker": ticker,
            "date": executed.date().isoformat(),
            "side": side,
            "quantity": format(number(values["quantity"], positive=True), "f"),
            "price": format(number(values["price"], positive=True), "f"),
            "fees": format(fees, "f"),
            "currency": currency,
        },
    }, bool(fx_cost)


def parse_pages(pages):
    page_lines = [[line for line in page.splitlines() if line.strip()] for page in pages]
    first_page = page_lines[0]
    title_text = re.sub(r"\s+", " ", plain(pages[0]))
    title = re.search(r"potwierdzenie zlecen wykonanych w dniu\s+(\d{2}\.\d{2}\.\d{4})", title_text)
    if title is None:
        raise ValueError("The expected Polish XTB DailyStatement title was not found.")
    report_date = polish_datetime(title[1]).date()
    account = account_summary(first_page)
    if account is None:
        raise ValueError("The account-summary columns were not recognized.")
    account_id, account_currency = account
    transactions = []
    row_references = set()
    section = None
    section_heading = None
    remaining = 0
    total = 0
    fx_cost = False

    for lines in page_lines:
        repeated_account = account_summary(lines)
        if repeated_account is not None and repeated_account != account:
            raise ValueError("The report contains inconsistent XTB accounts.")
        columns = None
        for index, line in enumerate(lines):
            normalized = re.sub(r"\s+", " ", plain(line.strip()))
            if normalized.startswith("wykonane zlecenia"):
                section_heading = normalized
                match = re.fullmatch(
                    r"wykonane zlecenia (kupna|sprzedazy)\b.*?\(\s*(\d+)\s*\)", normalized
                )
                if match is None:
                    raise ValueError("An executed-order section heading was not recognized.")
                new_section = match.groups()
                if remaining and new_section != section:
                    raise ValueError("The preceding section has unread transaction rows.")
                if not remaining:
                    section = new_section
                    remaining = int(match[2])
                    total += remaining
                    if total > MAX_ORDERS:
                        raise ValueError(
                            "The report exceeds the existing 1,000-order import limit."
                        )
                columns = None
            elif section and re.match(r"nr numer zlecenia\b", normalized):
                columns = header_columns(line)
            elif section and (order := re.match(r"\s*(\d+)\s+(\d{1,24})(?=\s)", line)):
                if remaining == 0 or columns is None:
                    raise ValueError(
                        "A transaction row has missing columns or an unexpected count."
                    )
                following = lines[index + 1] if index + 1 < len(lines) else ""
                side = "buy" if section[0] == "kupna" else "sell"
                # Separate numbered rows can be identical partial executions of one order.
                # Repeated extraction of the same numbered row is still ambiguous.
                row_reference = (section_heading, int(order[1]))
                if row_reference in row_references:
                    raise ValueError("A repeated statement row needs manual review.")
                row_references.add(row_reference)
                trade, has_fx = transaction_row(
                    order[2], line, following, columns, report_date, account_currency, side
                )
                transactions.append(trade)
                remaining -= 1
                fx_cost |= has_fx
    if section is None or remaining:
        raise ValueError("The extracted transaction count does not match the report headings.")
    order_counts = {}
    for entry in transactions:
        order_counts[entry["orderId"]] = order_counts.get(entry["orderId"], 0) + 1
    occurrences = {}
    for entry in transactions:
        if order_counts[entry["orderId"]] == 1:
            continue
        # The PDF has no broker execution ID. Derive a stable statement identity
        # from account, order, execution time, symbol/side and occurrence at that
        # time. Exclude amounts so corrected amounts conflict on retry.
        reference = entry["sourceId"]
        occurrences[reference] = occurrences.get(reference, 0) + 1
        execution_id = str(
            uuid5(
                NAMESPACE_URL, f"xtb:daily-fill/{account_id}/{reference}/{occurrences[reference]}"
            )
        )
        entry["executionId"] = execution_id
        entry["sourceId"] = f"{reference}/{execution_id}"
        entry["transaction"]["id"] = str(uuid5(NAMESPACE_URL, entry["sourceId"]))
    return {
        "status": "ready",
        "konto": account_id,
        "brokerAccountId": account_id,
        "brokerAccountCurrency": account_currency,
        "reportDate": report_date.isoformat(),
        "transactions": transactions,
        "warnings": ["fx_cost_not_imported"] if fx_cost else [],
    }


def summary_columns(line):
    cells = list(re.finditer(r"\S(?:.*?\S)?(?=\s{2,}|$)", line))
    fields = {
        "order": "nr zlecenia",
        "side": "zlecenie",
        "symbol": "symbol instrumentu bazowego",
        "quantity": "wolumen",
        "currency": "waluta instrumentu",
        "price": "cena realizacji zlecenia",
        "fees": "prowizja",
        "time": "data i czas",
    }
    columns = {}
    for index, cell in enumerate(cells):
        label = re.sub(r"\s+", " ", plain(cell.group().strip()))
        for key, expected in fields.items():
            if label == expected or (key in {"currency", "time"} and label.startswith(expected)):
                stop = cells[index + 1].start() if index + 1 < len(cells) else None
                columns[key] = slice(cell.start(), stop)
    if not (fields.keys() - {"fees", "time"}) <= columns.keys():
        raise ValueError("The order-summary table columns were not recognized.")
    return columns


def order_badges(page):
    objects = page["/Resources"].get("/XObject", {})
    badges = []

    def capture(operator, operands, matrix, text_matrix):
        if operator != b"Do" or not operands or operands[0] not in objects:
            return
        image = objects[operands[0]].get_object()
        if image.get("/Subtype") != "/Image":
            return
        width, height = image.get("/Width"), image.get("/Height")
        if (width, height) != (108, 42):
            return
        mask = image.get("/SMask")
        mask_data = mask.get_object().get_data() if mask is not None else b""
        reference = (
            f"xtb-side/{width}/{height}/"
            + base64.b64encode(image.get_data()).decode("ascii")
            + "/"
            + base64.b64encode(mask_data).decode("ascii")
        )
        # This exact image was visually verified as "Kupno" in both supplied PDFs.
        known_badges = {"8d1cf3a6-b5d6-5d7d-b17b-2ecdc991cba0": "buy"}
        side = known_badges.get(str(uuid5(NAMESPACE_URL, reference)))
        badges.append((float(matrix[5]), float(matrix[4]), side))

    page.extract_text(visitor_operand_before=capture)
    return [side for y, x, side in sorted(badges, key=lambda value: (-value[0], value[1]))]


def parse_order_summary(pages, confirmed_orders, page_badges=None):
    title = re.search(
        r"najwazniejsze informacje na temat zlecen wykonanych w dniu\s+(\d{2}\.\d{2}\.\d{4})",
        re.sub(r"\s+", " ", plain(pages[0])),
    )
    if title is None:
        raise ValueError("The XTB order-summary report date was not found.")
    report_date = polish_datetime(title[1]).date()
    candidates = []
    account_id = None
    row_numbers = set()
    order_counts = {}
    confirmed_nonzero_fees = set()
    missing = []
    transactions = []
    sides = {"buy": "buy", "kupno": "buy", "sell": "sell", "sprzedaz": "sell"}

    for page_index, page in enumerate(pages):
        lines = [line for line in page.splitlines() if line.strip()]
        columns = None
        badges = page_badges[page_index] if page_badges is not None else []
        row_count = sum(bool(re.match(r"\s*\d+\s+\d{1,24}\s+", line)) for line in lines)
        row_index = 0
        for index, line in enumerate(lines):
            normalized = re.sub(r"\s+", " ", plain(line.strip()))
            if "imie i nazwisko" in normalized and re.search(r"\bkonto\b", plain(line)):
                if index + 1 >= len(lines):
                    raise ValueError("The order-summary account number is missing.")
                # The value may start a character left of its heading in PDF layout
                # text. Slicing at the heading can silently drop a leading digit.
                account_value = re.search(r"(?:^|\s)(\d{1,32})\s*$", lines[index + 1])
                if account_value is None:
                    raise ValueError("The order-summary account number is unreadable.")
                value = account_value[1]
                if account_id is not None and account_id != value:
                    raise ValueError("The report contains inconsistent XTB accounts.")
                account_id = value
            elif "nr zlecenia" in normalized and "symbol instrumentu bazowego" in normalized:
                columns = summary_columns(line)
            elif re.match(r"\s*\d+\s+\d{1,24}\s+", line):
                if columns is None:
                    raise ValueError("An order row has no recognized table header.")
                values = {key: line[column].strip() for key, column in columns.items()}
                order = values["order"]
                symbol = values["symbol"].upper()
                if not re.fullmatch(r"\d{1,24}", order):
                    raise ValueError("An invalid order number needs review.")
                row_number = int(line.split(maxsplit=1)[0])
                if row_number in row_numbers:
                    raise ValueError("A repeated order-summary row needs review.")
                row_numbers.add(row_number)
                if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,29}", symbol):
                    raise ValueError("An order-summary symbol is unreadable.")
                currency = values["currency"]
                if currency not in {"PLN", "USD", "EUR", "GBP", "GBp"}:
                    raise ValueError("An order-summary currency is unsupported.")
                order_counts[order] = order_counts.get(order, 0) + 1
                if len(row_numbers) > MAX_ORDERS:
                    raise ValueError("The order-summary report exceeds the import order limit.")
                confirmed = confirmed_orders.get(order, {})
                if not isinstance(confirmed, dict):
                    raise ValueError("An order confirmation must be an object with side and fees.")
                side = sides.get(plain(values["side"]))
                image_side = badges[row_index] if len(badges) == row_count else None
                row_index += 1
                if side and image_side and side != image_side:
                    raise ValueError("The order direction in text conflicts with its image badge.")
                side = side or image_side
                confirmed_side = sides.get(str(confirmed.get("side", "")).lower())
                if side and confirmed_side and side != confirmed_side:
                    raise ValueError("The confirmed direction conflicts with the report.")
                side = side or confirmed_side
                reported_fees = (
                    number(values["fees"], absolute=True) if values.get("fees") else None
                )
                confirmed_fees = confirmed.get("fees")
                if confirmed_fees is None and reported_fees is None:
                    confirmed_fees = CONFIRMED_SUMMARY_FEES.get(
                        (account_id, report_date.isoformat(), order)
                    )
                if confirmed_fees is not None:
                    confirmed_fees = number(str(confirmed_fees))
                    if reported_fees is None and confirmed_fees:
                        confirmed_nonzero_fees.add(order)
                if (
                    reported_fees is not None
                    and confirmed_fees is not None
                    and reported_fees != confirmed_fees
                ):
                    raise ValueError("The confirmed commission conflicts with the report.")
                fees = reported_fees if reported_fees is not None else confirmed_fees
                fees = format(fees, "f") if fees is not None else None
                ticker = symbol.lower()
                for suffix, replacement in {
                    ".pl": "",
                    ".wa": "",
                    ".fr": ".pa",
                    ".nl": ".as",
                    ".uk": ".l",
                }.items():
                    if ticker.endswith(suffix):
                        ticker = ticker[: -len(suffix)] + replacement
                        break
                candidate = {
                    "orderId": order,
                    "ticker": ticker,
                    "date": report_date.isoformat(),
                    "side": side,
                    "quantity": format(number(values["quantity"], positive=True), "f"),
                    "price": format(number(values["price"], positive=True), "f"),
                    "fees": fees,
                    "currency": currency,
                }
                time_value = values.get("time", "")
                if time_value and "time" in columns and index + 1 < len(lines):
                    following_time = lines[index + 1][columns["time"]].strip()
                    if re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", following_time):
                        time_value += " " + following_time
                if not time_value:
                    time_value = CONFIRMED_SUMMARY_TIMES.get(
                        (account_id, report_date.isoformat(), order), ""
                    )
                if time_value:
                    if re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", time_value):
                        time_value = report_date.strftime("%d.%m.%Y") + " " + time_value
                    executed = polish_datetime(time_value)
                    if executed.date() != report_date:
                        raise ValueError("An execution date differs from the report date.")
                    if " " in time_value:
                        candidate["executedAt"] = executed.isoformat(timespec="microseconds")
                candidates.append(candidate)
                if side is None:
                    missing.append({"orderId": order, "field": "side"})
                if fees is None:
                    missing.append({"orderId": order, "field": "fees"})

    if account_id is None or not candidates:
        raise ValueError("The report's account number or transaction rows are missing.")
    if any(order_counts[order] > 1 for order in confirmed_nonzero_fees):
        raise ValueError("A nonzero commission for a repeated order needs per-execution review.")
    if not missing:
        occurrences = {}
        for candidate in candidates:
            order = candidate["orderId"]
            reference = (
                f"xtb:order-summary/{account_id}/{order}/"
                f"{report_date.isoformat().replace('-', '')}/"
                f"{candidate['ticker']}:{candidate['side']}"
            )
            execution = {}
            if order_counts[order] > 1:
                # Numbered rows, including identical fills, must survive together.
                # The summary lacks fill times: identity stays within this format.
                occurrences[reference] = occurrences.get(reference, 0) + 1
                execution["executionId"] = str(
                    uuid5(NAMESPACE_URL, f"{reference}/fill/{occurrences[reference]}")
                )
                reference += "/" + execution["executionId"]
            transactions.append(
                {
                    "orderId": order,
                    **execution,
                    **(
                        {"executedAt": candidate["executedAt"]}
                        if candidate.get("executedAt") else {}
                    ),
                    "sourceId": reference,
                    "transaction": {
                        "id": str(uuid5(NAMESPACE_URL, reference)),
                        **{key: value for key, value in candidate.items() if key != "orderId"},
                    },
                }
            )
    return {
        "status": "needs_review" if missing else "ready",
        "konto": account_id,
        "brokerAccountId": account_id,
        "reportDate": report_date.isoformat(),
        "candidates": candidates,
        "missingFields": missing,
        "transactions": transactions,
        "warnings": [],
    }


def parse_report_pages(pages, input_json, page_badges=None):
    if not pages:
        raise ValueError("The report contains no extracted pages.")
    if "najwazniejsze informacje na temat zlecen" in plain(pages[0]):
        confirmed_orders = input_json.get("confirmedOrders", {})
        if not isinstance(confirmed_orders, dict):
            raise ValueError("confirmedOrders must be an object keyed by XTB order number.")
        return parse_order_summary(pages, confirmed_orders, page_badges)
    return parse_pages(pages)


def report_object(report):
    if report["status"] != "ready":
        return report
    transactions = []
    for entry in report["transactions"]:
        trade = entry["transaction"]
        transactions.append(
            {
                "orderId": entry["orderId"],
                **({"executionId": entry["executionId"]} if "executionId" in entry else {}),
                **({"executedAt": entry["executedAt"]} if entry.get("executedAt") else {}),
                "ticker": trade["ticker"],
                "date": trade["date"],
                "side": trade["side"],
                "quantity": trade["quantity"],
                "price": trade["price"],
                "fees": "0" if Decimal(trade["fees"]) == 0 else trade["fees"],
                "currency": trade["currency"],
            }
        )
    return {
        "status": "ready",
        "brokerAccountId": report["brokerAccountId"],
        "reportDate": report["reportDate"],
        "transactions": transactions,
    }


def transform_item(input_json):
    pages = []
    try:
        if input_json.get("pages") and not input_json.get("pdfBase64"):
            pages = [page["text"] for page in input_json["pages"]]
            if not 1 <= len(pages) <= MAX_PAGES or any(len(page) > 100_000 for page in pages):
                raise ValueError("The extracted pages exceed the existing import limits.")
            return report_object(parse_report_pages(pages, input_json))
        encoded = input_json.get("pdfBase64")
        if not isinstance(encoded, str) or not encoded:
            raise ValueError("Missing pdfBase64. Add Extract From File before this node.")
        if len(encoded) > ((MAX_BYTES + 2) // 3) * 4:
            raise ValueError("The PDF exceeds the existing 5 MiB import limit.")
        pdf_data = base64.b64decode(encoded, validate=True)
        if len(pdf_data) > MAX_BYTES or not pdf_data.startswith(b"%PDF-"):
            raise ValueError("The supplied data is not a supported PDF upload.")
        reader = PdfReader(BytesIO(pdf_data), strict=True)
        if reader.is_encrypted:
            password = os.environ.get("STOCKPILOT_XTB_STATEMENT_PASSWORD")
            if not password:
                raise ValueError("The PDF password is missing from the n8n Python runner.")
            if not reader.decrypt(password):
                raise ValueError("The PDF password is incorrect.")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise ValueError("The PDF page count is outside the existing import limits.")
        page_badges = []
        for page in reader.pages:
            text = page.extract_text(extraction_mode="layout") or ""
            if len(text) > 100_000:
                raise ValueError("An extracted page exceeds the existing import text limit.")
            pages.append(text)
            page_badges.append(order_badges(page))
        return report_object(parse_report_pages(pages, input_json, page_badges))
    except (ValueError, InvalidOperation, PyPdfError, DependencyError, PermissionError) as error:
        return {
            "status": "needs_review",
            "error": str(error),
            "transactions": [],
            "pages": [{"page": index + 1, "text": text} for index, text in enumerate(pages)],
        }
