"""Commission extraction must distinguish a reported zero from a missing cell."""

import importlib.util
from pathlib import Path

import pytest

PARSER_PATH = Path(__file__).resolve().parents[2] / "deploy/n8n/xtb_pdf_to_object.py"
spec = importlib.util.spec_from_file_location("n8n_xtb_parser", PARSER_PATH)
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)


def summary_page(fee=None, *, include_column=True, fee_before_price=False):
    cells = [
        ("Lp.", "1"),
        ("Nr zlecenia", "2955645632"),
        ("Zlecenie", "Kupno"),
        ("Symbol instrumentu bazowego", "KTY.PL"),
        ("Nazwa instrumentu", "Grupa Kety SA"),
        ("Wolumen", "0.2954"),
        ("Waluta instrumentu", "PLN"),
        ("Cena realizacji zlecenia", "1225.00000"),
    ]
    if include_column:
        cells.insert(-1 if fee_before_price else len(cells), ("Prowizja", fee or ""))
    return "\n".join(
        [
            "Najważniejsze informacje na temat zleceń wykonanych w dniu 20.11.2026",
            f"{'Imię i nazwisko':<40}Konto",
            f"{'Test User':<40}52446029",
            "".join(f"{label:<40}" for label, value in cells).rstrip(),
            "".join(f"{value:<40}" for label, value in cells).rstrip(),
        ]
    )


@pytest.mark.parametrize("fee", ["0.00", "0,00", "0", "1.25", "-1,25"])
@pytest.mark.parametrize("fee_before_price", [False, True])
def test_summary_reads_commission_column_including_zero(fee, fee_before_price):
    page = summary_page(fee, fee_before_price=fee_before_price)
    result = parser.transform_item({"pages": [{"text": page}]})
    assert result["status"] == "ready", result
    assert result["brokerAccountId"] == "52446029"
    trade = result["transactions"][0]
    assert trade["price"] == "1225.00000"
    assert trade["fees"] == ("0" if fee in {"0.00", "0,00", "0"} else "1.25")


@pytest.mark.parametrize("include_column", [False, True])
def test_missing_commission_is_distinct_from_zero(include_column):
    result = parser.transform_item(
        {"pages": [{"text": summary_page(include_column=include_column)}]}
    )
    assert result["status"] == "needs_review"
    assert result["candidates"][0]["fees"] is None
    assert result["transactions"] == []


@pytest.mark.parametrize("fee", ["0.00", 0])
def test_explicit_confirmation_accepts_zero(fee):
    result = parser.transform_item(
        {
            "pages": [{"text": summary_page(include_column=False)}],
            "confirmedOrders": {"2955645632": {"fees": fee}},
        }
    )
    assert result["status"] == "ready"
    assert result["transactions"][0]["fees"] == "0"


def test_confirmation_cannot_replace_reported_nonzero_commission():
    result = parser.transform_item(
        {
            "pages": [{"text": summary_page("1.25")}],
            "confirmedOrders": {"2955645632": {"fees": "0.00"}},
        }
    )
    assert result["status"] == "needs_review"
    assert "conflicts" in result["error"]
    assert result["transactions"] == []


EXPECTED_OBJECT = {
    "status": "ready",
    "brokerAccountId": "52446029",
    "reportDate": "2026-11-20",
    "transactions": [
        {
            "orderId": "2955645632",
            "ticker": "kty",
            "date": "2026-11-20",
            "side": "buy",
            "quantity": "0.2954",
            "price": "1225.00000",
            "fees": "0",
            "currency": "PLN",
        }
    ],
}


def test_ready_output_matches_requested_object_exactly():
    result = parser.transform_item({"pages": [{"text": summary_page("0.00")}]})
    assert result == EXPECTED_OBJECT


def test_paste_ready_node_returns_requested_object_with_confirmed_fee():
    source = PARSER_PATH.with_name("xtb_pdf_code_node.txt").read_text(encoding="utf-8")
    namespace = {}
    exec(
        "def execute_node(_item):\n" + "\n".join("    " + line for line in source.splitlines()),
        namespace,
    )
    result = namespace["execute_node"](
        {"json": {"pages": [{"text": summary_page(include_column=False)}]}}
    )
    assert result == {"json": EXPECTED_OBJECT}


def all_items_node(items):
    source = PARSER_PATH.with_name("xtb_pdf_code_node_all_items.txt").read_text(encoding="utf-8")
    namespace = {}
    exec(
        "def execute_node(_items):\n" + "\n".join("    " + line for line in source.splitlines()),
        namespace,
    )
    return namespace["execute_node"](items)


def test_all_items_node_displays_exact_requested_array():
    input_json = {"pages": [{"text": summary_page(include_column=False)}]}
    result = all_items_node([{"json": input_json}])
    assert [item["json"] for item in result] == [EXPECTED_OBJECT]
    assert result[0]["pairedItem"] == {"item": 0}
    assert "confirmedOrders" not in input_json


def test_all_items_node_preserves_each_reports_commission_and_input_link():
    second_page = summary_page("1.25").replace("2955645632", "2955645633")
    result = all_items_node(
        [
            {"json": {"pages": [{"text": summary_page(include_column=False)}]}},
            {"json": {"pages": [{"text": second_page}]}},
        ]
    )
    assert len(result) == 2
    assert result[0]["json"] == EXPECTED_OBJECT
    assert result[1]["json"]["status"] == "ready"
    assert result[1]["json"]["transactions"][0]["orderId"] == "2955645633"
    assert result[1]["json"]["transactions"][0]["fees"] == "1.25"
    assert result[1]["pairedItem"] == {"item": 1}


def test_all_items_node_does_not_assume_zero_for_other_orders():
    page = summary_page(include_column=False).replace("2955645632", "2955645633")
    [result] = all_items_node([{"json": {"pages": [{"text": page}]}}])
    assert result["json"]["status"] == "needs_review"
    assert result["json"]["transactions"] == []


def repeated_order_summary(*, fee="0.00", include_column=True, repeated_row=False, side="Kupno"):
    page = summary_page(fee, include_column=include_column)
    lines = page.splitlines()
    row = lines[-1]
    if not side:
        row = row.replace("Kupno", " " * len("Kupno"))
    else:
        row = row.replace("Kupno", f"{side:<5}")
    lines[-1] = row
    lines.append(("1" if repeated_row else "2") + row[1:])
    lines.append("3" + row[1:].replace("2955645632", "2955645633"))
    return "\n".join(lines)


def confirmed_december_summary(*, fee=None):
    lines = repeated_order_summary(fee=fee, include_column=fee is not None).splitlines()
    lines[0] = lines[0].replace("20.11.2026", "01.12.2026")
    lines[2] = lines[2].replace("52446029", "51412920")
    for index in range(4, 7):
        cells = [lines[index][start : start + 40].strip() for start in range(0, 320, 40)]
        cells[1] = "2977963993" if index < 6 else "2978117909"
        cells[3] = "ELT.PL" if index < 6 else "DADA.PL"
        cells[4] = "Example SA"
        cells[5] = "2.0000" if index < 6 else "5.0000"
        cells[7] = "58.10000" if index < 6 else "80.00000"
        if fee is not None:
            cells.append(fee)
        lines[index] = "".join(f"{cell:<40}" for cell in cells).rstrip()
    return "\n".join(lines)


def test_confirmed_december_report_has_zero_commission_and_three_ready_transactions():
    data = {"pages": [{"text": confirmed_december_summary()}]}
    result = parser.transform_item(data)
    assert result["status"] == "ready", result
    assert result["brokerAccountId"] == "51412920"
    assert result["reportDate"] == "2026-12-01"
    assert [t["executedAt"] for t in result["transactions"]] == [
        "2026-12-01T12:36:46.000000",
        "2026-12-01T12:36:46.000000",
        "2026-12-01T13:14:10.000000",
    ]
    actual = [(t["ticker"], t["quantity"], t["price"], t["fees"]) for t in result["transactions"]]
    assert actual == [
        ("elt", "2.0000", "58.10000", "0"),
        ("elt", "2.0000", "58.10000", "0"),
        ("dada", "5.0000", "80.00000", "0"),
    ]
    assert all_items_node([{"json": data}])[0]["json"] == result
    source = PARSER_PATH.with_name("xtb_pdf_code_node.txt").read_text(encoding="utf-8")
    namespace = {}
    exec(
        "def execute_node(_item):\n" + "\n".join("    " + line for line in source.splitlines()),
        namespace,
    )
    assert namespace["execute_node"]({"json": data}) == {"json": result}


@pytest.mark.parametrize("old,new", [("51412920", "51412921"), ("01.12.2026", "02.12.2026")])
def test_confirmed_zero_commission_is_scoped_to_account_and_report_date(old, new):
    page = confirmed_december_summary().replace(old, new)
    result = parser.transform_item({"pages": [{"text": page}]})
    assert result["status"] == "needs_review"
    assert all(t["fees"] is None for t in result["candidates"])


def test_reported_nonzero_commission_takes_precedence_over_zero_fallback():
    result = parser.transform_item({"pages": [{"text": confirmed_december_summary(fee="1.25")}]})
    assert result["status"] == "ready", result
    assert [t["fees"] for t in result["transactions"]] == ["1.25", "1.25", "1.25"]


def test_summary_preserves_repeated_order_rows_and_stable_execution_ids():
    data = {"pages": [{"text": repeated_order_summary()}]}
    result = parser.transform_item(data)
    assert result["status"] == "ready", result
    trades = result["transactions"]
    assert len(trades) == 3
    assert [t["orderId"] for t in trades] == ["2955645632", "2955645632", "2955645633"]
    assert trades[0]["executionId"] != trades[1]["executionId"]
    assert "executionId" not in trades[2]
    assert [t["fees"] for t in trades] == ["0", "0", "0"]
    assert parser.transform_item(data) == result
    assert all_items_node([{"json": data}])[0]["json"] == result


def test_summary_repeated_row_number_is_not_a_second_execution():
    result = parser.transform_item({"pages": [{"text": repeated_order_summary(repeated_row=True)}]})
    assert result["status"] == "needs_review"
    assert "repeated order-summary row" in result["error"]


def test_summary_repeated_orders_still_require_missing_commissions():
    result = parser.transform_item(
        {"pages": [{"text": repeated_order_summary(include_column=False)}]}
    )
    assert result["status"] == "needs_review"
    assert "error" not in result
    assert len(result["candidates"]) == 3
    assert len(result["missingFields"]) == 3
    assert all(field["field"] == "fees" for field in result["missingFields"])
    assert result["transactions"] == []


def test_summary_graphical_sides_and_verified_zero_commissions_support_partial_fills():
    page = repeated_order_summary(include_column=False, side="")
    confirmations = {"2955645632": {"fees": "0"}, "2955645633": {"fees": "0"}}
    report = parser.parse_order_summary([page], confirmations, [["buy", "buy", "buy"]])
    result = parser.report_object(report)
    assert result["status"] == "ready", result
    assert len(result["transactions"]) == 3
    assert all(t["side"] == "buy" and t["fees"] == "0" for t in result["transactions"])


def test_order_level_nonzero_commission_is_not_charged_twice_for_partial_fills():
    result = parser.transform_item(
        {
            "pages": [{"text": repeated_order_summary(include_column=False)}],
            "confirmedOrders": {
                "2955645632": {"fees": "1.25"},
                "2955645633": {"fees": "0"},
            },
        }
    )
    assert result["status"] == "needs_review"
    assert "per-execution" in result["error"]
    assert result["transactions"] == []


def test_repeated_summary_rows_count_towards_import_limit(monkeypatch):
    monkeypatch.setattr(parser, "MAX_ORDERS", 2)
    result = parser.transform_item({"pages": [{"text": repeated_order_summary()}]})
    assert result["status"] == "needs_review"
    assert "import order limit" in result["error"]


@pytest.mark.parametrize("offset", [-2, -1, 0, 1, 2])
def test_summary_account_heading_alignment_cannot_truncate_account(offset):
    lines = summary_page("0.00").splitlines()
    lines[2] = f"{'Example User':<{40 + offset}}0052446029"
    result = parser.transform_item({"pages": [{"text": "\n".join(lines)}]})
    assert result["status"] == "ready", result
    assert result["brokerAccountId"] == "0052446029"


def daily_page(*, repeated_row=False, second_time="12:36:46", second_price="58.10000"):
    """Synthetic DailyStatement with two fills of one order and a second stock."""
    headers = [
        "Nr",
        "Numer zlecenia",
        "Symbol",
        "Nazwa",
        "System",
        "Typ",
        "Wolumen",
        "Data i czas",
        "Zlecenie",
        "Cena",
        "Cena calkowita",
        "Klasa aktywow",
        "Waluta",
        "Kurs",
        "Koszty",
        "Prowizja",
        "Laczne koszty",
    ]
    rows = [
        ("1", "101", "KGH.PL", "2.0000", "12:36:46", "58.10000"),
        ("1" if repeated_row else "2", "101", "KGH.PL", "2.0000", second_time, second_price),
        ("3", "102", "PKN.PL", "5.0000", "13:14:10", "80.00000"),
    ]
    lines = [
        "Potwierdzenie zlecen wykonanych w dniu 02.01.2026",
        f"{'Konto':<24}{'Waluta rachunku':<24}Saldo",
        f"{'0052446029':<24}{'PLN':<24}1000.00",
        "Wykonane zlecenia kupna OMI (3)",
        "".join(f"{header:<24}" for header in headers),
    ]
    for row, order, symbol, quantity, time, price in rows:
        values = [
            row,
            order,
            symbol,
            "Example SA",
            "XWAR",
            "",
            quantity,
            f"02.01.2026 {time}",
            "rynkowe",
            price,
            "",
            "Akcje",
            "PLN",
            "1.0000",
            "0.00",
            "0.00",
            "0.00",
        ]
        lines.append("".join(f"{value:<24}" for value in values))
    return "\n".join(lines)


@pytest.mark.parametrize("second_time", ["12:36:46", "12:36:47"])
def test_daily_statement_preserves_identical_and_distinct_partial_fills(second_time):
    input_json = {"pages": [{"text": daily_page(second_time=second_time)}]}
    result = parser.transform_item(input_json)
    assert result["status"] == "ready", result
    assert result["brokerAccountId"] == "0052446029"
    trades = result["transactions"]
    assert [(t["orderId"], t["quantity"], t["fees"]) for t in trades] == [
        ("101", "2.0000", "0"),
        ("101", "2.0000", "0"),
        ("102", "5.0000", "0"),
    ]
    assert trades[0]["executionId"] != trades[1]["executionId"]
    assert "executionId" not in trades[2]  # Preserve existing single-order references.
    assert [t["executedAt"] for t in trades] == [
        "2026-01-02T12:36:46.000000",
        f"2026-01-02T{second_time}.000000",
        "2026-01-02T13:14:10.000000",
    ]
    assert parser.transform_item(input_json) == result
    assert all_items_node([{"json": input_json}])[0]["json"] == result


def test_daily_statement_repeated_numbered_row_still_requires_review():
    result = parser.transform_item({"pages": [{"text": daily_page(repeated_row=True)}]})
    assert result["status"] == "needs_review"
    assert result["transactions"] == []
    assert "repeated statement row" in result["error"]


def test_daily_fill_identifiers_do_not_change_when_amount_is_corrected():
    original = parser.transform_item({"pages": [{"text": daily_page()}]})
    changed = parser.transform_item({"pages": [{"text": daily_page(second_price="59.00000")}]})
    assert changed["status"] == "ready"
    assert [t.get("executionId") for t in changed["transactions"]] == [
        t.get("executionId") for t in original["transactions"]
    ]


def test_daily_statement_preserves_hour_and_minute_without_seconds():
    page = daily_page().replace("12:36:46", "12:36   ").replace("13:14:10", "13:14   ")
    result = parser.transform_item({"pages": [{"text": page}]})
    assert result["status"] == "ready", result
    assert [t["executedAt"] for t in result["transactions"]] == [
        "2026-01-02T12:36:00.000000",
        "2026-01-02T12:36:00.000000",
        "2026-01-02T13:14:00.000000",
    ]


def test_summary_without_time_does_not_invent_midnight():
    result = parser.transform_item({"pages": [{"text": summary_page("0.00")}]})
    assert result["status"] == "ready"
    assert "executedAt" not in result["transactions"][0]


def test_summary_reads_optional_execution_time_column():
    lines = summary_page("0.00").splitlines()
    lines[-2] = f"{lines[-2]:<360}Data i czas transakcji"
    lines[-1] = f"{lines[-1]:<360}20.11.2026 13:45"
    result = parser.transform_item({"pages": [{"text": "\n".join(lines)}]})
    assert result["status"] == "ready", result
    assert result["transactions"][0]["executedAt"] == "2026-11-20T13:45:00.000000"
