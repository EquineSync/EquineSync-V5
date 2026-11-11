"""Invoice disputes and unauthorized-payment reports on barn and trainer invoices
(FF-34-R005, slice C2; lead, 1 Nov 2026).

A payer opens an **invoice dispute** (they disagree with a charge) or an **unauthorized-payment
report** (they say a payment was not theirs) on named lines of an invoice in the ``invoices``
collection, with the amount they dispute per line, a reason and evidence references. Kept apart
from chargebacks, which the processor opens (core/chargeback_intake.py), and linkable to them
(BPF-REQ-052). Rows go into the one dispute store (core/dispute_cases.py, Providers) under its row
contract (core/dispute_case_contract.py), never looking like Providers' own rows: ``source`` is
"barn_invoice", the invoice is ``barn_invoice_id`` and the lines ``disputed_lines`` (not the bare
``invoice_id``/``lines``/``protective_hold`` Providers' holds and routes read; agreed 1 Nov).

**The hold** (lead, 1 Nov). While a case is open its disputed amount is left out of overdue aging
and the overdue totals; the undisputed remainder still ages and stays owed (BPF-REQ-053). Both
sides see the invoice is disputed, in neutral words (BPF-REQ-056; "Disputed" on screen, founder 9 Nov). Paying is never blocked:
the payer may still pay the invoice in full. Nothing is automatic: no lesson, welfare, record or
ledger effect, no refund, no liability decided.

**Who.** The invoice's payer (its owner, who can read it as a personal bill) opens, adds evidence
and may withdraw. The issuer responds and closes it with an outcome: no change, or adjusted, linked
to an adjustment entry recorded on the invoice after the case opened (FF-34-R001: credit, discount,
reversal, refund). A trainer's invoice's issuer is the trainer; any other invoice's is the barn,
meaning whoever holds its invoice authority when they act (core/chargeback_intake.barn_billing_
authority). An **unauthorized-payment report** is a claim against the issuer's own charge, possibly
from a compromised account, so the issuer is not its only judge: it also opens a platform review
(``invoice_dispute_reviews``), and a platform admin may close it too (lead, 1 Nov).

Behind ``FINANCE_FEATURES=invoice_disputes``.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import finance_features

logger = logging.getLogger("equinesync.invoice_disputes")

FEATURE = finance_features.INVOICE_DISPUTES
SOURCE = "barn_invoice"
KINDS = ("invoice_dispute", "unauthorized_payment_report")
REVIEWS = "invoice_dispute_reviews"
OPEN = ("submitted", "under_review")
OUTCOMES = ("no_change", "adjusted")
ADJUSTMENT_KINDS = ("credit", "discount", "reversal", "external_refund", "processor_refund")
DISPUTABLE_STATUSES = ("open", "overdue", "paid", "partially_refunded", "refunded")
MAX_EVIDENCE = 10
LABELS = {"invoice_dispute": "an invoice dispute", "unauthorized_payment_report": "an unauthorized-payment report"}


def enabled(env=None) -> bool:
    return finance_features.enabled(FEATURE, env)


def require_enabled() -> None:
    if not enabled():
        raise HTTPException(404, "Not found")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, *, minimum: int, maximum: int, what: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not minimum <= len(text) <= maximum:
        raise HTTPException(422, f"Enter {what} ({minimum} to {maximum} characters)")
    return text


async def ensure_indexes(db) -> None:
    from core import dispute_cases
    await dispute_cases.ensure_indexes(db)
    # One open case per invoice line, so holds never stack, even for concurrent requests.
    await db[dispute_cases.COLLECTION].create_index(
        [("barn_invoice_id", 1), ("disputed_lines.index", 1)], unique=True,
        partialFilterExpression={"barn_invoice_hold": True}, name="dispute_cases_one_barn_invoice_line_hold")


def _trainer_invoice(invoice: Dict[str, Any]) -> bool:
    return invoice.get("created_by_role") == "trainer"


def _respondent(invoice: Dict[str, Any]) -> str:
    return invoice["created_by_user_id"] if _trainer_invoice(invoice) else f"barn:{invoice.get('barn_id') or 'primary'}"


async def issuer_people(db, invoice: Dict[str, Any]) -> List[str]:
    """Who answers for this invoice now: the trainer, or the barn's current invoice authority."""
    if _trainer_invoice(invoice):
        return [invoice["created_by_user_id"]] if invoice.get("created_by_user_id") else []
    from core.chargeback_intake import barn_billing_authority
    return await barn_billing_authority(db, invoice.get("barn_id") or "primary")


def _line_cents(invoice: Dict[str, Any]) -> List[Optional[int]]:
    from core.billing_projection import cents
    out: List[Optional[int]] = []
    for item in invoice.get("items") or []:
        try:
            out.append(cents((item or {}).get("amount")))
        except ValueError:
            out.append(None)
    return out


def _lines(invoice: Dict[str, Any], requested: Any) -> List[Dict[str, Any]]:
    if not isinstance(requested, list) or not requested:
        raise HTTPException(422, "Name at least one invoice line and the amount you dispute on it")
    amounts, items, seen, lines = _line_cents(invoice), invoice.get("items") or [], set(), []
    for line in requested:
        index, cents_ = (line or {}).get("index"), (line or {}).get("amount_cents")
        if type(index) is not int or not 0 <= index < len(amounts) or index in seen:
            raise HTTPException(422, "Each disputed line must be a different line of this invoice")
        if amounts[index] is None or type(cents_) is not int or not 0 < cents_ <= amounts[index]:
            raise HTTPException(422, "A disputed amount must be more than zero and no more than the line's amount")
        seen.add(index)
        item = items[index] or {}
        lines.append({"index": index, "amount_cents": cents_, "line_cents": amounts[index],
                      "label": str(item.get("description") or item.get("label") or f"Line {index + 1}")[:200]})
    return sorted(lines, key=lambda line: line["index"])


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    """What either side reads: the case, never the payer's payment method or anything beyond the
    invoice they both already see."""
    keys = ("id", "kind", "status", "barn_invoice_id", "disputed_lines", "claimed_amount_cents", "reason",
            "evidence", "responses", "outcome", "platform_review", "created_at", "updated_at", "closed_at",
            "closed_by_role", "withdrawn_at", "version")
    return {key: row.get(key) for key in keys}


async def open_case(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The payer opens a case on named lines. The caller has established the invoice is theirs."""
    from pymongo.errors import DuplicateKeyError
    from core import dispute_cases
    from core.dispute_case_contract import validate_row
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, "Choose an invoice dispute or an unauthorized-payment report")
    if invoice.get("status") not in DISPUTABLE_STATUSES:
        raise HTTPException(409, "This invoice cannot be disputed in its current state")
    lines = _lines(invoice, body.get("lines"))
    reason = _text(body.get("reason"), minimum=3, maximum=1000, what="what you disagree with")
    references = body.get("evidence_references") or []
    if not isinstance(references, list) or len(references) > MAX_EVIDENCE:
        raise HTTPException(422, f"Add at most {MAX_EVIDENCE} evidence references")
    at = _now()
    evidence = [{"reference": _text(ref, minimum=1, maximum=500, what="an evidence reference"), "added_by": "payer", "at": at}
                for ref in references]
    if not await issuer_people(db, invoice):
        raise HTTPException(409, "Nobody can answer for this invoice right now; contact the barn directly.")
    await ensure_indexes(db)
    case_id = f"invdispute-{uuid.uuid4().hex}"
    row = {"id": case_id, "kind": kind, "status": "submitted", "version": 1, "source": SOURCE,
           "opened_by": user["id"], "respondent_user_id": _respondent(invoice),
           **({} if _trainer_invoice(invoice) else {"respondent_barn_id": invoice.get("barn_id") or "primary"}),
           "barn_id": invoice.get("barn_id") or "primary", "barn_invoice_id": invoice["id"], "payer_user_id": user["id"],
           "disputed_lines": lines, "claimed_amount_cents": sum(line["amount_cents"] for line in lines),
           "reason": reason, "barn_invoice_hold": True,
           "links": [{"type": "invoice", "id": invoice["id"], "verified": True, "asserted_by": "payer"}],
           "evidence": evidence, "responses": [], "information_requests": [], "outcome": None,
           "events": [{"type": "opened", "actor": "payer", "at": at}], "created_at": at, "updated_at": at}
    validate_row(row)
    try:
        await db[dispute_cases.COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, "One of those lines already has an open dispute")
    if kind == "unauthorized_payment_report":
        await db[REVIEWS].update_one({"_id": case_id}, {"$setOnInsert": {
            "case_id": case_id, "barn_invoice_id": invoice["id"], "barn_id": row["barn_id"], "state": "needs_review",
            "claimed_amount_cents": row["claimed_amount_cents"], "created_at": at}}, upsert=True)
    await _notify(db, row, invoice, to="issuer", event="opened")
    return view(row)


async def _current(db, case_id: str) -> Dict[str, Any]:
    from core import dispute_cases
    row = await db[dispute_cases.COLLECTION].find_one({"id": case_id, "source": SOURCE}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Dispute not found")
    return row


async def _apply(db, row: Dict[str, Any], update: Dict[str, Any]) -> Dict[str, Any]:
    from core import dispute_cases
    changed = await db[dispute_cases.COLLECTION].update_one(
        {"id": row["id"], "version": row["version"], "status": {"$in": list(OPEN)}}, {**update, "$inc": {"version": 1}})
    if changed.matched_count != 1:
        raise HTTPException(409, "This dispute changed; review its current state")
    return await _current(db, row["id"])


async def payer_case(db, user: Dict[str, Any], case_id: str) -> Dict[str, Any]:
    row = await _current(db, case_id)
    if row.get("payer_user_id") != user.get("id"):
        raise HTTPException(404, "Dispute not found")
    return row


async def add_evidence(db, user: Dict[str, Any], case_id: str, reference: Any) -> Dict[str, Any]:
    """The payer adds an evidence reference while the case is open, or while a report the issuer
    resolved is still under platform review (lead, 1 Nov): the platform sees it, nothing reopens,
    and once the review closes no more is taken."""
    row = await payer_case(db, user, case_id)
    if len(row.get("evidence") or []) >= MAX_EVIDENCE * 3:
        raise HTTPException(409, "This dispute holds as much evidence as it can")
    at = _now()
    entry = {"reference": _text(reference, minimum=1, maximum=500, what="an evidence reference"), "added_by": "payer", "at": at}
    update = {"$push": {"evidence": entry, "events": {"type": "evidence", "actor": "payer", "at": at}}, "$set": {"updated_at": at}}
    if row.get("status") == "resolved" and row.get("kind") == "unauthorized_payment_report":
        return view(await _add_evidence_under_review(db, row, update))
    return view(await _apply(db, row, update))


async def _add_evidence_under_review(db, row: Dict[str, Any], update: Dict[str, Any]) -> Dict[str, Any]:
    from core import dispute_cases
    if (row.get("closed_by_role") != "issuer" or row.get("platform_review") or row.get("withdrawn_at")
            or await _review_state(db, row) != "needs_review"):
        raise HTTPException(409, "This report is no longer under review")
    changed = await db[dispute_cases.COLLECTION].update_one(
        {"id": row["id"], "version": row["version"], "status": "resolved", "closed_by_role": "issuer",
         "platform_review": None, "withdrawn_at": None},
        {**update, "$inc": {"version": 1}})
    if changed.matched_count != 1:
        raise HTTPException(409, "This dispute changed; review its current state")
    return await _current(db, row["id"])


async def withdraw(db, user: Dict[str, Any], case_id: str) -> Dict[str, Any]:
    row = await payer_case(db, user, case_id)
    at = _now()
    if row.get("status") == "resolved" and row.get("kind") == "unauthorized_payment_report":
        return view(await _withdraw_under_review(db, row, at))
    done = await _apply(db, row, {"$set": {"status": "withdrawn", "barn_invoice_hold": False, "closed_at": at,
                                           "closed_by_role": "payer", "updated_at": at},
                                  "$push": {"events": {"type": "withdrawn", "actor": "payer", "at": at}}})
    await _close_review(db, row, at, by="payer_withdrew")
    return view(done)


async def _review_state(db, row: Dict[str, Any]) -> Optional[str]:
    """The report's review state. A report recorded without its review (a failure between the two
    writes when it opened) gets one now, so its hold can still be lifted."""
    await db[REVIEWS].update_one({"_id": row["id"]}, {"$setOnInsert": {
        "case_id": row["id"], "barn_invoice_id": row["barn_invoice_id"], "barn_id": row.get("barn_id"),
        "state": "needs_review", "claimed_amount_cents": row.get("claimed_amount_cents"), "created_at": row["created_at"]}},
        upsert=True)
    review = await db[REVIEWS].find_one({"_id": row["id"]}, {"_id": 0, "state": 1})
    return (review or {}).get("state")


async def _withdraw_under_review(db, row: Dict[str, Any], at: str) -> Dict[str, Any]:
    """The payer withdraws a report the issuer already resolved while its platform review is open:
    the issuer's outcome stays, the hold lifts and the review closes. A retry after a stop part-way
    finishes the recorded withdrawal."""
    from core import dispute_cases
    if await _review_state(db, row) != "needs_review":
        raise HTTPException(409, "This report is no longer under review")
    if not row.get("withdrawn_at"):
        changed = await db[dispute_cases.COLLECTION].update_one(
            {"id": row["id"], "version": row["version"], "status": "resolved", "platform_review": None,
             "barn_invoice_hold": True},
            {"$set": {"barn_invoice_hold": False, "withdrawn_at": at, "updated_at": at}, "$inc": {"version": 1},
             "$push": {"events": {"type": "withdrawn", "actor": "payer", "at": at}}})
        if changed.matched_count != 1:
            raise HTTPException(409, "This dispute changed; review its current state")
    else:
        at = row["withdrawn_at"]
    await _close_review(db, row, at, by="payer_withdrew")
    return await _current(db, row["id"])


async def issuer_case(db, case_id: str, invoice: Dict[str, Any]) -> Dict[str, Any]:
    row = await _current(db, case_id)
    if row.get("barn_invoice_id") != invoice.get("id"):
        raise HTTPException(404, "Dispute not found")
    return row


async def respond(db, user: Dict[str, Any], invoice: Dict[str, Any], case_id: str, message: Any) -> Dict[str, Any]:
    """The issuer answers; the case moves under review. The caller has checked issuer authority."""
    row = await issuer_case(db, case_id, invoice)
    at = _now()
    entry = {"message": _text(message, minimum=3, maximum=2000, what="a response"), "by_user_id": user["id"], "at": at}
    done = await _apply(db, row, {"$push": {"responses": entry, "events": {"type": "responded", "actor": "issuer", "at": at}},
                                  "$set": {"status": "under_review", "updated_at": at}})
    await _notify(db, done, invoice, to="payer", event="responded")
    return view(done)


def _adjustment(invoice: Dict[str, Any], row: Dict[str, Any], entry_id: Any) -> Dict[str, Any]:
    entry = next((e for e in (invoice.get("financial_ledger") or {}).get("entries", []) if e.get("id") == entry_id), None)
    if (not entry or entry.get("kind") not in ADJUSTMENT_KINDS
            or not isinstance(entry.get("recorded_at"), str) or entry["recorded_at"] < row["created_at"]):
        raise HTTPException(409, "Link an adjustment recorded on this invoice after the dispute was opened")
    return {"entry_id": entry["id"], "kind": entry["kind"], "amount_cents": entry.get("amount_cents")}


async def close(db, user: Dict[str, Any], invoice: Dict[str, Any], case_id: str, body: Dict[str, Any], *,
                by: str = "issuer") -> Dict[str, Any]:
    """Close with an outcome. ``by`` is "issuer" (authority checked by the caller) or "platform"
    (a platform admin, for an unauthorized-payment report only).

    The issuer is never the sole judge of an unauthorized-payment report (lead, 1 Nov): its close
    resolves the case but leaves the platform review open, and only a platform admin closes that.
    The overdue hold on a report lifts only when that review closes or the payer withdraws, never on
    the issuer's close alone; an ordinary dispute, which has no review, lifts it on the issuer's close."""
    row = await issuer_case(db, case_id, invoice)
    if by == "platform" and row.get("kind") != "unauthorized_payment_report":
        raise HTTPException(403, "A platform review closes only an unauthorized-payment report")
    result = body.get("outcome")
    if result not in OUTCOMES:
        raise HTTPException(422, "Choose no change or adjusted")
    note = _text(body.get("note"), minimum=3, maximum=2000, what="a note for the payer")
    at = _now()
    outcome = {"result": result, "note": note, "by_user_id": user["id"], "by": by, "at": at,
               **({"adjustment": _adjustment(invoice, row, body.get("adjustment_entry_id"))} if result == "adjusted" else {})}
    if by == "platform" and row.get("status") == "resolved":
        return await _close_review_after_issuer(db, row, invoice, outcome)
    hold = {} if by == "issuer" and row.get("kind") == "unauthorized_payment_report" else {"barn_invoice_hold": False}
    done = await _apply(db, row, {"$set": {"status": "resolved", "outcome": outcome, **hold,
                                           "closed_at": at, "closed_by_role": by, "updated_at": at},
                                  "$push": {"events": {"type": "closed", "actor": by, "at": at, "result": result}}})
    if by == "platform":
        await _close_review(db, row, at, by=by)
    elif row.get("kind") == "unauthorized_payment_report":
        try:  # informational for the reviewer; the case is already resolved, so a failure must not undo that
            await db[REVIEWS].update_one({"_id": row["id"], "state": "needs_review"},
                                         {"$set": {"issuer_outcome": result, "issuer_closed_at": at}})
        except Exception:
            logger.exception("invoice dispute %s: issuer outcome not noted on its review", row["id"])
    await _notify(db, done, invoice, to="payer", event="closed")
    return view(done)


async def _close_review_after_issuer(db, row: Dict[str, Any], invoice: Dict[str, Any],
                                     outcome: Dict[str, Any]) -> Dict[str, Any]:
    """The platform decides a report the issuer already resolved. The issuer's outcome stays as
    recorded; the platform's is added beside it and both sides are told.

    If an earlier close recorded the platform's decision on the case but stopped before closing the
    review, a retry finishes that recorded decision rather than refusing for good."""
    from core import dispute_cases
    if await _review_state(db, row) != "needs_review":
        raise HTTPException(409, "This review is already closed")
    if row.get("withdrawn_at"):  # a withdrawal that stopped part-way: finish it, record no decision
        await _close_review(db, row, row["withdrawn_at"], by="payer_withdrew")
        raise HTTPException(409, "The payer withdrew this report")
    at = outcome["at"]
    if not row.get("platform_review"):
        changed = await db[dispute_cases.COLLECTION].update_one(
            {"id": row["id"], "version": row["version"], "status": "resolved", "platform_review": None,
             "withdrawn_at": None},
            {"$set": {"platform_review": outcome, "barn_invoice_hold": False, "updated_at": at}, "$inc": {"version": 1},
             "$push": {"events": {"type": "platform_review_closed", "actor": "platform", "at": at, "result": outcome["result"]}}})
        if changed.matched_count != 1:
            raise HTTPException(409, "This dispute changed; review its current state")
    else:
        at = row["platform_review"]["at"]
    await _close_review(db, row, at, by="platform")
    done = await _current(db, row["id"])
    await _notify(db, done, invoice, to="payer", event="review_closed")
    await _notify(db, done, invoice, to="issuer", event="review_closed")
    return view(done)


async def _close_review(db, row: Dict[str, Any], at: str, *, by: str) -> None:
    if row.get("kind") == "unauthorized_payment_report":
        await db[REVIEWS].update_one({"_id": row["id"], "state": "needs_review"},
                                     {"$set": {"state": "closed", "closed_by": by, "closed_at": at}})


async def disputed_amounts(db, invoice_ids: List[str]) -> Dict[str, int]:
    """Open disputed cents per invoice, for the hold on overdue aging (BPF-REQ-053)."""
    if not invoice_ids or not enabled():
        return {}
    from core import dispute_cases
    totals: Dict[str, int] = {}
    async for row in db[dispute_cases.COLLECTION].find(
            {"source": SOURCE, "barn_invoice_hold": True, "barn_invoice_id": {"$in": sorted(set(invoice_ids))}},
            {"_id": 0, "barn_invoice_id": 1, "claimed_amount_cents": 1}):
        totals[row["barn_invoice_id"]] = totals.get(row["barn_invoice_id"], 0) + int(row.get("claimed_amount_cents") or 0)
    return totals


async def dispute_holds(db, invoice_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Open holds per invoice: the disputed cents, as disputed_amounts gives them, and when the earliest open case was
    raised, so a screen can tell a dispute raised before the due date from one raised after it (founder, 9 Nov)."""
    if not invoice_ids or not enabled():
        return {}
    from core import dispute_cases
    holds: Dict[str, Dict[str, Any]] = {}
    async for row in db[dispute_cases.COLLECTION].find(
            {"source": SOURCE, "barn_invoice_hold": True, "barn_invoice_id": {"$in": sorted(set(invoice_ids))}},
            {"_id": 0, "barn_invoice_id": 1, "claimed_amount_cents": 1, "created_at": 1}):
        hold = holds.setdefault(row["barn_invoice_id"], {"cents": 0, "opened_at": None})
        hold["cents"] += int(row.get("claimed_amount_cents") or 0)
        opened = row.get("created_at")
        if isinstance(opened, str) and (hold["opened_at"] is None or opened < hold["opened_at"]):
            hold["opened_at"] = opened
    return holds


def opened_before_due(opened_at: Any, due_date: Any, issuer_timezone: Any) -> Optional[bool]:
    """Whether a dispute was raised on or before the invoice's due date, judged on the issuer's own calendar day,
    the same basis overdue aging uses (core/invoice_aging). None when that can't be known: no due date, no
    timestamp, or no valid issuer timezone."""
    from zoneinfo import ZoneInfo
    from core.invoice_aging import valid_zone
    if not isinstance(opened_at, str) or not isinstance(due_date, str) or not valid_zone(issuer_timezone):
        return None
    try:
        opened = datetime.fromisoformat(opened_at.replace("Z", "+00:00"))
        due = datetime.strptime(due_date[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    if opened.tzinfo is None:
        opened = opened.replace(tzinfo=timezone.utc)
    return opened.astimezone(ZoneInfo(issuer_timezone)).date() <= due


async def cases_for_invoice(db, invoice_id: str, *, payer_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    from core import dispute_cases
    query = {"source": SOURCE, "barn_invoice_id": invoice_id, **({"payer_user_id": payer_user_id} if payer_user_id else {})}
    rows = await db[dispute_cases.COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(100)
    return [view(r) for r in rows]


async def _notify(db, row: Dict[str, Any], invoice: Dict[str, Any], *, to: str, event: str) -> None:
    """Neutral notices (BPF-REQ-056): the issuer when a case opens, the payer when it is answered or closed,
    and both when the platform closes its review of a report the issuer already resolved."""
    label = f"invoice {invoice.get('invoice_number') or invoice['id']}"
    amount = f"${(row.get('claimed_amount_cents') or 0) / 100:,.2f}"
    if event == "review_closed":
        result = "no change" if (row.get("platform_review") or {}).get("result") == "no_change" else "adjusted"
        summary = f"The platform review of the unauthorized-payment report on {label} was closed: {result}."
        link = "/billing"
        if to == "issuer":
            try:
                people = await issuer_people(db, invoice)
            except Exception:  # the review is already closed; a lookup failure must not turn it into an error
                logger.exception("invoice dispute %s: issuer lookup for the notice failed", row["id"])
                people = []
        else:
            people = [row["payer_user_id"]]
    elif to == "issuer":
        try:
            people = await issuer_people(db, invoice)
        except Exception:  # the case is already recorded; a lookup failure must not turn it into an error
            logger.exception("invoice dispute %s: issuer lookup for the notice failed", row["id"])
            people = []
        link = "/billing"
        summary = (f"The payer opened {LABELS[row['kind']]} for {amount} on {label}. "
                   "That amount is set aside from overdue until it is resolved.")
    else:
        people, link = [row["payer_user_id"]], "/billing"
        result = "no change" if (row.get("outcome") or {}).get("result") == "no_change" else "adjusted"
        summary = (f"The issuer responded to your dispute on {label}." if event == "responded"
                   else f"Your dispute on {label} was closed: {result}.")
    for uid in people:
        notice_id = f"{row['id']}-{event}-{row.get('version')}-{uid}"
        notice = {"id": notice_id, "user_id": uid, "event_id": row["id"], "barn_id": row.get("barn_id"),
                  "event_type": f"billing.invoice_dispute.{event}",
                  "category": "billing", "title": "Invoice in dispute" if event == "opened" else "Invoice dispute update",
                  "summary": summary, "link": link, "link_label": "Review", "task_id": None, "subject_horse_ids": [],
                  "occurred_at": _now(), "read_at": None, "created_at": _now()}
        try:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": notice}, upsert=True)
        except Exception:
            logger.exception("invoice dispute %s: notice to %s not written", row["id"], uid)


async def platform_reviews(db, *, state: str = "needs_review") -> List[Dict[str, Any]]:
    return await db[REVIEWS].find({"state": state}, {"_id": 0}).sort("created_at", 1).to_list(200)
