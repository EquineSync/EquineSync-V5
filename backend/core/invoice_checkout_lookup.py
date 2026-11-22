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
Its record. Before it binds, a lookup writes its billing-actions row as
`binding`, with the operator, reason, window and sessions seen; it closes the
row with the outcome. A partial unique index lets one row per invoice be
`binding` at a time, so a second lookup of the same invoice is refused while it
runs. A lookup that stops after writing the row leaves it `binding`; the next
lookup of the invoice, from MIN_AGE later, finishes it (whether or not the
session was bound, and even after a webhook has released the invoice) without
asking Stripe, and records itself only as the one that finished it.
Behind FINANCE_FEATURES=checkout_lookup.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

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
BINDING = "binding"
COMPLETE = "complete"
STOPPED_BEFORE_BIND = "stopped_before_bind"
CHANGED_DURING_READ = "changed_during_read"
AUDIT_ACTION = "admin.billing.invoice.checkout_lookup"
COMPLETION_AUDIT_ACTION = "admin.billing.invoice.checkout_lookup_completion"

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


class BindingInProgress(Exception):
    """Another lookup of this invoice holds its binding row."""


async def ensure_indexes(db) -> None:
    """One billing-actions row per lookup, and one lookup binding an invoice at a time. Partial, so
    no other billing-actions row is touched. Idempotent."""
    await db.billing_actions.create_index(
        [("lookup_id", 1), ("action", 1)], unique=True, name="checkout_lookup_once",
        partialFilterExpression={"lookup_id": {"$type": "string"}})
    await db.billing_actions.create_index(
        [("invoice_id", 1), ("action", 1)], unique=True, name="checkout_lookup_one_binding",
        partialFilterExpression={"action": LEDGER_ACTION, "status": BINDING})


def ledger_entry(*, lookup_id: str, invoice: Dict[str, Any], command_id: str, verdict: str, session_id: Optional[str],
                 sessions_seen: List[str], window: Dict[str, int], reason: str, user: Dict[str, Any], status: str,
                 now: str) -> Dict[str, Any]:
    """The lookup's billing-actions row, written by the operator who ran it. A row that is still
    `binding` names the session it is about to bind; it is closed once the bind's outcome is known."""
    return {
        "id": f"billing_action_{uuid4().hex[:12]}", "action": LEDGER_ACTION, "tier": "platform",
        "lookup_id": lookup_id, "status": status, "invoice_id": invoice["id"], "barn_id": invoice.get("barn_id"),
        "command_id": command_id, "verdict": verdict, "session_id": session_id, "sessions_seen": sessions_seen,
        "window": window, "receipt_updated": None, "reason": reason,
        "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
    }


async def insert_row(db, entry: Dict[str, Any]) -> Dict[str, Any]:
    """Insert the lookup's row. A second `binding` row for the same invoice raises BindingInProgress."""
    try:
        await db.billing_actions.insert_one(dict(entry))
    except DuplicateKeyError as exc:
        raise BindingInProgress(entry["invoice_id"]) from exc
    return entry


async def close_row(db, lookup_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Close a `binding` row with its outcome. Returns the closed row, or None when it was not
    `binding` any more (another request closed it)."""
    key = {"lookup_id": lookup_id, "action": LEDGER_ACTION}
    closed = await db.billing_actions.update_one({**key, "status": BINDING}, {"$set": {**updates, "status": COMPLETE}})
    if closed.matched_count != 1:
        return None
    return await db.billing_actions.find_one(key, {"_id": 0})


async def bind(db, invoice: Dict[str, Any], *, session_id: str, record: Dict[str, Any], action_id: str,
               now_iso: str) -> Tuple[bool, bool]:
    """Record the session as the checkout would have, only while the invoice is
    exactly as read before Stripe was asked. Returns (bound, receipt updated);
    not bound when the invoice moved."""
    command = invoice["financial_command"]
    scope = {"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary"),
             "financial_command.id": command["id"], "financial_command.state": "processing",
             "financial_command.session_id": {"$exists": False},
             "financial_revision": invoice.get("financial_revision"),
             "stripe_checkout_session_id": None}
    pending = {**command, "state": "provider_pending", "session_id": session_id, "updated_at": now_iso}
    changed = await db.invoices.update_one(scope, {"$set": {**record, "financial_command": pending}})
    if changed.matched_count != 1:
        return False, False
    receipt = await db[commands.COLLECTION].update_one(
        {"_id": command["id"], "state": "processing"},
        {"$set": {"state": "provider_pending", "session_id": session_id, "updated_at": now_iso,
                  "bound_by_lookup": action_id}})
    return True, receipt.matched_count == 1


async def unfinished_row(db, invoice_id: str) -> Optional[Dict[str, Any]]:
    """A lookup of this invoice whose row is still `binding`: it is running, or it stopped after it
    wrote the row (and perhaps after it bound the session) without closing it."""
    return await db.billing_actions.find_one({"action": LEDGER_ACTION, "invoice_id": invoice_id, "status": BINDING},
                                             {"_id": 0})


def still_running(row: Dict[str, Any], now: datetime) -> Optional[str]:
    """Why an unfinished row may still belong to a running lookup, or None. After its row is written
    a lookup makes only local writes, so MIN_AGE after that it has ended."""
    ready = _started(row["created_at"]) + MIN_AGE
    if now < ready:
        return ("Another lookup of this invoice is still recording its result; nothing was looked up. "
                f"Try again after {ready.strftime('%H:%M:%S')} UTC.")
    return None


def bind_happened(invoice: Dict[str, Any], receipt: Optional[Dict[str, Any]], row: Dict[str, Any]) -> bool:
    """Whether the session an unfinished row names is recorded on the invoice's attempt. The bind
    writes it on the invoice and its claim in one write; a later webhook may clear the claim or the
    invoice's session, but then records it as the expired session or on the claim's receipt."""
    sid = row.get("session_id")
    if not sid:
        return False
    command = invoice.get("financial_command") or {}
    return sid in (command.get("session_id"), invoice.get("stripe_checkout_session_id"),
                   invoice.get("last_expired_checkout_session_id"), (receipt or {}).get("session_id"))


async def finish_receipt(db, command_id: str, *, session_id: str, lookup_id: str, now_iso: str) -> bool:
    """Move the claim receipt with a bind whose own receipt write failed. True when it records the session."""
    moved = await db[commands.COLLECTION].update_one(
        {"_id": command_id, "state": "processing"},
        {"$set": {"state": "provider_pending", "session_id": session_id, "updated_at": now_iso,
                  "bound_by_lookup": lookup_id}})
    if moved.matched_count == 1:
        return True
    row = await db[commands.COLLECTION].find_one({"_id": command_id}, {"session_id": 1})
    return bool(row and row.get("session_id") == session_id)


def finished_next_step(row: Dict[str, Any], *, happened: bool, resend: List[Dict[str, Any]],
                       receipt_updated: Optional[bool]) -> str:
    if not happened:
        return (f"Lookup {row['lookup_id']} stopped before it recorded session {row.get('session_id')} on the invoice. "
                "Its record is now closed; nothing was bound. Look the invoice up again.")
    text = (f"This finishes the record of lookup {row['lookup_id']}, which recorded session {row['session_id']} on the "
            "invoice; its own webhooks finish the attempt.")
    if resend:
        text += (" These deliveries of its events reached us before it was recorded and were not applied; resend "
                 "them from Stripe: " + ", ".join(r["id"] for r in resend) + ".")
    if receipt_updated is False:
        text += " The claim's receipt had moved on and was not updated."
    return text


async def events_to_resend(db, session_id: str, *, before: str) -> List[Dict[str, Any]]:
    """Deliveries for this session that failed and reached us before it was bound (`before`)."""
    rows = await db[EVENTS].find({"object_id": session_id, "processing_status": "failed", "received_at": {"$lt": before}},
                                 {"_id": 0, "id": 1, "type": 1, "processing_status": 1}).to_list(50)
    return [{"id": r.get("id"), "type": r.get("type"), "processing_status": r.get("processing_status")} for r in rows]


async def note_audit(db, lookup_id: str, field: str, recorded: Optional[bool]) -> None:
    """Keep on the row whether the audit outcome row was stored: required_action reports its loss
    on the handle and never raises, because the effect has already happened."""
    await db.billing_actions.update_one({"lookup_id": lookup_id, "action": LEDGER_ACTION}, {"$set": {field: recorded}})


def unfinished_detail(row: Dict[str, Any]) -> str:
    ready = (_started(row["created_at"]) + MIN_AGE).strftime("%H:%M:%S")
    return ("The lookup stopped after it may have recorded the session on the invoice, and its record is incomplete. "
            f"Run the lookup again after {ready} UTC to finish it; Stripe is not asked again.")


def bound_next_step(session: Dict[str, Any], resend: List[Dict[str, Any]], *, receipt_updated: bool,
                    now: datetime) -> str:
    status = session.get("status")
    expires = session.get("expires_at")
    if resend:
        text = (f"The session is recorded on the invoice. Stripe reports it {status}. These deliveries of its events "
                "reached us before it was recorded and were not applied; resend them from Stripe: "
                + ", ".join(r["id"] for r in resend) + ".")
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
    if not receipt_updated:
        text += (" The claim's receipt had moved on and was not updated; the session's webhook rewrites it when it "
                 "finishes the attempt.")
    return text


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
