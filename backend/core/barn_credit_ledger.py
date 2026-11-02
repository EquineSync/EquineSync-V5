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
Slice B (next): a refund of credit by the original payment method, and a transfer to another person,
which needs the payer's consent.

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


async def _write(db, *, barn_id: str, payer_user_id: str, kind: str, delta: int, source_ref: str,
                 at: str, actor_id: Optional[str], **fields) -> Dict[str, Any]:
    """One entry and its wallet change, together. ``delta`` is signed; a spend never takes the wallet
    below zero. The same ``source_ref`` returns its first entry and changes nothing."""
    await ensure_indexes(db)
    wid = wallet_id(barn_id, payer_user_id)

    async def apply(session):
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
                {"$inc": {"balance_cents": delta, **({"issued_cents": delta} if kind == "surplus" else {}),
                          **({"spent_cents": -delta} if kind == "returned" else {})},
                 "$set": {"updated_at": at},
                 "$setOnInsert": {"barn_id": barn_id, "payer_user_id": payer_user_id, "created_at": at}},
                upsert=True, session=session)
        entry = {"id": str(uuid.uuid4()), "wallet_id": wid, "barn_id": barn_id, "payer_user_id": payer_user_id,
                 "kind": kind, "amount_cents": abs(delta), "source_ref": source_ref, "actor_id": actor_id, "at": at, **fields}
        await db[ENTRIES].insert_one(dict(entry), session=session)
        return entry
    return await in_transaction(db, apply)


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
                         payment_method=body["payment_method"], evidence_reference=body["evidence_reference"],
                         reason=body["reason"])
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
        raise HTTPException(409, "This application was refused and its credit given back; ask again as a new request")
    taken = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0})
    if taken is None and amount > remaining_cents(invoice):
        raise HTTPException(422, "That is more than the invoice owes")
    at = _now()
    taken = taken or await _write(db, barn_id=invoice["barn_id"], payer_user_id=payer, kind="applied", delta=-amount,
                                  source_ref=source_ref, at=at, actor_id=user["id"], invoice_id=invoice["id"])
    if taken.get("amount_cents") != amount:
        raise HTTPException(409, "This request was recorded with a different amount")
    try:
        result = await record({"request_id": body["request_id"], "kind": "credit", "amount_cents": amount,
                               "reason": body["reason"], "evidence_reference": f"barn-credit:{taken['id']}",
                               "confirmed": True, "barn_credit": "applied"})
    except HTTPException as refused:
        # The credit goes back only when nothing can still write the entry: never on a busy invoice or
        # while another request holds its command (a duplicate of this one may be writing it now).
        from core.invoice_financial_commands import BUSY
        latest = await current()
        written = _recorded(latest, user["id"], body["request_id"], "applied")
        if written is not None:
            return {"state": "completed", "invoice_id": invoice["id"], "entry_id": written["id"], "credit": view(taken)}
        if refused.detail == BUSY or latest.get("financial_command"):
            raise HTTPException(409, "This invoice is being updated; repeat the same request to finish it") from None
        await _write(db, barn_id=invoice["barn_id"], payer_user_id=payer, kind="returned", delta=amount,
                     source_ref=f"{source_ref}:returned", at=_now(), actor_id=user["id"], invoice_id=invoice["id"])
        raise
    return {**result, "credit": view(taken)}


def view(entry: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "kind", "amount_cents", "invoice_id", "payment_method", "at", "reason")
    return {k: entry.get(k) for k in keys}


async def wallets(db, *, barn_id: str, payer_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query = {"barn_id": barn_id, **({"payer_user_id": payer_user_id} if payer_user_id else {})}
    rows = await db[WALLETS].find(query, {"_id": 0}).sort("payer_user_id", 1).to_list(500)
    return [{k: r.get(k) for k in ("payer_user_id", "balance_cents", "issued_cents", "spent_cents", "updated_at")} for r in rows]


async def entries(db, *, barn_id: str, payer_user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    rows = await db[ENTRIES].find({"wallet_id": wallet_id(barn_id, payer_user_id)}, {"_id": 0}).sort("at", -1).to_list(limit)
    return [view(r) for r in rows]
