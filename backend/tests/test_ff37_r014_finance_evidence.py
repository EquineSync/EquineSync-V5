"""FF-37-R014 PR A (#1701 item 9), tests only: the FF-37-AC009 finance rows, from their source rows to the authorized
preview and to every native download, cell for cell; and a reader whose access changes between the preview and the
download.

Real MongoDB, the report router, ``COMMS_FEATURES=report_settings`` (the preview exists only with it). There is no
separate download route: each export call builds the file and returns it, so "between preview and download" is
between the preview call and the export call.

The AC009 fixture, in a barn in America/Chicago with the export clock at 2026-10-13T17:00 there:
* a USD invoice issued at 180 with 120 recorded through its allocation ledger (a confirmed processor payment), so 60
  remains;
* expenses of 70 USD and 10 EUR, never added into one amount;
* a payment attempt pending on the invoice, which is not another receipt.
With the attempt pending, the projection holds the invoice and no format shows the 60 (asked on #1701): the 60 is
checked with no attempt, and with one only what is recorded and that it is the same in every format.
Numbers here are fixture arithmetic only.
"""
import io
import json
import re
import zipfile
from datetime import datetime, timezone

import html
import pytest

from test_ff37_report_settings import (  # noqa: F401 -- the on_mongo and switch_on fixtures
    BARN, MANAGER, export, on_mongo, preview, section, switch_on)

AC009_NOW = datetime(2026, 10, 13, 22, 0, tzinfo=timezone.utc)   # 17:00 on 13 October in Chicago
INVOICE_COLUMNS = ["id", "currency", "issued_service_amount_cents", "recorded_payment_cents",
                   "remaining_service_amount_cents", "payment_basis", "projection_state"]
EXPENSE_COLUMNS = ["id", "vendor", "amount", "currency"]
SETTINGS = {"columns": {"invoices": INVOICE_COLUMNS, "expenses": EXPENSE_COLUMNS}}
LEDGER = {"version": "invoice-allocation-ledger-v1", "currency": "USD", "issued_cents": 18000,
          "entries": [{"id": "pay-ac009", "kind": "processor_payment", "currency": "USD", "amount_cents": 12000,
                       "evidence_reference": "pi_ac009", "payment_basis": "verified_processor_terminal_event"}]}
INVOICE = {"id": "inv-ac009", "barn_id": BARN, "status": "open", "currency": "USD", "total": 180,
           "due_date": "2026-10-30", "created_at": "2026-10-01T15:00:00+00:00", "owner_name": "Avery",
           "financial_ledger": LEDGER}
EXPENSES = [("exp-ac009-usd", 70, "USD"), ("exp-ac009-eur", 10, "EUR")]
SETTLED = {"id": "inv-ac009", "currency": "USD", "issued_service_amount_cents": 18000,
           "recorded_payment_cents": 12000, "remaining_service_amount_cents": 6000,
           "payment_basis": "issuer_reviewed_allocation_ledger", "projection_state": "payable"}
EXPENSE_ROWS = [{"id": rid, "vendor": f"{rid} Feed Co", "amount": amount, "currency": currency}
                for rid, amount, currency in sorted(EXPENSES)]
REFUSED = "You do not have read access to any source in this report family."
EIGHTY = re.compile(r"(?<![\d.])80(?:00)?(?:\.0+)?(?!\d|\.\d)")          # 80, 80.00, 8000 (cents), USD80, "80."
INVENTED = re.compile(r"(?<![a-z])(income|revenue|profit|tax(?:es|able)?)(?![a-z])", re.I)   # in a name, snake_case too
SETTINGS_KEYS = ("row_cap", "cell_text_limit")      # the report's own limits, numbers that are no business amount


@pytest.fixture
def ac009_clock(on_mongo, monkeypatch):
    """After on_mongo, which sets its own clock on the same name."""
    monkeypatch.setattr("routes.report_exports._now", lambda: AC009_NOW)


def _expense(rid, amount, currency):
    return {"id": rid, "barn_id": BARN, "created_at": "2026-10-05T15:00:00+00:00",
            "updated_at": "2026-10-05T15:00:00+00:00",
            "data": {"vendor": f"{rid} Feed Co", "category": "feed", "amount": amount, "currency": currency,
                     "expense_date": "2026-10-05"}}


async def _seed(db, **invoice):
    await db.barns.insert_one({"id": BARN, "name": "Willow", "status": "active", "timezone": "America/Chicago"})
    await db.invoices.insert_one({**INVOICE, **invoice})
    await db.expenses.insert_many([_expense(*row) for row in EXPENSES])


def _blank(value):
    return value in (None, "")


def _xlsx_sheets(content):
    """{sheet name: [[cell, ...], ...]}: numeric cells as numbers, text cells as text, an absent cell as None, each
    row laid out by its cells' own column letters."""
    zf = zipfile.ZipFile(io.BytesIO(content))
    workbook = zf.read("xl/workbook.xml").decode("utf-8")
    sheets = {}
    for name, number in re.findall(r'<sheet name="([^"]+)" sheetId="(\d+)"', workbook):
        xml = zf.read(f"xl/worksheets/sheet{number}.xml").decode("utf-8")
        assert "<f>" not in xml and "<f " not in xml, name     # no formula (a SUM would be a total)
        rows = []
        for row in re.findall(r"<row [^>]*>(.*?)</row>", xml, flags=re.S):
            cells = {}
            for ref, attrs, body in re.findall(r'<c r="([A-Z]+)\d+"([^>]*?)(?:/>|>(.*?)</c>)', row, flags=re.S):
                column = 0
                for letter in ref:
                    column = column * 26 + ord(letter) - 64
                number_cell = re.search(r"<v>(.*?)</v>", body or "")
                if number_cell and 't="' not in attrs:
                    raw = number_cell.group(1)
                    cells[column - 1] = float(raw) if any(c in raw for c in ".eE") else int(raw)
                else:
                    text = re.search(r"<t[^>]*>(.*?)</t>", body or "", flags=re.S)
                    cells[column - 1] = html.unescape(text.group(1)) if text else None
            rows.append([cells.get(i) for i in range(max(cells) + 1 if cells else 0)])
        sheets[html.unescape(name)] = rows
    return sheets


def _xlsx_table(sheets, name, columns, rows):
    """The sheet holds the header and exactly these rows, cell for cell and type for type: no total row."""
    sheet = sheets[name]
    assert sheet[0] == columns, sheet[0]
    expected = [[None if _blank(row[c]) else row[c] for c in columns] for row in rows]
    got = [r + [None] * (len(columns) - len(r)) for r in sheet[1:]]
    typed = lambda rows: sorted([[(type(v).__name__, v) for v in r] for r in rows], key=lambda r: r[0][1])  # noqa: E731
    assert typed(got) == typed(expected), got


def _pdf_words(content):
    import pymupdf
    return [(n, round(w[1], 1), round(w[0], 1), w[4])
            for n, page in enumerate(pymupdf.open(stream=content, filetype="pdf")) for w in page.get_text("words")]


def _pdf_table(words, title, columns, rows):
    """The PDF section '<title> (N rows)', its header naming the columns in order, then one line per row: each cell
    is read under the column whose header starts where it starts, so a misplaced or relabelled cell shows."""
    lines = {}
    for page, y, x, word in words:
        lines.setdefault((page, y), []).append((x, word))
    keys = sorted(lines)
    text = {key: " ".join(word for _, word in sorted(lines[key])) for key in keys}
    (start,) = [i for i, key in enumerate(keys) if text[key] == f"{title} ({len(rows)} rows)"]
    header = sorted(lines[keys[start + 1]])
    assert [word for _, word in header] == columns, header
    starts = [x for x, _ in header]
    got = []
    for key in keys[start + 2:start + 2 + len(rows)]:
        cells = {}
        for x, word in sorted(lines[key]):
            assert x >= starts[0], (x, word, starts)          # nothing left of the first column
            column = columns[max(i for i, at in enumerate(starts) if at <= x)]
            if column in cells:
                cells[column] = f"{cells[column]} {word}"     # a cell of several words
            else:
                assert x == starts[columns.index(column)], (x, word, starts)   # a cell begins under its header
                cells[column] = word
        got.append(cells)
    expected = [{c: str(row[c]) for c in columns if not _blank(row[c])} for row in rows]
    assert sorted(got, key=lambda r: r["id"]) == sorted(expected, key=lambda r: r["id"]), got
    return text


async def _every_format(api):
    shown = await preview(api, family="finance", **SETTINGS)
    files = {fmt: await export(api, family="finance", fmt=fmt, **SETTINGS) for fmt in ("manifest", "xlsx", "pdf")}
    for response in (shown, *files.values()):
        assert response.status_code == 200, response.text
    return shown.json(), files["manifest"].json(), files["xlsx"].content, files["pdf"].content


def _reconcile(shown, manifest, xlsx, pdf, invoice_row):
    """The source row's projection, the same in the preview, the manifest, the xlsx cells and the PDF table."""
    for body in (shown, manifest):
        assert section(body, "invoices")["columns"] == INVOICE_COLUMNS
        assert section(body, "invoices")["rows"] == [invoice_row]
        assert section(body, "expenses")["columns"] == EXPENSE_COLUMNS
        assert sorted(section(body, "expenses")["rows"], key=lambda r: r["id"]) == EXPENSE_ROWS
        assert section(body, "invoices")["row_count"] == 1 and section(body, "expenses")["row_count"] == 2
        assert body["context"]["generated_at_utc"] == "2026-10-13T22:00:00+00:00"
    sheets = _xlsx_sheets(xlsx)
    _xlsx_table(sheets, "Owner invoices", INVOICE_COLUMNS, [invoice_row])
    _xlsx_table(sheets, "Expenses", EXPENSE_COLUMNS, EXPENSE_ROWS)
    words = _pdf_words(pdf)
    _pdf_table(words, "Owner invoices", INVOICE_COLUMNS, [invoice_row])
    lines = _pdf_table(words, "Expenses", EXPENSE_COLUMNS, EXPENSE_ROWS)
    return sheets, list(lines.values())


def _without_settings(value):
    """The value with the report's own limits taken out, wherever they sit (JSON, or text that quotes it)."""
    if isinstance(value, dict):
        return {k: _without_settings(v) for k, v in value.items() if k not in SETTINGS_KEYS}
    if isinstance(value, list):
        return [_without_settings(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r"[0-9a-f]{16,}", "", value)          # a digest is no amount, though it may hold "80"
        return re.sub(r'"(?:%s)": \d+' % "|".join(SETTINGS_KEYS), "", value)
    return value


def _keys(value):
    """Every key anywhere in the JSON: the names it gives its figures."""
    if isinstance(value, dict):
        return [k for k, v in value.items() for k in (k, *_keys(v))]
    if isinstance(value, list):
        return [k for v in value for k in _keys(v)]
    return []


def _numbers(value):
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [value]
    if isinstance(value, dict):
        return [n for v in value.values() for n in _numbers(v)]
    if isinstance(value, list):
        return [n for v in value for n in _numbers(v)]
    return []


def test_the_ac009_rows_are_the_same_in_the_preview_the_manifest_the_xlsx_and_the_pdf(
        on_mongo, switch_on, ac009_clock):
    async def scenario(db, api, state):
        await _seed(db)
        shown, manifest, xlsx, pdf = await _every_format(api)
        sheets, lines = _reconcile(shown, manifest, xlsx, pdf, SETTLED)
        # The balance reconciles to its source: issued less what the ledger records, in cents and in USD.
        (row,) = section(manifest, "invoices")["rows"]
        assert row["issued_service_amount_cents"] == LEDGER["issued_cents"]
        assert row["recorded_payment_cents"] == sum(e["amount_cents"] for e in LEDGER["entries"])
        assert row["remaining_service_amount_cents"] == LEDGER["issued_cents"] - sum(
            e["amount_cents"] for e in LEDGER["entries"])
        # 70 USD and 10 EUR stay two rows in two currencies, and nothing adds amounts: no 80 (or 8000 cents) in any
        # number, cell or line of any format.
        for body in (shown, manifest):
            everything = _without_settings(body)
            assert not {80, 8000} & set(_numbers(everything)), everything
            assert not EIGHTY.search(json.dumps(everything))
        cells = [_without_settings(str(cell)) for rows in sheets.values() for r in rows for cell in r
                 if cell is not None]
        assert not [c for c in cells if EIGHTY.search(c)]
        assert not [line for line in lines if EIGHTY.search(_without_settings(line))]
        # The basis it states, in every format: the row's payment basis (above), the totals basis, the generation
        # time and the time zone; and no accounting or tax figure is invented.
        context = "\n".join(str(c) for r in sheets["Report context"] for c in r if c is not None)
        for body in (shown, manifest):
            assert body["context"]["totals_basis"] == "Authorized exported selection only"
            assert "no atomic snapshot" in body["context"]["as_of"]
            names = [s["title"] for s in body["sections"]] + [c for s in body["sections"] for c in s["columns"]]
            names += _keys(body)
            assert not [n for n in names if INVENTED.search(str(n))], names
        pdf_text = "\n".join(lines)
        for text in (context, pdf_text):
            assert "Totals: Authorized exported selection only" in text
            assert "no atomic snapshot" in text
            assert "America/Chicago" in text
            assert "2026-10-13" in text
        headers = list(sheets) + [str(c) for rows in sheets.values() if rows for c in rows[0] if c is not None]
        assert not [n for n in headers if INVENTED.search(n)], headers
        assert not INVENTED.search(pdf_text), INVENTED.search(pdf_text)
    on_mongo(scenario)


@pytest.mark.parametrize("attempt, state_name", [
    ({"settlement_status": "processing", "stripe_payment_intent_id": "pi_ac009_pending",     # as the webhook writes it
      "stripe_checkout_session_id": "cs_ac009", "authorized_at": "2026-10-13T21:00:00+00:00"}, "pending_settlement"),
    ({"settlement_status": "awaiting_authorization"}, "pending_settlement"),
    ({"payment_pending": True}, "pending_settlement"),
    ({"stripe_checkout_session_id": "cs_ac009"}, "pending_confirmation"),                    # checkout not yet back
], ids=["processing", "awaiting_authorization", "payment_pending", "checkout_session"])
def test_a_pending_attempt_on_the_invoice_is_not_another_receipt_in_any_format(on_mongo, switch_on, ac009_clock,
                                                                               attempt, state_name):
    """The attempt is pending: what is recorded stays 120 everywhere, and the row says it is pending. Whether the
    remaining balance shows meanwhile is the projection's call (a hold withholds it today; asked on #1701), so it is
    checked only to be the same in every format."""
    async def scenario(db, api, state):
        await _seed(db, **attempt)
        shown, manifest, xlsx, pdf = await _every_format(api)
        (row,) = section(manifest, "invoices")["rows"]
        assert row["recorded_payment_cents"] == 12000
        assert row["issued_service_amount_cents"] == 18000
        assert row["projection_state"] == state_name
        _reconcile(shown, manifest, xlsx, pdf, row)
    on_mongo(scenario)


@pytest.mark.parametrize("change", ["no longer a manager", "now a minor"])
@pytest.mark.parametrize("fmt", ["manifest", "xlsx", "pdf"])
def test_access_changed_between_the_preview_and_the_download_answers_403(on_mongo, switch_on, ac009_clock,
                                                                         monkeypatch, change, fmt):
    async def scenario(db, api, state):
        await _seed(db)
        shown = await preview(api, family="finance", **SETTINGS)
        assert shown.status_code == 200 and section(shown.json(), "invoices")["rows"] == [SETTLED]
        read = []
        from core import report_selection
        select_records = report_selection.select_records

        async def recording(collection, *args, **kwargs):
            read.append(collection.name)
            return await select_records(collection, *args, **kwargs)
        monkeypatch.setattr(report_selection, "select_records", recording)
        assert (await export(api, family="finance", fmt=fmt, **SETTINGS)).status_code == 200
        assert {"invoices", "expenses"} <= set(read)      # the recorder sees what an export reads
        read.clear()
        exported_before = [a for a in on_mongo.audits if a["action"] == "report_export.generated"]
        assert len(exported_before) == 1
        state["user"] = {**MANAGER, "role": "trainer"} if change == "no longer a manager" \
            else {**MANAGER, "minor_status": "minor"}
        refused = await export(api, family="finance", fmt=fmt, **SETTINGS)
        assert refused.status_code == 403, refused.text
        assert refused.headers["content-type"].startswith("application/json")
        assert refused.json()["detail"] == REFUSED    # the report's own check, before any source is read
        for value in ("inv-ac009", "18000", "12000", "6000", "exp-ac009", "Avery"):
            assert value not in refused.text
        assert read == []
        assert [a for a in on_mongo.audits if a["action"] == "report_export.generated"] == exported_before
        again = await preview(api, family="finance", **SETTINGS)
        assert again.status_code == 403 and again.json()["detail"] == REFUSED and read == []
    on_mongo(scenario)
