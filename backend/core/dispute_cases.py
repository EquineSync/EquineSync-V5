"""Dispute cases: distinct, linkable kinds with an accountable workflow
(FF-27-R008). Behind ``PROVIDER_FEATURES=disputes``.

Founder adoption 27 Oct 2026 of the BPF PIA (Item 09) decisions:

* **BPF-FD-016**: keep invoice disputes, payment disputes, unauthorized-payment
  reports, chargebacks, service complaints and contractual disputes distinct
  but linkable.
* **BPF-WF-009**: intake, classify, protective hold if needed, evidence,
  response, outcome, obligation treatment, correction or appeal, close.
* **BPF-SM-008** (status): draft, submitted, received, under_review,
  awaiting_information, partially_resolved / resolved; alternates withdrawn,
  rejected_for_operational_use, externally_confirmed, archived.
* **BPF-FD-025 / BPF-AI-008**: AI may not adjudicate. Nothing here calls a
  model; every step is a person's recorded act.
* **BPF-BR-014 / BR-018**: nothing erases history (every step is appended to
  ``events``), and a dispute names the invoice lines it covers, so undisputed
  lines stay owed (``disputed_amounts``).

**One store for every kind** (agreed with Finance, 27 Oct 2026). This module
owns the store and the provider-invoice cases. ``chargeback`` cases are not
opened here: Finance's future ``charge.dispute.*`` handler creates or links
them in the same collection. Ledger, refund and payout corrections stay in
their own flows (the provider refund/void in routes/service_provider_payments.py,
the platform override in routes/admin_billing_actions.py); a case links to
what they produced and never re-implements them.

Sign-in already refuses a suspended, ended, pending or rejected account, so
every step here is taken by a current account.

**Who.** The invoice's payer (``owner_id``) opens a case about that provider
invoice and is the only one who can accept an outcome; the invoice's provider
acknowledges, reviews, asks for information, responds and proposes an outcome.
Neither side settles the case alone: the provider proposes, the payer accepts
or appeals (no self-approved outcome). The payer may withdraw while it is open.

A case restricts nothing: no service, record or welfare information is
withheld because a case is open (BPF-FD-018).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core.minor_communication import resolve_minor_recipients
from core.provider_access import is_provider_user

FEATURE = "disputes"
COLLECTION = "dispute_cases"
KINDS = ("invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback",
         "service_complaint", "contractual_dispute")
OPENED_HERE = tuple(k for k in KINDS if k != "chargeback")   # chargebacks come from the processor (Finance)
LINE_KINDS = ("invoice_dispute", "payment_dispute", "unauthorized_payment_report")
LINK_TYPES = ("invoice", "payment_intent", "charge", "refund_receipt", "stripe_dispute", "dispute_case",
              "provider_visit")
OPEN = ("submitted", "received", "under_review", "awaiting_information")
CLOSED = ("resolved", "partially_resolved", "withdrawn")
RESOLUTIONS = {"full": "resolved", "partial": "partially_resolved", "no_change": "resolved"}
TREATMENTS = ("no_change", "credit", "refund", "void", "rework", "other")
MAX_LINKS = 20


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, limit: int) -> Optional[str]:
    return (value.strip()[:limit] or None) if isinstance(value, str) else None


def _money(value: Any) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write so lifespan.py needs no edit."""
    await db[COLLECTION].create_index("id", unique=True, name="dispute_cases_id")
    await db[COLLECTION].create_index([("opened_by", 1), ("created_at", -1)], name="dispute_cases_by_opener")
    await db[COLLECTION].create_index([("respondent_user_id", 1), ("created_at", -1)],
                                      name="dispute_cases_by_respondent")
    await db[COLLECTION].create_index([("links.type", 1), ("links.id", 1)], name="dispute_cases_by_link")


def _links(raw: Any) -> List[Dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_LINKS:
        raise HTTPException(422, f"links is a list of at most {MAX_LINKS} {{type, id}} entries.")
    out, seen = [], set()
    for item in raw:
        kind = item.get("type") if isinstance(item, dict) else None
        ref = _text(item.get("id"), 120) if isinstance(item, dict) else None
        if kind not in LINK_TYPES or not ref:
            raise HTTPException(422, f"Each link needs a type ({', '.join(LINK_TYPES)}) and an id.")
        if (kind, ref) not in seen:
            seen.add((kind, ref))
            out.append({"type": kind, "id": ref})
    return out


def _lines(invoice: Dict[str, Any], raw: Any, kind: str) -> List[Dict[str, Any]]:
    items = invoice.get("items") or []
    if not raw:
        if kind == "invoice_dispute":
            raise HTTPException(422, "Name the invoice lines this dispute covers.")
        return []
    if not isinstance(raw, list):
        raise HTTPException(422, "lines is a list of {index, amount}.")
    out, seen = [], set()
    for entry in raw:
        index = entry.get("index") if isinstance(entry, dict) else None
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(items) or index in seen:
            raise HTTPException(422, "Each line names a distinct invoice line by its index.")
        seen.add(index)
        line_amount = _money((items[index] or {}).get("amount"))
        amount = _money(entry.get("amount")) if entry.get("amount") is not None else line_amount
        if not 0 < amount <= line_amount:
            raise HTTPException(422, "A disputed amount is more than zero and at most the line's amount.")
        out.append({"index": index, "description": (items[index] or {}).get("description"),
                    "line_amount": line_amount, "disputed_amount": amount})
    return out


def _event(step: str, by: str, **detail: Any) -> Dict[str, Any]:
    return {"step": step, "by": by, "at": _now(), **{k: v for k, v in detail.items() if v is not None}}


async def open_case(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    kind = body.get("kind")
    if kind == "chargeback":
        raise HTTPException(422, "A chargeback case comes from the card network, not from this form.")
    if kind not in OPENED_HERE:
        raise HTTPException(422, f"kind must be one of: {', '.join(OPENED_HERE)}")
    if await resolve_minor_recipients(db, barn_id=user.get("barn_id"), user_ids=[uid]):
        raise HTTPException(403, "A minor's dispute is raised by a guardian, which is not built yet.")
    invoice = await db.provider_invoices.find_one({"id": body.get("invoice_id"), "owner_id": uid}, {"_id": 0})
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    summary = _text(body.get("summary"), 2000)
    if not summary:
        raise HTTPException(422, "Describe what is disputed.")
    lines = _lines(invoice, body.get("lines"), kind) if kind in LINE_KINDS else []
    links = [{"type": "invoice", "id": invoice["id"]}] + [
        link for link in _links(body.get("links")) if link != {"type": "invoice", "id": invoice["id"]}]
    draft = bool(body.get("draft"))
    ts = _now()
    row = {
        "id": f"dsp_{uuid.uuid4().hex[:24]}", "kind": kind, "original_kind": kind, "source": "provider_invoice",
        "status": "draft" if draft else "submitted", "version": 1,
        "barn_id": invoice.get("barn_id"), "horse_id": invoice.get("horse_id"),
        "invoice_id": invoice["id"], "opened_by": uid, "respondent_user_id": invoice.get("provider_user_id"),
        "respondent_name": invoice.get("provider_name"), "summary": summary, "lines": lines,
        "disputed_amount": round(sum(line["disputed_amount"] for line in lines), 2),
        "protective_hold": False, "links": links, "evidence": [], "response": None, "information_requests": [],
        "outcome": None, "events": [_event("intake", uid, kind=kind)], "created_at": ts, "closed_at": None,
    }
    if not draft:
        _submit(row, uid)
    await ensure_indexes(db)
    await db[COLLECTION].insert_one(dict(row))
    return row


def _submit(row: Dict[str, Any], uid: str) -> None:
    row["status"] = "submitted"
    row["events"].append(_event("classify", uid, kind=row["kind"]))
    if row["lines"]:
        # BPF-WF-009 protective hold: the disputed amount is set apart from collection while the case is open.
        row["protective_hold"] = True
        row["events"].append(_event("protective_hold", uid, amount=row["disputed_amount"]))


def _party(row: Dict[str, Any], uid: str) -> Optional[str]:
    """A draft is the payer's own until submitted; the provider does not see it."""
    if uid == row.get("opened_by"):
        return "opener"
    if uid == row.get("respondent_user_id") and row.get("status") != "draft":
        return "respondent"
    return None


async def get(db, user, case_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": case_id}, {"_id": 0})
    if not row or not _party(row, user.get("id")):
        raise HTTPException(404, "Case not found")
    return row


async def mine(db, user) -> List[Dict[str, Any]]:
    uid = user.get("id")
    return await db[COLLECTION].find({"$or": [{"opened_by": uid},
                                              {"respondent_user_id": uid, "status": {"$ne": "draft"}}]},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)


async def _act(db, user, case_id: str, *, who: str, statuses: tuple, change) -> Dict[str, Any]:
    """Load, check the actor and the status, apply ``change(row)`` -> ($set, event
    or [events]), and write it only if nobody else moved the case first."""
    row = await get(db, user, case_id)
    uid = user.get("id")
    if _party(row, uid) != who:
        raise HTTPException(403, "Only the payer can do that." if who == "opener" else
                            "Only the invoice's provider can do that.")
    if who == "respondent" and not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    if row["status"] not in statuses:
        raise HTTPException(409, f"The case is {row['status'].replace('_', ' ')}; that step does not apply now.")
    updates, events = change(row)
    events = events if isinstance(events, list) else [events]
    result = await db[COLLECTION].update_one(
        {"id": case_id, "version": row["version"]},
        {"$set": {**updates, "version": row["version"] + 1}, "$push": {"events": {"$each": events}}})
    if result.matched_count != 1:
        raise HTTPException(409, "The case changed. Reload it and try again.")
    return await db[COLLECTION].find_one({"id": case_id}, {"_id": 0})


async def submit(db, user, case_id: str) -> Dict[str, Any]:
    def change(row):
        staged = {**row, "events": []}
        _submit(staged, user["id"])
        return {"status": "submitted", "protective_hold": staged["protective_hold"]}, staged["events"]
    return await _act(db, user, case_id, who="opener", statuses=("draft",), change=change)


async def acknowledge(db, user, case_id: str) -> Dict[str, Any]:
    return await _act(db, user, case_id, who="respondent", statuses=("submitted",),
                      change=lambda row: ({"status": "received"}, _event("received", user["id"])))


async def start_review(db, user, case_id: str) -> Dict[str, Any]:
    return await _act(db, user, case_id, who="respondent", statuses=("received",),
                      change=lambda row: ({"status": "under_review"}, _event("review", user["id"])))


async def request_information(db, user, case_id: str, question: Any) -> Dict[str, Any]:
    text = _text(question, 1000)
    if not text:
        raise HTTPException(422, "Say what information is needed.")

    def change(row):
        asked = {"question": text, "asked_by": user["id"], "asked_at": _now(), "answer": None}
        return ({"status": "awaiting_information", "information_requests": row["information_requests"] + [asked]},
                _event("information_requested", user["id"]))
    return await _act(db, user, case_id, who="respondent", statuses=("received", "under_review"), change=change)


async def provide_information(db, user, case_id: str, answer: Any) -> Dict[str, Any]:
    text = _text(answer, 2000)
    if not text:
        raise HTTPException(422, "Give the information asked for.")

    def change(row):
        asked = [dict(r) for r in row["information_requests"]]
        asked[-1].update({"answer": text, "answered_at": _now()})
        return ({"status": "under_review", "information_requests": asked}, _event("information_provided", user["id"]))
    return await _act(db, user, case_id, who="opener", statuses=("awaiting_information",), change=change)


async def add_evidence(db, user, case_id: str, note: Any, links: Any) -> Dict[str, Any]:
    text, extra = _text(note, 2000), _links(links)
    if not text and not extra:
        raise HTTPException(422, "Add a note or a link.")
    row = await get(db, user, case_id)
    who = _party(row, user.get("id"))

    def change(r):
        item = {"by": user["id"], "party": who, "note": text, "links": extra, "at": _now()}
        merged = r["links"] + [link for link in extra if link not in r["links"]]
        return ({"evidence": r["evidence"] + [item], "links": merged}, _event("evidence", user["id"]))
    return await _act(db, user, case_id, who=who, statuses=OPEN, change=change)


async def respond(db, user, case_id: str, text_in: Any) -> Dict[str, Any]:
    text = _text(text_in, 4000)
    if not text:
        raise HTTPException(422, "Write the response.")
    return await _act(db, user, case_id, who="respondent", statuses=("received", "under_review"),
                      change=lambda row: ({"status": "under_review",
                                           "response": {"text": text, "by": user["id"], "at": _now()}},
                                          _event("response", user["id"])))


async def propose_outcome(db, user, case_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    resolution, treatment = body.get("resolution"), body.get("obligation_treatment")
    if resolution not in RESOLUTIONS:
        raise HTTPException(422, f"resolution must be one of: {', '.join(RESOLUTIONS)}")
    if treatment not in TREATMENTS:
        raise HTTPException(422, f"obligation_treatment must be one of: {', '.join(TREATMENTS)}")
    if (resolution == "no_change") != (treatment == "no_change"):
        raise HTTPException(422, "No change to the obligation goes with a no_change resolution, and only with it.")
    summary = _text(body.get("summary"), 2000)
    if not summary:
        raise HTTPException(422, "Explain the proposed outcome.")
    extra = _links(body.get("links"))

    def change(row):
        if not row.get("response"):
            raise HTTPException(409, "Record a response before proposing an outcome.")
        if (row.get("outcome") or {}).get("state") == "proposed":
            raise HTTPException(409, "An outcome is already waiting for the payer.")
        outcome = {"state": "proposed", "resolution": resolution, "obligation_treatment": treatment,
                   "summary": summary, "links": extra, "by": user["id"], "at": _now(),
                   "history": ((row.get("outcome") or {}).get("history") or [])}
        merged = row["links"] + [link for link in extra if link not in row["links"]]
        return ({"outcome": outcome, "links": merged},
                _event("outcome_proposed", user["id"], resolution=resolution, obligation_treatment=treatment))
    return await _act(db, user, case_id, who="respondent", statuses=("under_review",), change=change)


async def accept_outcome(db, user, case_id: str) -> Dict[str, Any]:
    def change(row):
        outcome = row.get("outcome") or {}
        if outcome.get("state") != "proposed":
            raise HTTPException(409, "There is no proposed outcome to accept.")
        status = RESOLUTIONS[outcome["resolution"]]
        ts = _now()
        return ({"status": status, "outcome": {**outcome, "state": "accepted", "accepted_at": ts},
                 "protective_hold": False, "closed_at": ts},
                _event("close", user["id"], status=status, obligation_treatment=outcome["obligation_treatment"]))
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def appeal_outcome(db, user, case_id: str, reason: Any) -> Dict[str, Any]:
    text = _text(reason, 2000)
    if not text:
        raise HTTPException(422, "Say why the proposed outcome is not accepted.")

    def change(row):
        outcome = row.get("outcome") or {}
        if outcome.get("state") != "proposed":
            raise HTTPException(409, "There is no proposed outcome to appeal.")
        earlier = {k: v for k, v in outcome.items() if k != "history"}
        kept = {"state": "appealed", "history": (outcome.get("history") or []) + [
            {**earlier, "state": "appealed", "appeal": text, "appealed_at": _now()}]}
        return ({"outcome": kept}, _event("appeal", user["id"]))
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def withdraw(db, user, case_id: str) -> Dict[str, Any]:
    ts = _now()
    return await _act(db, user, case_id, who="opener", statuses=("draft",) + OPEN,
                      change=lambda row: ({"status": "withdrawn", "protective_hold": False, "closed_at": ts},
                                          _event("close", user["id"], status="withdrawn")))


async def disputed_amounts(db, invoice_id: str) -> Dict[int, float]:
    """Amounts held apart by open cases, by invoice line index, so collection
    can keep the undisputed lines owed (BPF-BR-018, BPF-TEST-053)."""
    out: Dict[int, float] = {}
    # Every close (accept, withdraw) releases the hold, so the flag alone says what is still held.
    async for row in db[COLLECTION].find({"invoice_id": invoice_id, "protective_hold": True},
                                         {"_id": 0, "lines": 1}):
        for line in row.get("lines") or []:
            out[line["index"]] = round(out.get(line["index"], 0.0) + line["disputed_amount"], 2)
    return out
