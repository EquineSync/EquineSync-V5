"""FF-37-R014 (a) (#1701, the lead's Q1 answer B in 7903550517): the report export names a payment attempt still
pending on an owner invoice's row, in two new columns, only with ``COMMS_FEATURES=report_pending_attempts``.

The balance column keeps its meaning: it stays empty while any hold stands. Only a held bill whose hold is a payment
attempt not yet received gets the columns. ``payment_attempt`` reads ``pending``, and
``confirmed_remaining_service_amount_cents`` is what remains after confirmed payments only, as the Money Summary reads
both (FF-37-R009 PR 2). With the switch off, nothing changes, and the QuickBooks export doesn't change either way.

The first tests run the export router on an in-memory store (test_report_exports). The last ones reconcile the
columns from the source row through the preview to every download, on real MongoDB
(test_ff37_r014_finance_evidence). Numbers are fixture arithmetic only.
"""
from copy import deepcopy

import pytest

from test_backlog_financial_boundary import (
    EVIDENCE, LEFT_BEHIND, OTHER_HOLDS, PENDING_ATTEMPTS, ac009, claim, invoice, with_stripe)
from test_backlog_financial_boundary import call as backlog_call
from test_backlog_financial_boundary import dashboard
from test_backlog_financial_boundary import row as dashboard_row
from test_ff37_r014_finance_evidence import (  # noqa: F401 -- the on_mongo and ac009_clock fixtures
    EXPENSE_COLUMNS, EXPENSE_ROWS, LEDGER, _pdf_table, _pdf_words, _seed, _xlsx_sheets,
    _xlsx_table, ac009_clock, on_mongo)
from test_ff37_report_settings import export, preview, section
from test_report_exports import (  # noqa: F401 -- the in-memory cursor protocol fixture (autouse)
    ADMIN, _client, _db, _native_report_cursor_protocol)

FIELDS = ("payment_attempt", "confirmed_remaining_service_amount_cents")
ON = "report_pending_attempts"


@pytest.fixture(autouse=True)
def no_external_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


@pytest.fixture
def off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)


def here(*bills):
    """The Money Summary fixtures' bills, in the export harness's barn."""
    return [{**deepcopy(b), "barn_id": "barn-1"} for b in bills]


def released(*bills, fmt="manifest", body=None):
    db = _db()
    db.invoices.rows = here(*bills)
    before = deepcopy(db.invoices.rows)
    response = _client(db, ADMIN).post("/api/reports/families/finance/export", json={"format": fmt, **(body or {})})
    assert db.invoices.rows == before          # the export writes nothing to a bill
    return response


def invoices_section(response):
    return next(s for s in response.json()["sections"] if s["title"] == "Owner invoices")


def export_row(response, identity="inv-ac009"):
    return next(r for r in invoices_section(response)["rows"] if r.get("id") == identity)


def blank(value):
    return value in (None, "")


# --- off: nothing changes -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["manifest", "xlsx", "pdf"])
def test_off_the_export_never_reads_the_new_rule_and_has_neither_column(off, monkeypatch, fmt):
    def never(*args, **kwargs):
        raise AssertionError("read while the switch is off")
    monkeypatch.setattr("core.report_pending_attempts.with_columns", never)
    response = released(ac009(**PENDING_ATTEMPTS["processing"]), fmt=fmt)
    assert response.status_code == 200, response.text
    if fmt == "manifest":
        assert not set(FIELDS) & set(invoices_section(response)["columns"])
        assert blank(export_row(response).get("remaining_service_amount_cents"))
    else:
        assert not any(field.encode() in response.content for field in FIELDS)


# --- on: a pending attempt gets both columns, as the Money Summary reads it ----------------------------------------

@pytest.mark.parametrize("attempt", PENDING_ATTEMPTS.values(), ids=PENDING_ATTEMPTS.keys())
def test_a_pending_attempt_gets_both_columns_as_the_money_summary_reads_it(on, attempt):
    response = released(ac009(**attempt))
    assert response.status_code == 200, response.text
    row = export_row(response)
    assert row.get("payment_attempt") == "pending"
    assert row.get("confirmed_remaining_service_amount_cents") == 6000
    # The balance column keeps its meaning: still empty while held, and the hold is still named.
    assert blank(row.get("remaining_service_amount_cents")) and row.get("collection_hold")
    assert row.get("recorded_payment_cents") == 12000 and row.get("issued_service_amount_cents") == 18000
    # The same bill on the Money Summary.
    summary = dashboard_row(dashboard(ac009(**attempt)))
    assert row.get("payment_attempt") == summary.get("payment_attempt")
    assert row.get(FIELDS[1]) == summary.get(FIELDS[1])


def test_a_bill_with_no_ledger_has_its_issued_amount_remaining(on):
    legacy = invoice("legacy", total=60, financial_ledger=None, stripe_checkout_session_id="cs_legacy")
    row = export_row(released(legacy), "legacy")
    assert row.get("payment_attempt") == "pending"
    assert row.get("confirmed_remaining_service_amount_cents") == 6000
    assert blank(row.get("remaining_service_amount_cents"))


# --- on: every other row is as it was -------------------------------------------------------------------------------

NOT_PENDING = {
    **{f"hold-{key}": make for key, make in OTHER_HOLDS.items()},
    **{f"left-{key}": (lambda left=left: [ac009(**left)]) for key, left in LEFT_BEHIND.items()},
    **{f"claim-{kind}": (lambda kind=kind: [ac009(financial_command=claim(kind), financial_revision=1)])
       for kind in ("void", "credit", "record_refund", "processor_refund", "allocation")},
    # A held bill whose money evidence names a second currency, or can't be read: its remaining figure is in doubt.
    **{f"evidence-{key}": (lambda make=make: [make()]) for key, make in EVIDENCE.items()},
    "a_refund_on_a_bill_with_no_ledger": lambda: [invoice(
        "inv-ac009", total=60, financial_ledger=None, stripe_checkout_session_id="cs_ac009",
        refunds=[{"id": "re-1", "currency": "USD", "amount": 10}])],
    "a_paid_bill_still_settling": lambda: [ac009(status="paid", settlement_status="processing")],
    "no_hold": lambda: [ac009()],
}


@pytest.mark.parametrize("bills", NOT_PENDING.values(), ids=NOT_PENDING.keys())
def test_every_other_row_gets_neither_column(on, bills):
    made = bills()
    response = released(*made)
    assert response.status_code == 200, response.text
    for row in invoices_section(response)["rows"]:
        assert blank(row.get("payment_attempt")) and blank(row.get("confirmed_remaining_service_amount_cents")), row
    # The same bills read the same on the Money Summary: no attempt pending.
    summary = dashboard(*made)
    assert not any(r.get("payment_attempt") for r in summary["invoice_rows"])


def test_a_duplicated_bill_is_never_labelled(on):
    response = released(ac009(**PENDING_ATTEMPTS["processing"]), ac009(**PENDING_ATTEMPTS["processing"]))
    rows = invoices_section(response)["rows"]
    assert len(rows) == 2
    assert all("Duplicate invoice" in r.get("collection_hold", "") for r in rows)
    assert all(blank(r.get("payment_attempt")) and blank(r.get("confirmed_remaining_service_amount_cents"))
               for r in rows)


def test_a_bill_sharing_its_id_with_a_trainer_programs_bill_is_never_labelled(on):
    """The program's bill never enters the facility export, but the two can't be told apart by id, so neither is read
    as pending, as on the Money Summary, which reads every stored bill with that id."""
    program = ac009(issuer_kind="trainer_program", trainer_program_id="program-1", **with_stripe())
    bills = (ac009(**with_stripe()), program)
    rows = invoices_section(released(*bills))["rows"]
    assert [r.get("id") for r in rows] == ["inv-ac009"]
    assert blank(rows[0].get("payment_attempt")) and blank(rows[0].get(FIELDS[1])), rows[0]
    assert rows[0].get("collection_hold")
    assert not dashboard_row(dashboard(*bills)).get("payment_attempt")


def test_in_a_mixed_export_only_the_pending_row_carries_them_cell_for_cell(on):
    bills = (ac009(**PENDING_ATTEMPTS["processing"]), ac009("inv-clear"),
             ac009("inv-review", financial_command=claim("credit"), financial_revision=1))
    manifest = released(*bills)
    section_ = invoices_section(manifest)
    assert set(FIELDS) <= set(section_["columns"])
    rows = {r["id"]: r for r in section_["rows"]}
    assert (rows["inv-ac009"].get("payment_attempt"), rows["inv-ac009"].get(FIELDS[1])) == ("pending", 6000)
    assert rows["inv-clear"].get("remaining_service_amount_cents") == 6000
    for other in ("inv-clear", "inv-review"):
        assert blank(rows[other].get("payment_attempt")) and blank(rows[other].get(FIELDS[1])), rows[other]
    # The workbook says the same, under the same headers.
    sheet = _xlsx_sheets(released(*bills, fmt="xlsx").content)["Owner invoices"]
    header = sheet[0]
    cells = {r[header.index("id")]: dict(zip(header, r + [None] * (len(header) - len(r)))) for r in sheet[1:]}
    assert (cells["inv-ac009"]["payment_attempt"], cells["inv-ac009"][FIELDS[1]]) == ("pending", 6000)
    assert blank(cells["inv-ac009"]["remaining_service_amount_cents"])
    for other in ("inv-clear", "inv-review"):
        assert blank(cells[other]["payment_attempt"]) and blank(cells[other][FIELDS[1]]), cells[other]


# --- on: the other exports don't change -----------------------------------------------------------------------------

def test_provider_invoices_are_as_they_were(monkeypatch):
    def provider_rows():
        db = _db()
        db.provider_invoices.rows = [{"id": "provider-one", "barn_id": "barn-1", "provider_user_id": "provider",
                                      "total": 100, "currency": "USD", "status": "open",
                                      "settlement_status": "processing", "stripe_checkout_session_id": "cs_p"}]
        response = _client(db, ADMIN).post("/api/reports/families/provider/export", json={"format": "manifest"})
        return next(s for s in response.json()["sections"] if s["title"] == "Provider invoices")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    before = provider_rows()
    monkeypatch.setenv("COMMS_FEATURES", ON)
    after = provider_rows()
    assert after["columns"] == before["columns"] and after["rows"] == before["rows"]
    assert not set(FIELDS) & set(after["columns"])


@pytest.mark.parametrize("attempt", ["processing", "checkout_claimed_before_stripe_answered"])
def test_the_quickbooks_export_is_the_same_with_the_switch_on(monkeypatch, attempt):
    rows = {"invoices": [ac009(**PENDING_ATTEMPTS[attempt]), invoice("clear")], "expenses": []}
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    before, _ = backlog_call("/integrations/quickbooks/export", method="POST", body={}, rows=rows)
    monkeypatch.setenv("COMMS_FEATURES", ON)
    after, _ = backlog_call("/integrations/quickbooks/export", method="POST", body={}, rows=rows)
    assert (after.status_code, after.content) == (before.status_code, before.content)
    assert not any(field.encode() in after.content for field in FIELDS)


# --- the column chooser (FF-37-R002, report_settings) ---------------------------------------------------------------

CHOSEN = {"columns": {"invoices": ["id", "collection_hold", *FIELDS]}}


def test_the_chooser_offers_the_columns_only_while_the_switch_is_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")
    refused = released(ac009(**PENDING_ATTEMPTS["processing"]), body=CHOSEN)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "payment_attempt is not a column this report can show for invoices."
    monkeypatch.setenv("COMMS_FEATURES", f"report_settings,{ON}")
    chosen = released(ac009(**PENDING_ATTEMPTS["processing"]), body=CHOSEN)
    assert chosen.status_code == 200, chosen.text
    assert invoices_section(chosen)["columns"] == CHOSEN["columns"]["invoices"]
    (row,) = invoices_section(chosen)["rows"]
    assert (row.get("payment_attempt"), row.get(FIELDS[1])) == ("pending", 6000) and row.get("collection_hold")


# --- real MongoDB: from the source row to the preview and every download --------------------------------------------

# Few enough columns that the PDF prints each header whole (a wide table shortens them), so its cells can be read
# under their headers.
COLUMNS = ["id", "remaining_service_amount_cents", "projection_state", *FIELDS]
SETTINGS = {"columns": {"invoices": COLUMNS, "expenses": EXPENSE_COLUMNS}}


@pytest.fixture
def both_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", f"report_settings,{ON}")


async def _every_format(api):
    shown = await preview(api, family="finance", **SETTINGS)
    files = {fmt: await export(api, family="finance", fmt=fmt, **SETTINGS) for fmt in ("manifest", "xlsx", "pdf")}
    for response in (shown, *files.values()):
        assert response.status_code == 200, response.text
    return shown.json(), files["manifest"].json(), files["xlsx"].content, files["pdf"].content


def _reconcile(shown, manifest, xlsx, pdf, invoice_row):
    for body in (shown, manifest):
        assert section(body, "invoices")["columns"] == COLUMNS
        assert section(body, "invoices")["rows"] == [invoice_row]
        assert sorted(section(body, "expenses")["rows"], key=lambda r: r["id"]) == EXPENSE_ROWS
    _xlsx_table(_xlsx_sheets(xlsx), "Owner invoices", COLUMNS, [invoice_row])
    _pdf_table(_pdf_words(pdf), "Owner invoices", COLUMNS, [invoice_row])


@pytest.mark.parametrize("attempt", [
    {"settlement_status": "processing", "stripe_payment_intent_id": "pi_ac009_pending",
     "stripe_checkout_session_id": "cs_ac009", "authorized_at": "2026-10-13T21:00:00+00:00"},
    {"settlement_status": "awaiting_authorization"},
    {"payment_pending": True},
    {"stripe_checkout_session_id": "cs_ac009"},
], ids=["processing", "awaiting_authorization", "payment_pending", "checkout_session"])
def test_a_pending_row_reconciles_from_its_source_to_the_preview_and_every_download(on_mongo, both_on, ac009_clock,
                                                                                    attempt):
    async def scenario(db, api, state):
        await _seed(db, **attempt)
        shown, manifest, xlsx, pdf = await _every_format(api)
        (row,) = section(manifest, "invoices")["rows"]
        # What remains after confirmed payments: issued less what the ledger records. The balance stays empty.
        assert row.get("confirmed_remaining_service_amount_cents") == LEDGER["issued_cents"] - sum(
            e["amount_cents"] for e in LEDGER["entries"])
        assert row.get("payment_attempt") == "pending"
        assert blank(row.get("remaining_service_amount_cents"))
        _reconcile(shown, manifest, xlsx, pdf, row)
        stored = await db.invoices.find_one({"id": "inv-ac009"}, {"_id": 0})
        assert not set(FIELDS) & set(stored)               # nothing is written to the bill
    on_mongo(scenario)


def test_a_settled_row_keeps_its_balance_and_gets_neither_column(on_mongo, both_on, ac009_clock):
    async def scenario(db, api, state):
        await _seed(db)
        shown, manifest, xlsx, pdf = await _every_format(api)
        (row,) = section(manifest, "invoices")["rows"]
        assert row.get("remaining_service_amount_cents") == 6000
        assert blank(row.get("payment_attempt")) and blank(row.get("confirmed_remaining_service_amount_cents"))
        _reconcile(shown, manifest, xlsx, pdf, row)
    on_mongo(scenario)
