"""Credit a payer holds with a barn from an overpayment (FF-34-R004; founder, 2 Nov 2026, lead
session 07:21Z).

When a payer pays more than they owe, the surplus stays the payer's credit with that barn, even if
the horse is later sold or moved: one wallet per (barn, payer), with no horse in its key, and an
append-only entry log. The barn keeps the money it received, so the credit is the barn's obligation
to that payer; nothing here calls Stripe.

Slice A (this module):
* ``record_overpayment``: the issuer records the full amount received. The invoice is settled
  through the normal journal for what it owed, and the excess is issued to the payer's wallet.
* ``apply_credit``: credit pays down another open invoice of the same payer at the same barn, as a
  journal ``credit`` entry that names the wallet entry it came from.
Slice B:
* ``propose_transfer`` / ``decide_transfer``: credit moves to another person only with the payer's
  consent. The barn proposes an amount and an adult with an account at the same barn; only the payer
  accepts, which moves both sides in one transaction. The payer may decline; a proposal not decided in
  TRANSFER_DAYS lapses. Nothing is held meanwhile, so the payer's credit is checked again on acceptance.
* ``refund_credit``: the barn pays credit back by the original payment method, the method of the
  payment whose surplus it was, never more than that surplus. EquineSync records the refund the barn
  made; nothing calls a processor. Above refund_approval's $500, while ``refund_approval`` is on, a
  second person with the barn's billing authority must approve it, under FF-34-R002's rules
  (lead ruling 2 Nov, founder may overrule): measured on the amount refunded, each refund on its own,
  the requester may withdraw, another person may decline, a request expires after 30 days. Approving
  writes the refund and closes the request in one transaction.

Each wallet write carries a unique ``source_ref``, so the same request twice moves nothing again. The
journal has its own command claim, so the two writes cannot share a transaction; each operation is
ordered so a stop between them is safe to retry: an overpayment writes the journal first (a replay
reads the excess from the recorded payment, not the balance now owed), and an application takes the
credit first and gives it back if the journal refuses.

Behind ``FINANCE_FEATURES=barn_credit`` (off unless named).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException

from core import finance_features

FEATURE = finance_features.BARN_CREDIT
WALLETS = "barn_credit_wallets"
ENTRIES = "barn_credit_entries"
_indexed: set = set()
TRANSFERS = "barn_credit_transfers"
REFUND_APPROVALS = "barn_credit_refund_approvals"
TRANSFER_DAYS = 30
GIVEN_BACK = "This application was refused and its credit given back; ask again as a new request"


def enabled(env=None) -> bool:
    return finance_features.enabled(FEATURE, env)


def require_enabled() -> None:
    if not enabled():
        raise HTTPException(404, "Not found")


def wallet_id(barn_id: str, payer_user_id: str) -> str:
    return f"{barn_id}:{payer_user_id}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    name = getattr(db, "name", "")
    if name not in _indexed:
        await db[ENTRIES].create_index("source_ref", unique=True, name="barn_credit_entries_one_per_source")
        _indexed.add(name)


async def in_transaction(db, apply):
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _entry(db, session, *, barn_id: str, payer_user_id: str, kind: str, delta: int, source_ref: str,
                 at: str, actor_id: Optional[str], **fields) -> Dict[str, Any]:
    """Inside a transaction: one entry and its wallet change. ``delta`` is signed; a spend never takes
    the wallet below zero. The same ``source_ref`` returns its first entry and changes nothing."""
    wid = wallet_id(barn_id, payer_user_id)
    prior = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0}, session=session)
    if prior:
        return prior
    if delta < 0:
        changed = await db[WALLETS].update_one({"_id": wid, "balance_cents": {"$gte": -delta}},
                                               {"$inc": {"balance_cents": delta, "spent_cents": -delta},
                                                "$set": {"updated_at": at}}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, "The payer's credit with this barn is less than that amount")
    else:
        await db[WALLETS].update_one(
            {"_id": wid},
            {"$inc": {"balance_cents": delta,
                      **({"issued_cents": delta} if kind in ("surplus", "transferred_in") else {}),
                      **({"spent_cents": -delta} if kind == "returned" else {})},
             "$set": {"updated_at": at},
             "$setOnInsert": {"barn_id": barn_id, "payer_user_id": payer_user_id, "created_at": at}},
            upsert=True, session=session)
    entry = {"id": str(uuid.uuid4()), "wallet_id": wid, "barn_id": barn_id, "payer_user_id": payer_user_id,
             "kind": kind, "amount_cents": abs(delta), "source_ref": source_ref, "actor_id": actor_id, "at": at, **fields}
    await db[ENTRIES].insert_one(dict(entry), session=session)
    return entry


async def _write(db, **kwargs) -> Dict[str, Any]:
    """One entry and its wallet change, together, in their own transaction."""
    await ensure_indexes(db)
    return await in_transaction(db, lambda session: _entry(db, session, **kwargs))


def _payer(invoice: Dict[str, Any]) -> str:
    payer = invoice.get("owner_id")
    if not payer:
        raise HTTPException(409, "This invoice has no payer to hold credit")
    return payer


def _barn_invoice(invoice: Dict[str, Any]) -> None:
    if invoice.get("trainer_program_id") or invoice.get("issuer_kind") == "trainer_program":
        raise HTTPException(409, "Barn credit is held with a barn; a trainer's invoice is not covered")


def _recorded(invoice: Dict[str, Any], user_id: str, request_id: str, mark: str) -> Optional[Dict[str, Any]]:
    """The journal entry this request wrote, only if it is the barn credit entry it should be."""
    return next((e for e in (invoice.get("financial_ledger") or {}).get("entries", [])
                 if e.get("request_id") == request_id and e.get("recorded_by") == user_id
                 and e.get("barn_credit") == mark), None)


async def record_overpayment(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any], *,
                             remaining_cents: Callable[[Dict[str, Any]], int],
                             record: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
                             current: Callable[[], Awaitable[Dict[str, Any]]]) -> Dict[str, Any]:
    """The full amount received settles what the invoice owed; the rest becomes the payer's credit.
    ``record`` writes one journal entry (authority checked inside); ``current`` re-reads the invoice."""
    _barn_invoice(invoice)
    payer = _payer(invoice)
    received = body["amount_received_cents"]
    prior = _recorded(invoice, user["id"], body["request_id"], "surplus_payment")
    if prior is None:
        owed = remaining_cents(invoice)
        if received <= owed:
            raise HTTPException(422, "That is not more than the invoice owes; record it as a payment")
        result = await record({**{k: body[k] for k in ("request_id", "reason", "evidence_reference", "payment_method",
                                                       "received_date", "confirmed")},
                               "kind": "external_payment", "amount_cents": owed,
                               "barn_credit": "surplus_payment", "amount_received_cents": received})
        prior = _recorded(await current(), user["id"], body["request_id"], "surplus_payment")
        if prior is None:
            raise HTTPException(409, "The payment was not recorded; check the invoice before trying again")
    else:
        result = {"state": "completed", "invoice_id": invoice["id"], "entry_id": prior["id"]}
    # The amount received is the one recorded with the payment, never a retry's.
    if prior.get("amount_received_cents") != received:
        raise HTTPException(409, "This request was recorded with a different amount received")
    excess = received - int(prior["amount_cents"])
    if excess <= 0:
        raise HTTPException(409, "This request was recorded with a different amount received")
    entry = await _write(db, barn_id=invoice["barn_id"], payer_user_id=payer, kind="surplus", delta=excess,
                         source_ref=f"overpayment:{invoice['barn_id']}:{invoice['id']}:{user['id']}:{body['request_id']}",
                         at=_now(), actor_id=user["id"], invoice_id=invoice["id"], payment_entry_id=prior["id"],
                         # From the recorded payment, never a retry's body: the credit carries the payment's
                         # own method (a refund of it goes back that way) and evidence.
                         payment_method=prior.get("payment_method"), evidence_reference=prior.get("evidence_reference"),
                         reason=prior.get("reason"))
    return {**result, "credit": view(entry)}


async def apply_credit(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any], *,
                       remaining_cents: Callable[[Dict[str, Any]], int],
                       record: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
                       current: Callable[[], Awaitable[Dict[str, Any]]]) -> Dict[str, Any]:
    """Pay down this open invoice from its payer's credit with the same barn."""
    _barn_invoice(invoice)
    payer = _payer(invoice)
    amount = body["amount_cents"]
    source_ref = f"apply:{invoice['barn_id']}:{invoice['id']}:{user['id']}:{body['request_id']}"
    if await db[ENTRIES].find_one({"source_ref": f"{source_ref}:returned"}, {"_id": 1}):
        raise HTTPException(409, GIVEN_BACK)
    taken = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0})
    if taken is None and amount > remaining_cents(invoice):
        raise HTTPException(422, "That is more than the invoice owes")
    at = _now()
    taken = taken or await _write(db, barn_id=invoice["barn_id"], payer_user_id=payer, kind="applied", delta=-amount,
                                  source_ref=source_ref, at=at, actor_id=user["id"], invoice_id=invoice["id"])
    if taken.get("amount_cents") != amount:
        raise HTTPException(409, "This request was recorded with a different amount")

    async def not_given_back(_current):
        # Run by the journal again after it claims the invoice's command: once the credit has been given
        # back (under that same command, below), this request can never write its journal entry.
        if await db[ENTRIES].find_one({"source_ref": f"{source_ref}:returned"}, {"_id": 1}):
            raise HTTPException(409, GIVEN_BACK)
    try:
        result = await record({"request_id": body["request_id"], "kind": "credit", "amount_cents": amount,
                               "reason": body["reason"], "evidence_reference": f"barn-credit:{taken['id']}",
                               "confirmed": True, "barn_credit": "applied"}, guard=not_given_back)
    except HTTPException as refused:
        # The credit goes back only when nothing can still write the entry: never on a busy invoice or
        # while another request holds its command (a duplicate of this one may be writing it now).
        from core.invoice_financial_commands import BUSY
        latest = await current()
        written = _recorded(latest, user["id"], body["request_id"], "applied")
        if written is not None:
            return {"state": "completed", "invoice_id": invoice["id"], "entry_id": written["id"], "credit": view(taken)}
        if refused.detail == GIVEN_BACK:
            raise
        if refused.detail == BUSY or latest.get("financial_command"):
            raise HTTPException(409, "This invoice is being updated; repeat the same request to finish it") from None
        # Give the credit back while holding the invoice's command: the journal claims the same command to
        # write, so no duplicate of this request can write the entry meanwhile. The claim compares the
        # invoice read above, so an entry written since then refuses it, and the request is repeated.
        from core import invoice_financial_commands as commands
        held = await commands.claim(db, latest, actor_id=user["id"], actor=user, kind="barn_credit_give_back",
                                    details={"request_id": body["request_id"], "amount_cents": amount})
        try:
            await _write(db, barn_id=invoice["barn_id"], payer_user_id=payer, kind="returned", delta=amount,
                         source_ref=f"{source_ref}:returned", at=_now(), actor_id=user["id"], invoice_id=invoice["id"])
        except BaseException:
            await commands.finish(db, latest, held, state="rejected")
            raise
        await commands.finish(db, latest, held)
        raise
    return {**result, "credit": view(taken)}


def view(entry: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "kind", "amount_cents", "invoice_id", "payment_method", "at", "reason", "surplus_entry_id",
            "refund_date")
    return {k: entry.get(k) for k in keys}


async def wallets(db, *, barn_id: str, payer_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query = {"barn_id": barn_id, **({"payer_user_id": payer_user_id} if payer_user_id else {})}
    rows = await db[WALLETS].find(query, {"_id": 0}).sort("payer_user_id", 1).to_list(500)
    return [{k: r.get(k) for k in ("payer_user_id", "balance_cents", "issued_cents", "spent_cents", "updated_at")} for r in rows]


async def wallets_for_payer(db, payer_user_id: str) -> List[Dict[str, Any]]:
    """One payer's wallets at every barn, for the payer's own view."""
    rows = await db[WALLETS].find({"payer_user_id": payer_user_id}, {"_id": 0}).sort("barn_id", 1).to_list(500)
    return [{k: r.get(k) for k in ("barn_id", "balance_cents", "updated_at")} for r in rows]


async def entries(db, *, barn_id: str, payer_user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    rows = await db[ENTRIES].find({"wallet_id": wallet_id(barn_id, payer_user_id)}, {"_id": 0}).sort("at", -1).to_list(limit)
    return [view(r) for r in rows]


# ---------------- transfer to another person, with the payer's consent (slice B) ----------------
NOT_ELIGIBLE = "Credit can move only to another adult with an account at this barn"
NOT_WAITING = "This transfer is no longer waiting for your answer"


def transfer_view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "barn_id", "payer_user_id", "recipient_user_id", "amount_cents", "reason", "status",
            "proposed_at", "expires_at", "decided_at")
    return {k: row.get(k) for k in keys}


async def _eligible_recipient(db, barn_id: str, recipient_id: str, payer_id: str) -> Dict[str, Any]:
    from core import billing_access, billing_age
    from core.active_barn import barns_for
    person = None if recipient_id == payer_id else await db.users.find_one({"id": recipient_id}, {"_id": 0})
    if (not person or not billing_age.available(person) or billing_access.is_minor_account(person)
            or await billing_age.age_conflict(db, person)):
        raise HTTPException(422, NOT_ELIGIBLE)
    if not any(b.get("barn_id") == barn_id for b in await barns_for(db, dict(person))):
        raise HTTPException(422, NOT_ELIGIBLE)
    return person


async def _balance(db, barn_id: str, payer_user_id: str) -> int:
    row = await db[WALLETS].find_one({"_id": wallet_id(barn_id, payer_user_id)}, {"balance_cents": 1})
    return int((row or {}).get("balance_cents") or 0)


async def propose_transfer(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The barn asks this invoice's payer to move some of their credit to another person."""
    from datetime import timedelta
    from pymongo.errors import DuplicateKeyError
    _barn_invoice(invoice)
    payer, barn = _payer(invoice), invoice["barn_id"]
    tid = f"transfer:{barn}:{invoice['id']}:{user['id']}:{body['request_id']}"
    prior = await db[TRANSFERS].find_one({"_id": tid}, {"_id": 0})
    if prior is None:
        await _eligible_recipient(db, barn, body["recipient_user_id"], payer)
        if body["amount_cents"] > await _balance(db, barn, payer):
            raise HTTPException(409, "The payer's credit with this barn is less than that amount")
        now = datetime.now(timezone.utc)
        row = {"id": str(uuid.uuid4()), "barn_id": barn, "payer_user_id": payer, "invoice_id": invoice["id"],
               "recipient_user_id": body["recipient_user_id"], "amount_cents": body["amount_cents"],
               "reason": body["reason"], "status": "proposed", "proposed_by": user["id"],
               "proposed_at": now.isoformat(), "expires_at": (now + timedelta(days=TRANSFER_DAYS)).isoformat()}
        try:
            await db[TRANSFERS].insert_one({"_id": tid, **row})
            prior = row
        except DuplicateKeyError:
            prior = await db[TRANSFERS].find_one({"_id": tid}, {"_id": 0})
    if (prior["recipient_user_id"], prior["amount_cents"]) != (body["recipient_user_id"], body["amount_cents"]):
        raise HTTPException(409, "This request was recorded with a different person or amount")
    if prior["status"] == "proposed":
        await _notify_payer(db, prior)  # idempotent; finishes a send that failed
    return transfer_view(prior)


async def _notify_payer(db, row: Dict[str, Any]) -> None:
    notice_id = f"barncredit-transfer-{row['id']}"
    await db.notifications.update_one({"_id": notice_id}, {"$setOnInsert": {
        "id": notice_id, "user_id": row["payer_user_id"], "event_id": row["id"],
        "event_type": "billing.barn_credit_transfer_proposed", "category": "billing",
        "title": "Your barn asks to move some of your credit",
        "summary": f"Your barn asks to move ${row['amount_cents'] / 100:,.2f} of your credit with it to another "
                   "person. Nothing moves unless you accept.",
        "link": "/billing", "link_label": "Review", "task_id": None, "subject_horse_ids": [],
        "occurred_at": row["proposed_at"], "read_at": None, "created_at": row["proposed_at"]}}, upsert=True)


async def pending_transfers(db, payer_user_id: str) -> List[Dict[str, Any]]:
    now = datetime.now(timezone.utc).isoformat()
    rows = await db[TRANSFERS].find({"payer_user_id": payer_user_id, "status": "proposed", "expires_at": {"$gt": now}},
                                    {"_id": 0}).sort("proposed_at", -1).to_list(100)
    return [transfer_view(r) for r in rows]


async def decide_transfer(db, user: Dict[str, Any], transfer_id: str, *, accept: bool) -> Dict[str, Any]:
    """The payer's answer. Accepting is the payer's consent: both wallets and the proposal change together."""
    from core import billing_access
    billing_access.require_not_minor(user)
    row = await db[TRANSFERS].find_one({"id": transfer_id, "payer_user_id": user["id"]})
    if not row:
        raise HTTPException(404, "Not found")
    wanted = "accepted" if accept else "declined"
    if row["status"] == wanted:
        return transfer_view(row)  # the same answer again
    if row["status"] != "proposed":
        raise HTTPException(409, NOT_WAITING)
    at = _now()
    if row["expires_at"] <= at:
        await db[TRANSFERS].update_one({"_id": row["_id"], "status": "proposed"}, {"$set": {"status": "expired"}})
        raise HTTPException(409, NOT_WAITING)
    if not accept:
        changed = await db[TRANSFERS].update_one({"_id": row["_id"], "status": "proposed"},
                                                 {"$set": {"status": "declined", "decided_at": at}})
        if changed.matched_count != 1:
            raise HTTPException(409, NOT_WAITING)
        return transfer_view({**row, "status": "declined", "decided_at": at})
    await _eligible_recipient(db, row["barn_id"], row["recipient_user_id"], row["payer_user_id"])
    await ensure_indexes(db)

    async def apply(session):
        changed = await db[TRANSFERS].update_one({"_id": row["_id"], "status": "proposed"},
                                                 {"$set": {"status": "accepted", "decided_at": at}}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, NOT_WAITING)
        shared = {"barn_id": row["barn_id"], "at": at, "actor_id": user["id"], "transfer_id": row["id"],
                  "reason": row["reason"]}
        await _entry(db, session, payer_user_id=row["payer_user_id"], kind="transferred_out", delta=-row["amount_cents"],
                     source_ref=f"{row['_id']}:out", counterparty_user_id=row["recipient_user_id"], **shared)
        await _entry(db, session, payer_user_id=row["recipient_user_id"], kind="transferred_in", delta=row["amount_cents"],
                     source_ref=f"{row['_id']}:in", counterparty_user_id=row["payer_user_id"], **shared)
    await in_transaction(db, apply)
    return transfer_view({**row, "status": "accepted", "decided_at": at})


# ---------------- refund by the original payment method (slice B) ----------------
NOT_REFUNDABLE = "That is more than is left of that payment's surplus to refund"


async def _surplus(db, invoice: Dict[str, Any], payer: str, surplus_entry_id: str) -> Dict[str, Any]:
    row = await db[ENTRIES].find_one({"id": surplus_entry_id, "kind": "surplus", "barn_id": invoice["barn_id"],
                                      "payer_user_id": payer, "invoice_id": invoice["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "That credit was not found on this invoice")
    return row


async def _refund_in(db, session, *, surplus: Dict[str, Any], amount: int, source_ref: str, actor_id: str,
                     **fields) -> Dict[str, Any]:
    """Inside a transaction: the refund entry, capped at what is left of its surplus. The wallet is the
    serialization point (every entry changes it), so two refunds racing for one surplus cannot both pass."""
    prior = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0}, session=session)
    if prior:
        return prior
    done = await db[ENTRIES].find({"surplus_entry_id": surplus["id"], "kind": "refunded"},
                                  {"amount_cents": 1}, session=session).to_list(1000)
    if sum(int(e["amount_cents"]) for e in done) + amount > int(surplus["amount_cents"]):
        raise HTTPException(409, NOT_REFUNDABLE)
    return await _entry(db, session, barn_id=surplus["barn_id"], payer_user_id=surplus["payer_user_id"],
                        kind="refunded", delta=-amount, source_ref=source_ref, at=_now(), actor_id=actor_id,
                        surplus_entry_id=surplus["id"], invoice_id=surplus.get("invoice_id"),
                        payment_method=surplus.get("payment_method"), **fields)


def _refund_view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "invoice_id", "surplus_entry_id", "amount_cents", "payment_method", "reason", "state",
            "requested_by", "decided_by", "created_at", "decided_at")
    return {k: row.get(k) for k in keys}


async def refund_credit(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """Record the barn paying credit back by the surplus payment's own method, or keep it for a second
    approver when it is above refund_approval's threshold while that switch is on."""
    from core import refund_approval
    _barn_invoice(invoice)
    payer = _payer(invoice)
    surplus = await _surplus(db, invoice, payer, body["surplus_entry_id"])
    amount = body["amount_cents"]
    # One request id is one refund, whichever surplus it names: its content must match on a replay.
    source_ref = f"refund:{invoice['barn_id']}:{invoice['id']}:{user['id']}:{body['request_id']}"
    details = {"evidence_reference": body["evidence_reference"], "refund_date": body["refund_date"],
               "reason": body["reason"]}
    recorded = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0})
    if recorded:
        _same_refund(recorded, surplus["id"], amount, details)
        return {"state": "completed", "credit": view(recorded), "created": False}
    if refund_approval.enabled() and amount > refund_approval.THRESHOLD_CENTS:
        kept, created = await _keep_refund(db, user, invoice, surplus, amount, source_ref, body, details)
        return {"state": "awaiting_second_approval", "approval": kept, "created": created}
    await ensure_indexes(db)
    entry = await in_transaction(db, lambda session: _refund_in(db, session, surplus=surplus, amount=amount,
                                                                source_ref=source_ref, actor_id=user["id"], **details))
    return {"state": "completed", "credit": view(entry), "created": True}


def _same_refund(row: Dict[str, Any], surplus_id: str, amount: int, details: Dict[str, Any]) -> None:
    if (row.get("surplus_entry_id"), row.get("amount_cents"), *(row.get(k) for k in details)) != (
            surplus_id, amount, *details.values()):
        raise HTTPException(409, "This refund request contains different content")


async def _keep_refund(db, user, invoice, surplus, amount, source_ref, body, details) -> Dict[str, Any]:
    from pymongo.errors import DuplicateKeyError
    from core import refund_approval
    key = f"creditrefund:{source_ref}"
    existing = await db[REFUND_APPROVALS].find_one({"_id": key}, {"_id": 0})
    created = False
    if existing is None:
        # Checked now as well as on approval, so a request nobody could approve is not kept waiting.
        done = await db[ENTRIES].find({"surplus_entry_id": surplus["id"], "kind": "refunded"},
                                      {"amount_cents": 1}).to_list(1000)
        if sum(int(e["amount_cents"]) for e in done) + amount > int(surplus["amount_cents"]):
            raise HTTPException(409, NOT_REFUNDABLE)
        if amount > await _balance(db, surplus["barn_id"], surplus["payer_user_id"]):
            raise HTTPException(409, "The payer's credit with this barn is less than that amount")
        at = _now()
        row = {"id": f"creditrefund-{uuid.uuid4().hex}", "invoice_id": invoice["id"], "barn_id": invoice["barn_id"],
               "payer_user_id": surplus["payer_user_id"], "surplus_entry_id": surplus["id"], "amount_cents": amount,
               "payment_method": surplus.get("payment_method"), "source_ref": source_ref, "requested_by": user["id"],
               "request_id": body["request_id"], "state": refund_approval.PENDING, "created_at": at, "updated_at": at,
               **details}
        try:
            await db[REFUND_APPROVALS].insert_one({"_id": key, **row})
            existing, created = row, True
        except DuplicateKeyError:
            existing = await db[REFUND_APPROVALS].find_one({"_id": key}, {"_id": 0})
    _same_refund(existing, surplus["id"], amount, details)
    if existing["state"] != refund_approval.PENDING:
        raise HTTPException(409, f"This refund request was {existing['state']}; ask again as a new request")
    await _notify_refund(db, existing, invoice)  # idempotent; finishes a send that failed
    return _refund_view(existing), created


async def _notify_refund(db, row: Dict[str, Any], invoice: Dict[str, Any]) -> None:
    from core.chargeback_intake import barn_billing_authority
    label = invoice.get("invoice_number") or invoice["id"]
    for uid in await barn_billing_authority(db, invoice.get("barn_id") or "primary"):
        if uid == row["requested_by"]:
            continue
        notice_id = f"{row['id']}-requested-{uid}"
        await db.notifications.update_one({"_id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": uid, "event_id": invoice["id"],
            "event_type": "billing.barn_credit_refund_approval_requested", "category": "billing",
            "title": "A credit refund needs a second approval",
            "summary": f"A refund of ${row['amount_cents'] / 100:,.2f} of a payer's credit (from invoice {label}) "
                       "is waiting for a second approval. Review it before it is recorded.",
            "link": f"/billing/invoices/{invoice['id']}", "link_label": "Review", "task_id": None,
            "subject_horse_ids": [], "occurred_at": row["created_at"], "read_at": None,
            "created_at": row["created_at"]}}, upsert=True)


async def _waiting_refund(db, invoice: Dict[str, Any], approval_id: str) -> Dict[str, Any]:
    from datetime import timedelta
    from core import refund_approval as R
    row = await db[REFUND_APPROVALS].find_one({"id": approval_id, "invoice_id": invoice["id"]})
    if not row:
        raise HTTPException(404, "Refund approval not found")
    if row["state"] != R.PENDING:
        raise HTTPException(409, "This refund is no longer waiting for approval")
    if datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"]) > timedelta(days=R.EXPIRY_DAYS):
        await db[REFUND_APPROVALS].update_one({"_id": row["_id"], "state": R.PENDING},
                                              {"$set": {"state": R.EXPIRED, "updated_at": _now()}})
        raise HTTPException(409, "This refund request expired; ask again if it is still wanted")
    return row


async def approve_credit_refund(db, user: Dict[str, Any], invoice: Dict[str, Any], approval_id: str) -> Dict[str, Any]:
    """A second person with the barn's billing authority records the refund as requested."""
    from core import refund_approval as R
    from core.chargeback_intake import barn_billing_authority
    row = await _waiting_refund(db, invoice, approval_id)
    if row["requested_by"] == user["id"]:
        raise HTTPException(403, R.SECOND_PERSON)
    if row["requested_by"] not in await barn_billing_authority(db, invoice.get("barn_id") or "primary"):
        raise HTTPException(409, "The person who asked no longer holds the barn's billing authority; ask again")
    surplus = await _surplus(db, invoice, row["payer_user_id"], row["surplus_entry_id"])
    await ensure_indexes(db)
    at = _now()

    async def apply(session):
        claimed = await db[REFUND_APPROVALS].update_one(
            {"_id": row["_id"], "state": R.PENDING},
            {"$set": {"state": R.APPROVED, "decided_by": user["id"], "decided_at": at, "updated_at": at}}, session=session)
        if claimed.matched_count != 1:
            raise HTTPException(409, "This refund is no longer waiting for approval")
        return await _refund_in(db, session, surplus=surplus, amount=row["amount_cents"], source_ref=row["source_ref"],
                                actor_id=user["id"], requested_by=row["requested_by"], approved_by=user["id"],
                                approval_id=row["id"], evidence_reference=row["evidence_reference"],
                                refund_date=row["refund_date"], reason=row["reason"])
    entry = await in_transaction(db, apply)
    return {"state": "completed", "credit": view(entry),
            "approval": _refund_view({**row, "state": R.APPROVED, "decided_by": user["id"], "decided_at": at})}


async def close_credit_refund(db, user: Dict[str, Any], invoice: Dict[str, Any], approval_id: str) -> Dict[str, Any]:
    """The requester withdraws it; another person with the authority declines it."""
    from core import refund_approval as R
    row = await _waiting_refund(db, invoice, approval_id)
    state = R.WITHDRAWN if row["requested_by"] == user["id"] else R.DECLINED
    at = _now()
    changed = await db[REFUND_APPROVALS].update_one({"_id": row["_id"], "state": R.PENDING}, {"$set": {
        "state": state, "decided_by": user["id"], "decided_at": at, "updated_at": at}})
    if changed.matched_count != 1:
        raise HTTPException(409, "This refund is no longer waiting for approval")
    return _refund_view({**row, "state": state, "decided_by": user["id"], "decided_at": at})


async def credit_refund_approvals(db, invoice_id: str) -> List[Dict[str, Any]]:
    rows = await db[REFUND_APPROVALS].find({"invoice_id": invoice_id}, {"_id": 0}).sort("created_at", -1).to_list(50)
    return [_refund_view(r) for r in rows]
