"""Real dashboard route + canonical journal projection; no app startup/providers."""
import asyncio
from copy import deepcopy
from datetime import date

import httpx
import pytest
from fastapi import FastAPI

from routes.dashboard import build_router


def invoice(identity="partial", **changes):
    return {"id": identity, "barn_id": "barn-a", "owner_id": "owner-a", "status": "open",
            "currency": "USD", "total": 695, "due_date": "2026-11-01", **changes}


def partial_invoice(**changes):
    return invoice(financial_ledger={"version": "invoice-allocation-ledger-v1", "currency": "USD",
        "issued_cents": 69500, "entries": [{"id": "payment-one", "kind": "external_payment",
        "currency": "USD", "amount_cents": 10000, "evidence_reference": "synthetic-evidence"}]}, **changes)


class Cursor:
    def __init__(self, rows): self.rows=rows
    async def to_list(self, length=None): return deepcopy(self.rows if length is None else self.rows[:length])


class Collection:
    def __init__(self, name, db): self.name,self.db=name,db
    async def find_one(self, query, projection=None):
        return {"id": "barn-a", "status": "active", "timezone": "America/Chicago"} if self.name == "barns" else None
    async def count_documents(self, query):
        assert query["barn_id"] == "barn-a"
        return 2 if self.name == "horses" else 1
    def find(self, query, projection=None):
        if self.name == "horses" and set(query) == {"removed_custodian_user_ids"}:
            # FD-27 (#1187): a removal is found in any barn the horse has been in, so this one read isn't barn-scoped.
            # Nobody is removed in this fixture.
            return Cursor([])
        assert query["barn_id"] == "barn-a"
        self.db.reads.append((self.name,deepcopy(query)))
        if self.name == "invoices":
            rows=[r for r in self.db.rows if r["barn_id"] == query["barn_id"]]
            if "credit_for_invoice_id" in query:
                rows=[r for r in rows if r.get("status")=="credit" and r.get("credit_for_invoice_id") in query["credit_for_invoice_id"]["$in"]]
            else: rows=[r for r in rows if r.get("status") in query["status"]["$in"]]
            # Match the endpoint's real projection: original code drops the
            # journal/due-date and must fail the partial-balance expectation.
            if projection and any(v == 1 for v in projection.values()):
                rows=[{k:r[k] for k,v in projection.items() if v == 1 and k in r} for r in rows]
            return Cursor(rows)
        return Cursor([{"wellness_score":70},{"wellness_score":90}])


class DB:
    def __init__(self, rows): self.rows=deepcopy(rows);self.reads=[]
    def __getattr__(self,name):return Collection(name,self)


def read(rows, *, as_of="2026-10-15", role="barn_owner", minor_status="adult"):
    db=DB(rows)
    async def user():return {"id":"synthetic-manager","barn_id":"barn-a","home_barn_id":"barn-a","role":role,"minor_status":minor_status}
    app=FastAPI();app.include_router(build_router(db,user,"synthetic"),prefix="/api")
    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://isolated") as client:
            r=await client.get("/api/dashboard/summary",params={"as_of_date":as_of})
            assert r.status_code==200,r.text
            return r.json()
    return asyncio.run(call()),db


def test_dashboard_uses_remaining_journal_balance_and_does_not_call_future_bills_overdue():
    rows=[partial_invoice(),invoice("old-670",total=670),invoice("old-695",total=695),invoice("other-17",total=17),invoice("guardian-80",total=80)]
    result,db=read(rows)
    assert result["billing_summary"]["outstanding_cents"] == 205700
    assert result["billing_summary"]["outstanding_invoice_count"] == 5
    assert result["overdue_amount"] == 0 and result["overdue_invoices"] == 0
    assert result["billing_summary"]["overdue_cents"] == 0
    assert result["billing_summary"]["status"] == "ready"
    assert result["total_horses"]==2 and result["avg_wellness"]==80
    assert db.rows==rows


def test_due_today_is_not_past_due_and_local_day_is_explicit():
    result,_=read([partial_invoice()],as_of="2026-11-01")
    assert result["billing_summary"]["as_of_date"]=="2026-11-01"
    assert result["overdue_invoices"]==0
    result,_=read([partial_invoice()],as_of="2026-11-02")
    assert result["overdue_invoices"]==1 and result["overdue_amount"]==595
    assert result["billing_summary"]["overdue_cents"]==59500


def test_recorded_overdue_status_does_not_replace_current_aging_or_count_other_records():
    result,_=read([partial_invoice(status="overdue"),invoice("draft",status="draft"),invoice("paid",status="paid"),invoice("elsewhere",barn_id="barn-b")])
    assert result["billing_summary"]["outstanding_invoice_count"]==1
    assert result["overdue_amount"]==0 and result["overdue_invoices"]==0


@pytest.mark.parametrize("changes",[{"amount_remaining":12},{"currency":"EUR"},{"due_date":"2026-02-30"},{"due_date":None},{"settlement_status":"processing"},{"total":True}])
def test_held_or_malformed_records_never_become_zero_or_original_gross_total(changes):
    result,_=read([partial_invoice(),invoice("held",**changes)])
    p=result["billing_summary"]
    assert p["status"]=="review_required" and p["review_required_count"]==1
    assert p["outstanding_cents"] is None and p["overdue_cents"] is None
    assert result["overdue_amount"] is None and result["overdue_invoices"] is None


def test_linked_unallocated_credit_and_duplicate_identity_hold_the_summary():
    credit=invoice("credit",status="credit",total=-5,credit_for_invoice_id="partial")
    for rows in [[partial_invoice(),credit],[partial_invoice(),partial_invoice()]]:
        result,_=read(rows)
        assert result["billing_summary"]["status"]=="review_required"
        assert result["billing_summary"]["outstanding_cents"] is None


def test_distinct_program_invoices_do_not_enter_facility_balance():
    program=invoice("program",issuer_kind="trainer_program",trainer_program_id="program-1")
    result,_=read([partial_invoice(),program])
    assert result["billing_summary"]["outstanding_cents"]==59500
    assert result["billing_summary"]["outstanding_invoice_count"]==1


def test_empty_zero_and_overflow_or_truncation_are_distinct():
    for rows in [[],[invoice(total=0)]]:
        result,_=read(rows);p=result["billing_summary"]
        assert p["status"]=="ready" and p["outstanding_cents"]==0 and p["outstanding_invoice_count"]==0
    for rows in [[invoice("a",total="50000000000000.00"),invoice("b",total="50000000000000.00")], [invoice(str(i),total=1) for i in range(1001)]]:
        result,_=read(rows);p=result["billing_summary"]
        assert p["status"]=="review_required" and p["outstanding_cents"] is None


@pytest.mark.parametrize("role,status",[("barn_owner","minor_13_to_17"),("barn_manager","unknown"),("horse_owner","adult"),("trainer","adult")])
def test_existing_financial_authority_is_not_expanded(role,status):
    result,db=read([partial_invoice()],role=role,minor_status=status)
    assert result["billing_summary"]["status"]=="not_authorized"
    assert result["billing_summary"]["outstanding_cents"]==0
    assert result["overdue_amount"]==0
    assert not any(name=="invoices" for name,_ in db.reads)
    assert result["total_horses"]==2


def test_absent_due_date_is_a_review_hold_not_a_route_error():
    row=partial_invoice();row.pop("due_date")
    result,_=read([row])
    assert result["billing_summary"]["status"]=="review_required"
    assert result["billing_summary"]["outstanding_cents"] is None


def test_only_the_disputed_part_of_a_dispute_raised_before_the_due_date_leaves_overdue(monkeypatch):
    """Founder, 11 Nov: the disputed part of a dispute raised on or before the due date is counted on its own, never
    with overdue; the undisputed rest of a past-due invoice is still overdue ("Disputed part only")."""
    import core.invoice_disputes as disputes
    async def holds(db, ids):
        return {"in-time": {"cents": 20000, "opened_at": "2026-10-30T15:00:00+00:00"},
                "whole": {"cents": 59500, "opened_at": "2026-10-30T15:00:00+00:00"},
                "late": {"cents": 20000, "opened_at": "2026-11-03T15:00:00+00:00"}}
    monkeypatch.setattr(disputes, "dispute_holds", holds)
    rows = [partial_invoice(id=i) for i in ("in-time", "whole", "late", "plain")]
    result, _ = read(rows, as_of="2026-11-05")
    summary = result["billing_summary"]
    assert (summary["disputed_in_time_invoice_count"], summary["disputed_in_time_cents"]) == (2, 20000 + 59500)
    # In time but partly disputed: its undisputed 39500 is overdue. Wholly disputed in time: not overdue at all.
    # The late dispute stays overdue for its undisputed share, as before; the plain one is overdue in full.
    assert summary["overdue_invoice_count"] == 3 and summary["overdue_cents"] == 39500 + 39500 + 59500
    assert result["overdue_invoices"] == 3
    # The totals still add up: every outstanding cent is overdue, disputed in time, or the late dispute's own share
    # (set aside under BPF-REQ-053), counted once.
    assert summary["outstanding_cents"] == 4 * 59500
    assert summary["outstanding_cents"] == summary["overdue_cents"] + summary["disputed_in_time_cents"] + 20000
