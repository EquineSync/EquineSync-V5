"""A barn-invoice checkout whose Stripe reply was lost (FF-33-R001, PRs 1 and 2).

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
  amount, fee and pricing version;
* Stripe has not expired it more than RESEND_WINDOW ago (checked before the quote).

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
not release the hold here: the checkout release step does (FF-33-R001 PR 5, Q4 on
#1670; core/checkout_release.py), reading Stripe again.

A session Stripe expired more than RESEND_WINDOW ago is not bound (Q32): a bind's
only exit is the session's expiry event, and Stripe resends an event for 30 days
at most, so it is recorded as EXPIRED_PAST_RESEND and the claim stays
processing, where the checkout release step acts. One expired more recently is bound, and its
next step names when the 30 days end, as does a lookup again (from its row). An
expired session with no readable expiry time is answered 502, as an unreadable
Stripe is, before anything is written.

What a lookup writes. The bind, the claim receipt's move and the lookup's billing-actions
row are written in one MongoDB transaction (as `core/trainer_credit_ledger.py`
does), so either all of them stand or none does: there is no half-written
lookup to recover. Every other answer writes its row in a transaction too. Its
first write holds the invoice (it sets a private field and removes it again, so
the invoice commits unchanged); then it marks the receipt, with the mark's own
audit row. Both writes are conditioned on what was read before Stripe was asked.
A bind, or the checkout's own late reply, that wrote either one first makes the
answer refused as changed_during_read; one that comes after the hold waits for
the answer's commit and then lands, as a reply just after the answer would. So a
negative answer is never recorded beside a session the invoice already held.
The bind writes in the same order (invoice, then receipt).
A bind's answer can still be lost (the response, or the commit's acknowledgement).
A lookup of a checkout an earlier lookup bound is therefore answered from that
lookup's row, with the deliveries to resend, and binds nothing again.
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
RESEND_WINDOW = timedelta(days=30)  # how long `stripe events resend` can resend an event

BOUND = "bound"
NOT_FOUND = "not_found"
MISMATCH = "mismatch"
AMBIGUOUS = "ambiguous"
INCOMPLETE = "incomplete"
QUOTE_CHANGED = "quote_changed"
EXPIRED_PAST_RESEND = "expired_past_resend"

# FF-33-R001 PR 5 (Q4 on #1670): what releases a hold no event can finish (core/checkout_release.py). Each answer that
# said the release was not available yet names it.
RELEASE_STEP = "the checkout release step (FF-33-R001 PR 5, Q4 on #1670)"

EVENTS = "barn_invoice_billing_events"
LEDGER_ACTION = "invoice.checkout_lookup"
CHANGED_DURING_READ = "changed_during_read"
AUDIT_ACTION = "admin.billing.invoice.checkout_lookup"

NEXT_STEP = {
    NOT_FOUND: ("Stripe has no Checkout Session for this attempt in the window read. The invoice stays held; "
                f"release it with {RELEASE_STEP}, which reads Stripe again."),
    MISMATCH: ("Stripe has a Checkout Session for this invoice whose amount, currency, mode or recipient differs from "
               "the attempt. Nothing was bound and the invoice stays held; review the session in Stripe."),
    AMBIGUOUS: ("Stripe has more than one Checkout Session for this invoice in the attempt's window. Nothing was bound "
                "and the invoice stays held; review the sessions in Stripe."),
    INCOMPLETE: ("Stripe's list of sessions in the attempt's window was not read to its end (more sessions than this "
                 "lookup reads, or a page that said more follow but held none). Nothing was bound and the invoice "
                 "stays held."),
    QUOTE_CHANGED: ("Today's payment quote for this invoice differs from the one the attempt claimed. Nothing was "
                    "bound and the invoice stays held."),
    EXPIRED_PAST_RESEND: ("Stripe expired this attempt's Checkout Session unpaid more than 30 days ago. Stripe resends "
                          "an event for 30 days at most (with `stripe events resend`), so binding the session would "
                          "leave the invoice held with no way out. Nothing was bound and the invoice stays held: an "
                          f"attempt this old needs the release: {RELEASE_STEP}."),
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
        return ("This checkout already has its Stripe session recorded; its own webhooks finish it. If Stripe has "
                "expired it unpaid and its expiry event can no longer be resent, release the invoice with "
                f"{RELEASE_STEP}.")
    if command.get("state") != "processing":
        return "This checkout is not waiting on a lost Stripe reply; there is nothing to look up."
    return None


def half_written(invoice: Dict[str, Any], elsewhere: Iterable[str], *, step: str = "This lookup") -> Optional[str]:
    """Why a session on the invoice stops the lookup, or None. A session an earlier attempt recorded
    stays on the invoice after some endings (a returned bank transfer releases the claim and keeps it),
    and a new checkout is then allowed; any other session there is this attempt's own, written by a
    checkout that stopped between its two writes. `step` names what was asked (the checkout release step asks too)."""
    recorded = invoice.get("stripe_checkout_session_id")
    if recorded and recorded not in set(elsewhere):
        return ("This invoice records a Stripe session that its checkout claim does not: the checkout stopped between "
                f"its two writes, so no webhook can finish it. {step} does not cover that; it needs manual "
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


class UnreadableExpiry(Exception):
    """Stripe lists the session as expired with no readable `expires_at`, so its age cannot be checked."""


UNREADABLE_EXPIRY = ("Stripe lists this attempt's session as expired but did not give its expiry time, so its age "
                     "cannot be checked; nothing was changed. Try again.")


def expired_past_resend(session: Dict[str, Any], *, now: datetime) -> bool:
    """Whether Stripe expired this session more than RESEND_WINDOW ago, measured from its `expires_at` (an int
    Stripe always sends: stripe 15.1.0's Session). Stripe expires only an open session, which has taken no
    payment. Its expiry event can no longer be resent, and that event is a bind's only exit, so the session
    is not bound (Q32 on #1670). A session that took a payment is bound however old it is. An expired session
    with no readable `expires_at` raises UnreadableExpiry: its age is unknown, and a bind could leave the
    invoice held for good, so the route answers as for a Stripe it could not read, before anything is written."""
    if session.get("status") != "expired":
        return False
    expires = session.get("expires_at")
    if not isinstance(expires, int):
        raise UnreadableExpiry()
    return now.timestamp() - expires > RESEND_WINDOW.total_seconds()


def resend_deadline(status: Optional[str], expires: Any) -> str:
    """The sentence naming when the 30 days to resend an expired session's expiry event end, or "" for a
    session not expired. Measured from `expires_at`, as expired_past_resend is; Stripe counts from when the
    event was created, which is sooner for a session expired early by hand."""
    if status != "expired" or not isinstance(expires, int):
        return ""
    ends = datetime.fromtimestamp(expires, tz=timezone.utc) + RESEND_WINDOW
    return (" For this session's expiry event, the 30 days from its scheduled expiry time end at "
            f"{ends.strftime('%d %b %Y %H:%M UTC')} (sooner if it was expired early by hand).")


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


async def recorded_elsewhere(db, invoice_id: str, command_id: str) -> List[str]:
    """Sessions other attempts on this invoice recorded. The held attempt's own receipt is left out:
    a bind, or its checkout's own late reply, may record its session while Stripe is read."""
    rows = await db[commands.COLLECTION].find(
        {"invoice_id": invoice_id, "_id": {"$ne": command_id}, "session_id": {"$exists": True}},
        {"session_id": 1}).to_list(1000)
    return [r["session_id"] for r in rows if r.get("session_id")]


def ledger_entry(*, lookup_id: str, invoice: Dict[str, Any], command_id: str, verdict: str, session_id: Optional[str],
                 sessions_seen: List[str], window: Dict[str, int], reason: str, user: Dict[str, Any],
                 now: str) -> Dict[str, Any]:
    """The lookup's billing-actions row, keyed by its audit intent's id."""
    return {
        "id": f"billing_action_{uuid4().hex[:12]}", "action": LEDGER_ACTION, "tier": "platform",
        "lookup_id": lookup_id, "invoice_id": invoice["id"], "barn_id": invoice.get("barn_id"),
        "command_id": command_id, "verdict": verdict, "session_id": session_id, "sessions_seen": sessions_seen,
        "window": window, "reason": reason,
        "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
    }


async def insert_row(db, entry: Dict[str, Any]) -> Dict[str, Any]:
    await db.billing_actions.insert_one(dict(entry))
    return entry


class _InvoiceMoved(Exception):
    """The invoice is no longer as read before Stripe was asked; the transaction is abandoned."""


def _as_read(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """The invoice exactly as read before Stripe was asked (its claim still processing with no session)."""
    command = invoice["financial_command"]
    return {"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary"),
            "financial_command.id": command["id"], "financial_command.state": "processing",
            "financial_command.session_id": {"$exists": False},
            "financial_revision": invoice.get("financial_revision"),
            "stripe_checkout_session_id": invoice.get("stripe_checkout_session_id")}


def _receipt_as_read(invoice: Dict[str, Any]) -> Dict[str, Any]:
    return {"_id": invoice["financial_command"]["id"], "state": "processing", "session_id": {"$exists": False}}


async def _in_transaction(db, apply) -> Optional[Dict[str, Any]]:
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except _InvoiceMoved:
        return None


async def bind_and_record(db, invoice: Dict[str, Any], *, session_id: str, record: Dict[str, Any],
                          row: Dict[str, Any], now_iso: str) -> Optional[Dict[str, Any]]:
    """Record the session on the invoice as the checkout would have, move the claim receipt with it,
    and write the lookup's row, in one transaction: all three stand or none does. The invoice and
    receipt writes are conditioned on both exactly as read before Stripe was asked; when either has
    moved, nothing is written and None is returned. Two lookups at once conflict on the invoice, and
    the one that retries finds it moved."""
    command = invoice["financial_command"]
    pending = {**command, "state": "provider_pending", "session_id": session_id, "updated_at": now_iso}

    async def apply(session):
        changed = await db.invoices.update_one(_as_read(invoice), {"$set": {**record, "financial_command": pending}},
                                               session=session)
        if changed.matched_count != 1:
            raise _InvoiceMoved()
        receipt = await db[commands.COLLECTION].update_one(
            _receipt_as_read(invoice),
            {"$set": {"state": "provider_pending", "session_id": session_id, "updated_at": now_iso,
                      "bound_by_lookup": row["lookup_id"]}}, session=session)
        if receipt.matched_count != 1:
            raise _InvoiceMoved()
        stored = {**row, "bound_at": now_iso}
        await db.billing_actions.insert_one(dict(stored), session=session)
        return stored

    return await _in_transaction(db, apply)


HOLD_FIELD = "checkout_lookup_hold"  # set and removed inside one transaction; never committed
RECEIPT_MARKED = "admin.billing.invoice.checkout_lookup.receipt_marked"


async def record_unbound(db, invoice: Dict[str, Any], row: Dict[str, Any], *,
                         audit_fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Write the row of a lookup that binds nothing, in one transaction, conditioned on the invoice and its
    claim receipt as read before Stripe was asked:
    * first it holds the invoice: it sets HOLD_FIELD and removes it again, so the invoice commits unchanged
      but is in the transaction's writes (a snapshot read alone would not be);
    * then it marks the receipt (`last_lookup_id`), with its own audit row holding the value before and after;
    * then it writes the row.
    The invoice comes first, as in bind_and_record, so the two never wait on each other in opposite orders.
    A bind or the checkout's own late reply that wrote either document first makes it find them moved: None,
    and nothing written. One that writes the invoice after the hold waits for this commit, then lands."""
    from core import audit

    command_id = invoice["financial_command"]["id"]
    scope = _as_read(invoice)

    async def apply(session):
        held = await db.invoices.update_one(scope, {"$set": {HOLD_FIELD: row["lookup_id"]}}, session=session)
        if held.matched_count != 1:
            raise _InvoiceMoved()
        released = await db.invoices.update_one(
            {"id": scope["id"], "barn_id": scope["barn_id"], HOLD_FIELD: row["lookup_id"]},
            {"$unset": {HOLD_FIELD: ""}}, session=session)
        if released.modified_count != 1:
            raise RuntimeError("the invoice's lookup hold was not removed; nothing is written")
        previous = await db[commands.COLLECTION].find_one_and_update(
            _receipt_as_read(invoice), {"$set": {"last_lookup_id": row["lookup_id"]}},
            projection={"last_lookup_id": 1}, session=session)
        if previous is None:
            raise _InvoiceMoved()
        await db.audit_log.insert_one(audit.build_entry(
            action=RECEIPT_MARKED, resource_type="invoice_financial_command", resource_id=command_id,
            status_code=200,
            metadata={"action_id": row["lookup_id"], "invoice_id": invoice["id"], "field": "last_lookup_id",
                      "before": previous.get("last_lookup_id"), "after": row["lookup_id"]},
            **audit_fields), session=session)
        await db.billing_actions.insert_one(dict(row), session=session)
        return row

    return await _in_transaction(db, apply)


async def events_to_resend(db, session_id: str, *, before: str, collection: str = EVENTS) -> List[Dict[str, Any]]:
    """Deliveries for this session that reached us before the bind committed (`before`) and are not
    recorded as applied: failed ones could not match an attempt with no session, and one still being
    processed may have read the invoice before the bind. Resending one that turns out applied is
    answered as a duplicate. `collection` is the webhook ledger (provider invoices keep their own)."""
    rows = await db[collection].find({"object_id": session_id, "processing_status": {"$in": ["failed", "processing"]},
                                      "received_at": {"$lt": before}},
                                     {"_id": 0, "id": 1, "type": 1, "processing_status": 1}).to_list(50)
    return [{"id": r.get("id"), "type": r.get("type"), "processing_status": r.get("processing_status")} for r in rows]


async def note_audit(db, lookup_id: str, recorded: Optional[bool], *, action: str = LEDGER_ACTION) -> None:
    """Keep on the row whether the audit outcome row was stored: required_action reports its loss
    on the handle and never raises, because the effect has already happened."""
    await db.billing_actions.update_one({"lookup_id": lookup_id, "action": action},
                                        {"$set": {"audit_outcome_recorded": recorded}})


RESEND_LIMIT = (" Stripe resends an event from its Dashboard for 15 days after the event was created, and with "
                "`stripe events resend` for 30; an older event cannot be resent.")
# What follows the limits where no event can finish the attempt any more: for an expired session, the checkout release
# step (FF-33-R001 PR 5). Where the session may be paid, the settle step follows instead (the review of the settle PR: an
# answer never says both).
RELEASE_PAST_LIMIT = f" Past that, release the invoice with {RELEASE_STEP}."
# The settle step's answer for a checkout its own events ended, an expiry or a returned bank transfer, whose release of
# the claim has not finished (`checkout_settle.RELEASING`): what follows the limits for each.
RELEASING_PAST_LIMIT = (" If it was a returned bank transfer, the invoice then stays held. If it was an expiry, release "
                        f"the invoice with {RELEASE_STEP}.")
# And beside the settle step for a session not paid at the bind, what else it can have become (the second review of
# the settle PR): an expiry whose event can no longer be resent needs the release step, and a returned bank transfer's
# leaves the invoice held.
UNPAID_PAST_LIMIT = (" If it expired instead, and that event can no longer be resent, release the invoice with "
                     f"{RELEASE_STEP}; if it was returned instead, and that event can no longer be resent, the invoice "
                     "stays held.")
# A session complete but unpaid is a bank transfer: it settles or is returned, and cannot expire (the third review).
RETURNED_PAST_LIMIT = " If it was returned instead, and that event can no longer be resent, the invoice stays held."

# Q33 on #1670: a payment event that can no longer be resent is no longer a dead end; the checkout settle step settles
# the invoice from Stripe's record of the payment (core/checkout_settle.py), behind the same switch as each lookup.
SETTLE_STEP = (" If its payment event can no longer be resent, settle the invoice from Stripe's record of the payment "
               "with the checkout settle step (FF-33-R001, Q33 on #1670).")

# With the webhook record unreadable: the webhook answers 200 to a delivery it records as not applied, so Stripe shows it
# delivered, and the operator resends this session's events whatever Stripe shows (CodeRabbit on #1714).
UNREAD_RESEND = ("resend this session's events from Stripe, including any it shows as delivered: a delivery that "
                 "reached us before the session was recorded was acknowledged but not applied, and one already applied "
                 "is answered as a duplicate.")

# Q33 for a session not paid at the bind, which may have been paid since (CodeRabbit on #1714): said as a possibility.
SETTLE_STEP_IF_PAID = (" If Stripe now shows it as paid and its payment event can no longer be resent, settle the invoice "
                       "from Stripe's record of the payment with the checkout settle step (FF-33-R001, Q33 on #1670).")

UNCONFIRMED = ("The lookup could not confirm whether it recorded the session; nothing is recorded unless all of its "
               "writes were. Run the lookup again: if the session was recorded, it answers with the earlier lookup "
               "and any deliveries to resend, and binds nothing; if not, it looks up again.")

UNRECORDED = ("The lookup's record could not be confirmed; the invoice was not changed. Run the lookup again.")

# A server with the switch on but no Stripe key (CodeRabbit on #1714): nothing is looked up or written.
STRIPE_NOT_CONFIGURED = ("Stripe is not configured on this server, so nothing was looked up; the invoice was not changed "
                         "and stays held.")

ALREADY_BOUND = "already_bound_by_lookup"


async def earlier_bind(db, invoice: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The row of the lookup that recorded this held checkout's session, or None. Its answer may never
    have reached the operator (a lost response, or a commit the lookup could not confirm), so a lookup
    of it again is answered from this row, never by binding again."""
    command = invoice.get("financial_command") or {}
    if not command.get("session_id"):
        return None
    return await db.billing_actions.find_one(
        {"action": LEDGER_ACTION, "command_id": command.get("id"), "session_id": command["session_id"],
         "verdict": BOUND}, {"_id": 0})


# A lookup again is answered from the bind's row, whose statuses are the session's then, never Stripe's now
# (CodeRabbit on #1714 and the seventh to tenth independent reviews). Each answer is three parts: what the webhook
# record shows, what the session was at the bind and can have become since, and a resend where one can help.
_AT_BIND = {
    "paid": ("The session was paid when it was bound; its own webhooks finish the attempt.",
             " If the invoice still shows this attempt held, resend its events from Stripe."),
    "unknown": ("Its payment status was not recorded when it was bound, so it may already be paid; its own webhooks "
                "finish the attempt.",
                " If the invoice still shows this attempt held, resend its events from Stripe."),
    # An open session may still be open, or have completed as a bank transfer since returned (the eleventh review).
    "open": ("The session was open and unpaid when it was bound, so it may since have been paid or expired; its own "
             "webhooks finish the attempt either way, as an expiry releases the invoice.",
             " If it was paid or has expired, or completed as a bank transfer that has since settled or been returned, "
             "and the invoice still shows this attempt held, resend its events from Stripe."),
    "complete": ("The session was complete but not yet paid when it was bound: a bank transfer, which "
                 "checkout.session.async_payment_succeeded settles or checkout.session.async_payment_failed marks "
                 "returned.",
                 " If it has settled or been returned and the invoice still shows this attempt held, resend its events "
                 "from Stripe."),
    "expired": ("The session had already expired unpaid when it was bound, so its expiry event releases the invoice.",
                " If the invoice still shows this attempt held, resend that event from Stripe."),
    None: ("The session was not paid when it was bound, so it may since have been paid or expired.",
           " If it was paid or has expired, or completed as a bank transfer that has since settled or been returned, "
           "and the invoice still shows this attempt held, resend its events from Stripe."),
}

BANK_TRANSFER_PENDING = ("Stripe reports it complete but not yet paid: a bank transfer, which "
                         "checkout.session.async_payment_succeeded settles or checkout.session.async_payment_failed "
                         "marks returned.")


def already_bound(row: Dict[str, Any], resend: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """The 409 answer to a lookup of a checkout an earlier lookup bound: that lookup's row, and the
    deliveries of the session's events received before now that are not recorded as applied. A session that
    was paid when it was bound is answered as the bind was (Q33 on #1670). A row from before rows kept the
    session's payment status is answered as one that may be paid, never as one still to be paid, unless its
    session was open or expired then: neither was paid. An unpaid one is answered by its session's status then."""
    status = row.get("session_status")
    unknown = "session_payment_status" not in row and status not in {"open", "expired"}
    paid = row.get("session_payment_status") == "paid"
    then, advice = _AT_BIND["paid" if paid else "unknown" if unknown else status if status in _AT_BIND else None]
    if resend is None:
        record = ("The webhook record could not be read, so deliveries of its events that may not have been applied "
                  "are not listed; " + UNREAD_RESEND)
    elif resend:
        record = ("These deliveries of its events are not recorded as applied; resend them from Stripe (one already "
                  "applied is answered as a duplicate): " + ", ".join(r["id"] for r in resend) + ".")
    else:
        record = "No unapplied delivery of its events is on record here."
    return {"code": ALREADY_BOUND,
            "message": (f"An earlier lookup recorded this checkout's Stripe session {row['session_id']}; nothing was "
                        "looked up again."),
            "action": row, "events_to_resend": resend,
            "next_step": (record + " " + then + (advice if resend == [] else "") + RESEND_LIMIT
                          # A status not kept is no proof of payment: a complete session may be a bank transfer
                          # since returned (CodeRabbit on #1783).
                          + (SETTLE_STEP if paid else SETTLE_STEP_IF_PAID
                             + (RETURNED_PAST_LIMIT if status == "complete" else UNPAID_PAST_LIMIT)
                             if status != "expired" else RELEASE_PAST_LIMIT)
                          + resend_deadline(status, row.get("session_expires_at")))}


def bound_next_step(session: Dict[str, Any], resend: Optional[List[Dict[str, Any]]], *, now: datetime) -> str:
    """The next step a bind's answer gives, worded by what the session can still do (the tenth independent review
    read every combination): a record that could not be read is never called empty, and a bank transfer still to
    settle is named as one."""
    status = session.get("status")
    expires = session.get("expires_at")
    bank_transfer = status == "complete" and session.get("payment_status") != "paid"
    unread, resend = resend is None, resend or []
    if resend:
        reported = BANK_TRANSFER_PENDING if bank_transfer else f"Stripe reports it {status}."
        text = (f"The session is recorded on the invoice. {reported} These deliveries of its events "
                "reached us before it was recorded, so they may not have been applied; resend them from Stripe (one "
                "already applied is answered as a duplicate): " + ", ".join(r["id"] for r in resend) + ".")
    elif status == "open" and isinstance(expires, int) and expires <= now.timestamp():
        text = ("The session is recorded on the invoice. Stripe still lists it open, but its expiry time has passed; "
                "unless it was completed first, Stripe expires it and its expiry event releases the invoice.")
    elif status == "open":
        when = (datetime.fromtimestamp(expires, tz=timezone.utc).strftime("%d %b %Y %H:%M UTC")
                if isinstance(expires, int) else "its expiry time")
        text = (f"The session is recorded on the invoice. Stripe expires it unpaid at {when} unless it is completed "
                "first. "
                "Either way its own webhooks finish the attempt: an expiry releases the invoice. A card payment "
                "settles it through checkout.session.completed. A bank transfer completes unpaid and stays "
                "processing until checkout.session.async_payment_succeeded settles it, or "
                "checkout.session.async_payment_failed marks it returned.")
    elif bank_transfer:
        text = "The session is recorded on the invoice. " + BANK_TRANSFER_PENDING
        if not unread:
            text += (" No unapplied delivery of its events is on record here; if it has settled or been returned and "
                     "the invoice still shows this attempt held, resend its events from Stripe.")
    elif unread:
        text = f"The session is recorded on the invoice. Stripe reports it {status}."
    else:
        text = (f"The session is recorded on the invoice. Stripe reports it {status}, and no unapplied delivery of its "
                "events is on record here; if the invoice still shows this attempt held, resend its events from "
                "Stripe.")
    if unread:
        text += (" The webhook record could not be read, so deliveries answered before the bind are not listed; "
                 + UNREAD_RESEND)
    asks = bool(resend or unread or status != "open")  # the text asks for a resend
    if session.get("payment_status") == "paid":  # Q33 on #1670: the checkout settle step
        settle = SETTLE_STEP
    elif status != "expired" and asks:  # it may be paid yet (CodeRabbit on #1714), or expired or returned
        settle = SETTLE_STEP_IF_PAID + (RETURNED_PAST_LIMIT if bank_transfer else UNPAID_PAST_LIMIT)
    else:
        settle = ""
    text += (RESEND_LIMIT + (settle or RELEASE_PAST_LIMIT)) if asks else settle
    return text + resend_deadline(status, expires)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
