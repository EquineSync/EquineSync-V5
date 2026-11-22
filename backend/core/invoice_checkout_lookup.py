"""A barn-invoice checkout whose Stripe reply was lost (FF-33-R001, PR 1).

The checkout route claims the invoice, then asks Stripe for a Checkout Session
(`routes/billing.py`). When that call raises or answers with no id, the claim
stays held for good (`core/invoice_financial_commands.py`): the session may or
may not exist, and if it exists and is later paid, its webhook cannot match an
attempt that recorded no session.

An operator asks Stripe which session, if any, the attempt made. Stripe is
read, never written, and no money moves. One session is bound, and only when:

* its metadata names this invoice and the destination account the claim froze;
* Stripe created it within the attempt's window, from WINDOW_BEFORE before the
  claim to WINDOW_AFTER after it (the create call runs inside the checkout
  request; the margin covers clock skew between us and Stripe);
* no other attempt on this invoice recorded it;
* it is a payment-mode session for the claimed amount, in USD;
* it is the only session for this invoice in the window that no other attempt
  recorded (a second one, matching or not, makes the answer ambiguous);
* today's quote for the invoice is still the claim's quote: the same proceeds,
  amount, fee and pricing version.

A lookup waits until the claim is MIN_AGE old, so the checkout request that made
it has almost certainly ended: the Stripe client makes one attempt with an
80-second timeout (stripe 15.1.0, which applies it to connecting and to
reading). Until then Stripe may not have created the session yet. If that
request is somehow still running, its own write records the same session.

Binding records on the invoice what the checkout records when Stripe answers
(the same function, `routes.billing.checkout_session_record`), so the session's
own webhooks finish the attempt. One difference: the checkout's payment guard
sets its fields in memory before they are recorded, and that result is lost
with the request, so a bind keeps the invoice's stored guard fields; the guard
runs again on the next payment action. Every other
answer is reported and the invoice stays held. A complete negative answer does
not release the hold: that waits for a ruling (plan #1670, Q4).
Its record. The bind, the claim receipt's move and the lookup's billing-actions
row are written in one MongoDB transaction (as `core/trainer_credit_ledger.py`
does), so either all of them stand or none does: there is no half-written
lookup to recover. Every other answer writes its row on its own.
Behind FINANCE_FEATURES=checkout_lookup.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from uuid import uuid4

from core import invoice_financial_commands as commands
from core import platform_service_fee as psf
from core.trainer_billing_authority import program_bound

MIN_AGE = timedelta(minutes=5)
WINDOW_BEFORE = timedelta(minutes=10)
WINDOW_AFTER = timedelta(hours=1)
PAGE_SIZE = 100
MAX_PAGES = 10

BOUND = "bound"
NOT_FOUND = "not_found"
MISMATCH = "mismatch"
AMBIGUOUS = "ambiguous"
INCOMPLETE = "incomplete"
QUOTE_CHANGED = "quote_changed"

EVENTS = "barn_invoice_billing_events"
LEDGER_ACTION = "invoice.checkout_lookup"
CHANGED_DURING_READ = "changed_during_read"
AUDIT_ACTION = "admin.billing.invoice.checkout_lookup"

NEXT_STEP = {
    NOT_FOUND: ("Stripe has no Checkout Session for this attempt in the window read. The invoice stays held; "
                "releasing it is not available yet."),
    MISMATCH: ("Stripe has a Checkout Session for this invoice whose amount, currency, mode or recipient differs from "
               "the attempt. Nothing was bound and the invoice stays held; review the session in Stripe."),
    AMBIGUOUS: ("Stripe has more than one Checkout Session for this invoice in the attempt's window. Nothing was bound "
                "and the invoice stays held; review the sessions in Stripe."),
    INCOMPLETE: ("Stripe's list of sessions in the attempt's window was not read to its end (more sessions than this "
                 "lookup reads, or a page that said more follow but held none). Nothing was bound and the invoice "
                 "stays held."),
    QUOTE_CHANGED: ("Today's payment quote for this invoice differs from the one the attempt claimed. Nothing was "
                    "bound and the invoice stays held."),
}


def next_step(verdict: str, projection: Optional[Dict[str, Any]] = None) -> str:
    hold = (projection or {}).get("collection_hold") if verdict == QUOTE_CHANGED else None
    if hold:
        return f"The invoice has no payment quote today: {hold} Nothing was bound and the invoice stays held."
    return NEXT_STEP[verdict]


def refusal(invoice: Dict[str, Any]) -> Optional[str]:
    """Why this invoice has no lost checkout reply to look up, or None."""
    if program_bound(invoice):
        return "Trainer program invoices use their own payee adapter; this lookup covers barn invoices."
    command = invoice.get("financial_command")
    if not command:
        return "This invoice is not held by a payment attempt; there is nothing to look up."
    if command.get("kind") != "checkout":
        return "This invoice is held by another change, not a checkout; there is nothing to look up."
    if command.get("session_id"):
        return "This checkout already has its Stripe session recorded; its own webhooks finish it."
    if command.get("state") != "processing":
        return "This checkout is not waiting on a lost Stripe reply; there is nothing to look up."
    if invoice.get("stripe_checkout_session_id"):
        return ("This invoice records a Stripe session that its checkout claim does not: the checkout stopped between "
                "its two writes, so no webhook can finish it. This lookup does not cover that; it needs manual "
                "reconciliation.")
    return None


def _started(started_at: str) -> datetime:
    started = datetime.fromisoformat(started_at)
    return started if started.tzinfo else started.replace(tzinfo=timezone.utc)


def too_recent(started_at: str, now: datetime) -> Optional[str]:
    """Why the claim is too young to look up, or None."""
    ready = _started(started_at) + MIN_AGE
    if now < ready:
        return ("This checkout started less than five minutes ago, so its request may still be waiting on Stripe; "
                f"nothing was looked up. Try again after {ready.strftime('%H:%M:%S')} UTC.")
    return None


def window(started_at: str) -> Tuple[int, int]:
    started = _started(started_at)
    return int((started - WINDOW_BEFORE).timestamp()), int((started + WINDOW_AFTER).timestamp())


def plain(obj: Any) -> Dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return dict(obj)


def list_sessions(client, *, gte: int, lte: int) -> Tuple[List[Dict[str, Any]], bool]:
    """Every Checkout Session Stripe created in the window, and whether the list
    was read to its end. Raises what Stripe raises."""
    params: Dict[str, Any] = {"created": {"gte": gte, "lte": lte}, "limit": PAGE_SIZE}
    found: List[Dict[str, Any]] = []
    for _ in range(MAX_PAGES):
        page = plain(client.v1.checkout.sessions.list(params=params))
        items = [plain(item) for item in page.get("data") or []]
        found.extend(items)
        if not page.get("has_more"):
            return found, True
        if not items:
            return found, False
        params = {**params, "starting_after": items[-1].get("id")}
    return found, False


def differs(session: Dict[str, Any], details: Dict[str, Any]) -> List[str]:
    """What in this session differs from the attempt the claim froze."""
    meta = session.get("metadata") or {}
    out = []
    if session.get("mode") != "payment":
        out.append("mode")
    if str(session.get("currency") or "").upper() != str(details.get("currency") or "").upper():
        out.append("currency")
    if session.get("amount_total") != details.get("amount_cents"):
        out.append("amount")
    if meta.get("barn_connect_account_id") != details.get("destination_account_id"):
        out.append("destination")
    return out


def shown(session: Dict[str, Any], details: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": session.get("id"), "status": session.get("status"), "payment_status": session.get("payment_status"),
            "amount_total": session.get("amount_total"), "currency": session.get("currency"),
            "created": session.get("created"), "expires_at": session.get("expires_at"),
            "differs": differs(session, details)}


def classify(sessions: Iterable[Dict[str, Any]], *, invoice_id: str, details: Dict[str, Any], gte: int, lte: int,
             recorded_elsewhere: Iterable[str]) -> Tuple[str, Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(verdict, the one session to bind or None, the sessions shown)."""
    elsewhere = set(recorded_elsewhere)
    ours = [s for s in sessions
            if (s.get("metadata") or {}).get("equinesync_invoice_id") == invoice_id
            and isinstance(s.get("created"), int) and gte <= s["created"] <= lte
            and s.get("id") not in elsewhere]
    listed = [shown(s, details) for s in ours]
    if not ours:
        return NOT_FOUND, None, listed
    if len(ours) > 1:
        return AMBIGUOUS, None, listed
    if listed[0]["differs"]:
        return MISMATCH, None, listed
    return BOUND, ours[0], listed


def claimed_quote(projection: Dict[str, Any], details: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Today's quote and its charge on the claimed rail, or None when it is not
    the claim's quote (proceeds, amount, fee and pricing version)."""
    pricing = projection.get("quote")
    if not pricing or details.get("pricing_version") != psf.PRICING_VERSION:
        return None
    try:
        charge = psf.charge_for_rail(pricing, details.get("payment_rail"))
    except ValueError:
        return None
    if (projection.get("remaining_service_amount_cents") != details.get("proceeds_cents")
            or charge["amount_cents"] != details.get("amount_cents")
            or charge["application_fee_cents"] != details.get("platform_fee_cents")):
        return None
    return {"pricing": pricing, "charge": charge}


async def recorded_elsewhere(db, invoice_id: str) -> List[str]:
    """Sessions other attempts on this invoice recorded. The held attempt has
    none: its receipt is still processing, and a session is recorded with the
    state that ends processing."""
    rows = await db[commands.COLLECTION].find(
        {"invoice_id": invoice_id, "session_id": {"$exists": True}}, {"session_id": 1}).to_list(1000)
    return [r["session_id"] for r in rows if r.get("session_id")]


def ledger_entry(*, lookup_id: str, invoice: Dict[str, Any], command_id: str, verdict: str, session_id: Optional[str],
                 sessions_seen: List[str], window: Dict[str, int], reason: str, user: Dict[str, Any],
                 now: str) -> Dict[str, Any]:
    """The lookup's billing-actions row, keyed by its audit intent's id."""
    return {
        "id": f"billing_action_{uuid4().hex[:12]}", "action": LEDGER_ACTION, "tier": "platform",
        "lookup_id": lookup_id, "invoice_id": invoice["id"], "barn_id": invoice.get("barn_id"),
        "command_id": command_id, "verdict": verdict, "session_id": session_id, "sessions_seen": sessions_seen,
        "window": window, "receipt_updated": None, "reason": reason,
        "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
    }


async def insert_row(db, entry: Dict[str, Any]) -> Dict[str, Any]:
    await db.billing_actions.insert_one(dict(entry))
    return entry


class _InvoiceMoved(Exception):
    """The invoice is no longer as read before Stripe was asked; the transaction is abandoned."""


async def bind_and_record(db, invoice: Dict[str, Any], *, session_id: str, record: Dict[str, Any],
                          row: Dict[str, Any], now_iso: str) -> Optional[Dict[str, Any]]:
    """Record the session on the invoice as the checkout would have, move the claim receipt with it,
    and write the lookup's row, in one transaction: all three stand or none does. The invoice write
    is conditioned on the invoice exactly as read before Stripe was asked; when it has moved, nothing
    is written and None is returned. Two lookups at once conflict on the invoice, and the one that
    retries finds it moved."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    command = invoice["financial_command"]
    scope = {"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary"),
             "financial_command.id": command["id"], "financial_command.state": "processing",
             "financial_command.session_id": {"$exists": False},
             "financial_revision": invoice.get("financial_revision"),
             "stripe_checkout_session_id": None}
    pending = {**command, "state": "provider_pending", "session_id": session_id, "updated_at": now_iso}

    async def apply(session):
        changed = await db.invoices.update_one(scope, {"$set": {**record, "financial_command": pending}},
                                               session=session)
        if changed.matched_count != 1:
            raise _InvoiceMoved()
        receipt = await db[commands.COLLECTION].update_one(
            {"_id": command["id"], "state": "processing"},
            {"$set": {"state": "provider_pending", "session_id": session_id, "updated_at": now_iso,
                      "bound_by_lookup": row["lookup_id"]}}, session=session)
        stored = {**row, "receipt_updated": receipt.matched_count == 1, "bound_at": now_iso}
        await db.billing_actions.insert_one(dict(stored), session=session)
        return stored

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except _InvoiceMoved:
        return None


async def events_to_resend(db, session_id: str, *, before: str) -> List[Dict[str, Any]]:
    """Deliveries for this session that reached us before the bind committed (`before`) and are not
    recorded as applied: failed ones could not match an attempt with no session, and one still being
    processed may have read the invoice before the bind. Resending one that turns out applied is
    answered as a duplicate."""
    rows = await db[EVENTS].find({"object_id": session_id, "processing_status": {"$in": ["failed", "processing"]},
                                  "received_at": {"$lt": before}},
                                 {"_id": 0, "id": 1, "type": 1, "processing_status": 1}).to_list(50)
    return [{"id": r.get("id"), "type": r.get("type"), "processing_status": r.get("processing_status")} for r in rows]


async def note_audit(db, lookup_id: str, recorded: Optional[bool]) -> None:
    """Keep on the row whether the audit outcome row was stored: required_action reports its loss
    on the handle and never raises, because the effect has already happened."""
    await db.billing_actions.update_one({"lookup_id": lookup_id, "action": LEDGER_ACTION},
                                        {"$set": {"audit_outcome_recorded": recorded}})


UNCONFIRMED = ("The lookup could not confirm whether it recorded the session; nothing is recorded unless all of its "
               "writes were. Open the invoice: if its checkout now holds a session, it was recorded; if not, run the "
               "lookup again.")


def bound_next_step(session: Dict[str, Any], resend: Optional[List[Dict[str, Any]]], *, receipt_updated: bool,
                    now: datetime) -> str:
    status = session.get("status")
    expires = session.get("expires_at")
    unread, resend = resend is None, resend or []
    if resend:
        text = (f"The session is recorded on the invoice. Stripe reports it {status}. These deliveries of its events "
                "reached us before it was recorded, so they may not have been applied; resend them from Stripe (one "
                "already applied is answered as a duplicate): " + ", ".join(r["id"] for r in resend) + ".")
    elif status == "open" and isinstance(expires, int) and expires <= now.timestamp():
        text = ("The session is recorded on the invoice. Stripe still lists it open, but its expiry time has passed; "
                "when Stripe sends its expiry event, the invoice is released.")
    elif status == "open":
        when = (datetime.fromtimestamp(expires, tz=timezone.utc).strftime("%d %b %Y %H:%M UTC")
                if isinstance(expires, int) else "its expiry time")
        text = (f"The session is recorded on the invoice. Stripe expires it unpaid at {when} unless it is paid first. "
                "Either way its own webhook finishes the attempt: an expiry releases the invoice, a payment settles it.")
    else:
        text = (f"The session is recorded on the invoice. Stripe reports it {status}, and no unapplied delivery of its "
                "events is on record here; if the invoice still shows this attempt held, resend its events from Stripe.")
    if unread:
        text += (" The webhook record could not be read, so deliveries answered before the bind are not listed; "
                 "check this session's events in Stripe and resend any that failed.")
    if not receipt_updated:
        text += (" The claim's receipt had moved on and was not updated; the session's webhook rewrites it when it "
                 "finishes the attempt.")
    return text


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
