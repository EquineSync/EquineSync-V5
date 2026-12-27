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
Slice B2 (lead, 2 Nov):
* Lots. Every credit that comes in is a lot (a surplus, with its payment's method; a transferred-in
  lot per lot it came from, keeping that payment's method and invoice). Spends take lots oldest first; a
  refund takes only from the lot it names, so it never pays out by a payment's method more than is left
  of that payment, and credit that came by transfer is refunded by the original payer's method. The
  wallet always equals what is left in its lots.
* ``claw_back``: a payment whose excess became credit came back unpaid. Its credit is taken back,
  unwinding any application of it to other invoices (each reversed in the journal, which reopens it),
  then the return is recorded. Credit already transferred or refunded is never taken back from anyone:
  the request is refused and changes nothing.
* ``release_hold``: a clawback holds its payment's credit before it unwinds anything, so one that stops
  for good leaves that credit frozen. A billing person (never the payer) may release the hold, with a reason and a
  record, once no attempt has run for CLAWBACK_LEASE_MINUTES. Applications it already unwound stay
  unwound; repeating the clawback holds the credit again.
* ``give_back_abandoned`` (FU-FIN-05, lead 9 Nov): an application whose credit was taken but whose journal entry
  was never written nor given back can be finished only by its maker repeating the same request. When the maker
  can't (no current account with the barn's billing authority), a platform billing operator gives the credit
  back under the invoice's command, as apply_credit's own give-back does, with a reason and a record.
* Nobody records or approves credit moving to themselves (a payer who also holds the barn's billing
  authority, a billing person proposing a transfer to themselves).

Each wallet write carries a unique ``source_ref``, so the same request twice moves nothing again. The
journal has its own command claim, so the two writes cannot share a transaction; each operation is
ordered so a stop between them is safe to retry: an overpayment writes the journal first (a replay
reads the excess from the recorded payment, not the balance now owed), and an application takes the
credit first and gives it back if the journal refuses.

Behind ``FINANCE_FEATURES=barn_credit`` (off unless named).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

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


LOT_KINDS = ("surplus", "transferred_in")
LESS_THAN = "The payer's credit with this barn is less than that amount"


async def _consume(db, session, wid: str, cents: int, *, lot_id: Optional[str] = None,
                   short: str = LESS_THAN, clawing_back: Optional[str] = None) -> List[Dict[str, Any]]:
    """Inside a transaction: take ``cents`` from the wallet's lots, oldest first, or from one named lot
    (a refund by that payment's method, a clawback of that payment). A lot whose payment came back and is
    being clawed back is spent by nothing but that clawback: ``clawing_back`` is that attempt's stamp, so
    a hold released meanwhile is not spent, and taking the credit marks the hold as taken.
    Returns what came from each lot."""
    query = {"wallet_id": wid, "kind": {"$in": list(LOT_KINDS)}, "remaining_cents": {"$gt": 0}}
    if clawing_back:
        query["claw_back.attempt_at"] = clawing_back
    else:
        query["claw_back"] = {"$exists": False}
    if lot_id:
        query["id"] = lot_id
    lots = await db[ENTRIES].find(query, {"_id": 0}, session=session).sort([("at", 1), ("id", 1)]).to_list(1000)
    parts, left = [], cents
    for lot in lots:
        if left <= 0:
            break
        take = min(left, int(lot["remaining_cents"]))
        taken = {"$set": {"claw_back.taken_at": _now()}} if clawing_back else {}
        changed = await db[ENTRIES].update_one(
            {"id": lot["id"], "remaining_cents": lot["remaining_cents"],
             **({"claw_back.attempt_at": clawing_back} if clawing_back else {})},
            {"$inc": {"remaining_cents": -take}, **taken}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, "The payer's credit changed meanwhile; repeat the same request")
        parts.append({"lot_id": lot["id"], "cents": take, "payment_method": lot.get("payment_method"),
                      "invoice_id": lot.get("invoice_id"),
                      "origin_payer_user_id": lot.get("origin_payer_user_id") or lot.get("payer_user_id")})
        left -= take
    if left > 0:
        raise HTTPException(409, short)
    return parts


async def _restore(db, session, parts: List[Dict[str, Any]]) -> None:
    """Inside a transaction: give each lot back exactly what an application took from it."""
    for part in parts or []:
        await db[ENTRIES].update_one({"id": part["lot_id"]}, {"$inc": {"remaining_cents": int(part["cents"])}},
                                     session=session)


async def _entry(db, session, *, barn_id: str, payer_user_id: str, kind: str, delta: int, source_ref: str,
                 at: str, actor_id: Optional[str], lot_id: Optional[str] = None, restore_lots=None,
                 short: str = LESS_THAN, clawing_back: Optional[str] = None, **fields) -> Dict[str, Any]:
    """Inside a transaction: one entry, its wallet change and its lots. ``delta`` is signed; a spend never
    takes the wallet (or a lot) below zero. Credit that comes in is a lot; a spend takes from lots oldest
    first (FF-34-R004 B2, lead 2 Nov) or from one named lot; a give-back restores exactly what its
    application took. The same ``source_ref`` returns its first entry and changes nothing."""
    wid = wallet_id(barn_id, payer_user_id)
    prior = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0}, session=session)
    if prior:
        return prior
    extra: Dict[str, Any] = {}
    if delta < 0:
        changed = await db[WALLETS].update_one({"_id": wid, "balance_cents": {"$gte": -delta}},
                                               {"$inc": {"balance_cents": delta, "spent_cents": -delta},
                                                "$set": {"updated_at": at}}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, short if lot_id else LESS_THAN)
        extra["lots"] = await _consume(db, session, wid, -delta, lot_id=lot_id, short=short, clawing_back=clawing_back)
    else:
        await db[WALLETS].update_one(
            {"_id": wid},
            {"$inc": {"balance_cents": delta,
                      **({"issued_cents": delta} if kind in LOT_KINDS else {}),
                      **({"spent_cents": -delta} if kind in ("returned", "unapplied") else {})},
             "$set": {"updated_at": at},
             "$setOnInsert": {"barn_id": barn_id, "payer_user_id": payer_user_id, "created_at": at}},
            upsert=True, session=session)
        if kind in LOT_KINDS:
            extra["remaining_cents"] = delta
        if restore_lots:
            await _restore(db, session, restore_lots)
            extra["lots"] = restore_lots
    entry = {"id": str(uuid.uuid4()), "wallet_id": wid, "barn_id": barn_id, "payer_user_id": payer_user_id,
             "kind": kind, "amount_cents": abs(delta), "source_ref": source_ref, "actor_id": actor_id, "at": at,
             **fields, **extra}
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
                         source_ref=f"{source_ref}:returned", at=_now(), actor_id=user["id"], invoice_id=invoice["id"],
                         restore_lots=taken.get("lots"))
        except BaseException:
            await commands.finish(db, latest, held, state="rejected")
            raise
        await commands.finish(db, latest, held)
        raise
    return {**result, "credit": view(taken)}


def view(entry: Dict[str, Any]) -> Dict[str, Any]:
    # payment_entry_id: on a surplus entry, the journal entry of the payment whose excess made it, so a screen offers
    # "the payment came back" only on payments that made credit (FF-34-R004 PR 3).
    keys = ("id", "kind", "amount_cents", "invoice_id", "payment_method", "at", "reason", "surplus_entry_id",
            "refund_date", "payment_entry_id")
    return {k: entry.get(k) for k in keys}


async def wallets(db, *, barn_id: str, payer_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query = {"barn_id": barn_id, **({"payer_user_id": payer_user_id} if payer_user_id else {})}
    rows = await db[WALLETS].find(query, {"_id": 0}).sort("payer_user_id", 1).to_list(500)
    return [{k: r.get(k) for k in ("payer_user_id", "balance_cents", "issued_cents", "spent_cents", "updated_at")} for r in rows]


async def wallets_for_payer(db, payer_user_id: str) -> List[Dict[str, Any]]:
    """One payer's wallets at every barn, for the payer's own view."""
    rows = await db[WALLETS].find({"payer_user_id": payer_user_id}, {"_id": 0}).sort("barn_id", 1).to_list(500)
    return [{k: r.get(k) for k in ("barn_id", "balance_cents", "updated_at")} for r in rows]


def refundable_cents(lot: Dict[str, Any]) -> int:
    """What a refund of this lot by its payment's own method can still take: what is left of it (net of refunds,
    transfers and applications), and nothing while a return of its payment holds it, since _consume spends a held
    lot only for that clawback. The refund routes check the same (_keep_refund here, _consume when it is taken)."""
    if lot.get("kind") not in LOT_KINDS or lot.get("claw_back"):
        return 0
    return max(int(lot.get("remaining_cents") or 0), 0)


def is_held(lot: Dict[str, Any]) -> bool:
    """A stopped return holds this lot's credit: its clawback is set and has not taken it. release_hold requires both:
    the hold set for the payment before it writes, and not taken in its write's own filter, so a return that takes the
    credit while a release is between the two still wins. It also waits until release_after."""
    hold = lot.get("claw_back") or {}
    return bool(hold) and not hold.get("taken_at")


def release_after(hold: Optional[Dict[str, Any]]) -> Optional[str]:
    """When a release of this hold stops waiting: CLAWBACK_LEASE_MINUTES after a return was last tried, so a clawback
    still running is never undercut. release_hold waits for exactly this time."""
    from datetime import timedelta
    last = (hold or {}).get("attempt_at") or (hold or {}).get("at")
    if not last:
        return None
    return (datetime.fromisoformat(last) + timedelta(minutes=CLAWBACK_LEASE_MINUTES)).isoformat()


def issuer_view(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The barn's view of an entry (FF-34-R004 PR 3; the lead on #1670, 8026924272): a lot of credit also says what a
    refund of it can still take and whether a return holds it, so the panel offers only what the route can do. The
    payer's own view (view) carries neither."""
    out = view(entry)
    if entry.get("kind") in LOT_KINDS:
        held = is_held(entry)
        out.update(remaining_cents=refundable_cents(entry), held=held,
                   release_after=release_after(entry.get("claw_back")) if held else None)
    return out


async def entries(db, *, barn_id: str, payer_user_id: str, limit: int = 100, issuer: bool = False) -> List[Dict[str, Any]]:
    rows = await db[ENTRIES].find({"wallet_id": wallet_id(barn_id, payer_user_id)}, {"_id": 0}).sort("at", -1).to_list(limit)
    return [issuer_view(r) if issuer else view(r) for r in rows]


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


async def propose_transfer(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """The barn asks this invoice's payer to move some of their credit to another person. Returns
    (view, created)."""
    from datetime import timedelta
    from pymongo.errors import DuplicateKeyError
    _barn_invoice(invoice)
    payer, barn = _payer(invoice), invoice["barn_id"]
    tid = f"transfer:{barn}:{invoice['id']}:{user['id']}:{body['request_id']}"
    prior = await db[TRANSFERS].find_one({"_id": tid}, {"_id": 0})
    created = False
    if prior is None:
        if body["recipient_user_id"] == user["id"]:
            raise HTTPException(403, PAYS_THEMSELVES)  # lead, #947 review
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
            prior, created = row, True
        except DuplicateKeyError:
            prior = await db[TRANSFERS].find_one({"_id": tid}, {"_id": 0})
    if (prior["recipient_user_id"], prior["amount_cents"]) != (body["recipient_user_id"], body["amount_cents"]):
        raise HTTPException(409, "This request was recorded with a different person or amount")
    if prior["status"] == "proposed":
        await _notify_payer(db, prior)  # idempotent; finishes a send that failed
    return transfer_view(prior), created


async def _notify_payer(db, row: Dict[str, Any]) -> None:
    notice_id = f"barncredit-transfer-{row['id']}"
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": {
        "id": notice_id, "user_id": row["payer_user_id"], "event_id": row["id"],
        "event_type": "billing.barn_credit_transfer_proposed", "category": "billing",
        "title": "Your barn asks to move some of your credit",
        "summary": f"Your barn asks to move ${row['amount_cents'] / 100:,.2f} of your credit with it to another "
                   "person. Nothing moves unless you accept.",
        # The payer answers on My Bills (BarnCreditCard, FF-34-R004 PR 1); /billing is the barn's own page.
        "link": "/my-bills", "link_label": "Review", "task_id": None, "subject_horse_ids": [],
        "occurred_at": row["proposed_at"], "read_at": None, "created_at": row["proposed_at"]}}, upsert=True)


async def pending_transfers(db, payer_user_id: str) -> List[Dict[str, Any]]:
    """The payer's transfers waiting for an answer, each naming who would receive the credit (FF-34-R004 PR 1, the
    lead on #1670, 7899468255): accepting moves the payer's credit to someone, so the payer sees who. The name is
    read now, as the recipient has it when the payer answers; the name only, never another account field. An empty
    name is None, and the screen says "another person at this barn"."""
    now = datetime.now(timezone.utc).isoformat()
    rows = await db[TRANSFERS].find({"payer_user_id": payer_user_id, "status": "proposed", "expires_at": {"$gt": now}},
                                    {"_id": 0}).sort("proposed_at", -1).to_list(100)
    views = [transfer_view(r) for r in rows]
    ids = sorted({v["recipient_user_id"] for v in views if v.get("recipient_user_id")})
    # A deleted account keeps a placeholder name ("Deleted User"), so it is not read; a name that is not text is none.
    people = (await db.users.find({"id": {"$in": ids}, "account_status": {"$ne": "deleted"}},
                                  {"_id": 0, "id": 1, "full_name": 1}).to_list(len(ids)) if ids else [])
    names = {p["id"]: (p["full_name"].strip() or None) if isinstance(p.get("full_name"), str) else None for p in people}
    return [{**v, "recipient_name": names.get(v.get("recipient_user_id"))} for v in views]


async def decide_transfer(db, user: Dict[str, Any], transfer_id: str, *, accept: bool) -> Tuple[Dict[str, Any], bool]:
    """The payer's answer. Accepting is the payer's consent: both wallets and the proposal change together.
    Returns (view, changed): the same answer again changes nothing and is not audited again."""
    from core import billing_access
    billing_access.require_not_minor(user)
    row = await db[TRANSFERS].find_one({"id": transfer_id, "payer_user_id": user["id"]})
    if not row:
        raise HTTPException(404, "Not found")
    wanted = "accepted" if accept else "declined"
    if row["status"] == wanted:
        return transfer_view(row), False  # the same answer again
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
        return transfer_view({**row, "status": "declined", "decided_at": at}), True
    await _eligible_recipient(db, row["barn_id"], row["recipient_user_id"], row["payer_user_id"])
    await ensure_indexes(db)

    async def apply(session):
        changed = await db[TRANSFERS].update_one({"_id": row["_id"], "status": "proposed"},
                                                 {"$set": {"status": "accepted", "decided_at": at}}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, NOT_WAITING)
        shared = {"barn_id": row["barn_id"], "at": at, "actor_id": user["id"], "transfer_id": row["id"],
                  "reason": row["reason"]}
        out = await _entry(db, session, payer_user_id=row["payer_user_id"], kind="transferred_out",
                           delta=-row["amount_cents"], source_ref=f"{row['_id']}:out",
                           counterparty_user_id=row["recipient_user_id"], **shared)
        # One lot in per lot it came from, keeping that payment's method and invoice: credit that came in
        # by transfer is refunded by the original payer's method (lead, 2 Nov).
        for part in out["lots"]:
            await _entry(db, session, payer_user_id=row["recipient_user_id"], kind="transferred_in", delta=part["cents"],
                         source_ref=f"{row['_id']}:in:{part['lot_id']}", counterparty_user_id=row["payer_user_id"],
                         payment_method=part["payment_method"], invoice_id=part["invoice_id"],
                         origin_lot_id=part["lot_id"], origin_payer_user_id=part["origin_payer_user_id"], **shared)
    await in_transaction(db, apply)
    return transfer_view({**row, "status": "accepted", "decided_at": at}), True


# ---------------- refund by the original payment method (slice B) ----------------
NOT_REFUNDABLE = "That is more than is left of that payment's credit to refund"
PAYS_THEMSELVES = "Nobody records or approves credit moving to themselves; another billing person must"


def _beneficiaries(lot: Dict[str, Any]) -> set:
    """Who a refund of this lot pays: its holder, and for credit that came by transfer the original payer
    whose payment method the money goes back to (#957 review)."""
    return {p for p in (lot.get("payer_user_id"), lot.get("origin_payer_user_id")) if p}


async def _surplus(db, invoice: Dict[str, Any], lot_id: str) -> Dict[str, Any]:
    """A lot of credit paid on this invoice: its own surplus, or credit that came from it by transfer
    (held by whoever received it). Its method is the original payment's."""
    row = await db[ENTRIES].find_one({"id": lot_id, "kind": {"$in": list(LOT_KINDS)}, "barn_id": invoice["barn_id"],
                                      "invoice_id": invoice["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "That credit was not found on this invoice")
    return row


async def _refund_in(db, session, *, surplus: Dict[str, Any], amount: int, source_ref: str, actor_id: str,
                     **fields) -> Tuple[Dict[str, Any], bool]:
    """Inside a transaction: the refund entry, taken only from that lot, so never more than is left of
    that payment's credit (spends take lots oldest first). Every entry changes the wallet, so two refunds
    racing for one lot conflict and the retried one sees the first. Returns (entry, created)."""
    prior = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0}, session=session)
    if prior:
        return prior, False
    entry = await _entry(db, session, barn_id=surplus["barn_id"], payer_user_id=surplus["payer_user_id"],
                         kind="refunded", delta=-amount, source_ref=source_ref, at=_now(), actor_id=actor_id,
                         lot_id=surplus["id"], short=NOT_REFUNDABLE, surplus_entry_id=surplus["id"],
                         invoice_id=surplus.get("invoice_id"), payment_method=surplus.get("payment_method"), **fields)
    return entry, True


def _refund_view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "invoice_id", "surplus_entry_id", "amount_cents", "payment_method", "reason", "state",
            "requested_by", "decided_by", "created_at", "decided_at")
    return {k: row.get(k) for k in keys}


async def refund_credit(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """Record the barn paying credit back by the surplus payment's own method, or keep it for a second
    approver when it is above refund_approval's threshold while that switch is on."""
    from core import refund_approval
    _barn_invoice(invoice)
    surplus = await _surplus(db, invoice, body["surplus_entry_id"])
    if user["id"] in _beneficiaries(surplus):
        raise HTTPException(403, PAYS_THEMSELVES)  # lead, #947 review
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
    entry, created = await in_transaction(db, lambda session: _refund_in(
        db, session, surplus=surplus, amount=amount, source_ref=source_ref, actor_id=user["id"], **details))
    return {"state": "completed", "credit": view(entry), "created": created}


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
        lot = await db[ENTRIES].find_one({"id": surplus["id"]}, {"kind": 1, "remaining_cents": 1, "claw_back": 1})
        if amount > refundable_cents(lot or {}):
            raise HTTPException(409, NOT_REFUNDABLE)
        if amount > await _balance(db, surplus["barn_id"], surplus["payer_user_id"]):
            raise HTTPException(409, "The payer's credit with this barn is less than that amount")
        at = _now()
        row = {"id": f"creditrefund-{uuid.uuid4().hex}", "invoice_id": invoice["id"], "barn_id": invoice["barn_id"],
               "payer_user_id": surplus["payer_user_id"], "origin_payer_user_id": surplus.get("origin_payer_user_id"),
               "surplus_entry_id": surplus["id"], "amount_cents": amount,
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
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": uid, "event_id": invoice["id"], "barn_id": invoice.get("barn_id"),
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
    if user["id"] in _beneficiaries(row):
        raise HTTPException(403, PAYS_THEMSELVES)  # lead, #947 review
    if row["requested_by"] not in await barn_billing_authority(db, invoice.get("barn_id") or "primary"):
        raise HTTPException(409, "The person who asked no longer holds the barn's billing authority; ask again")
    surplus = await _surplus(db, invoice, row["surplus_entry_id"])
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
    entry, _created = await in_transaction(db, apply)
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


# ---------------- clawback: a surplus payment comes back (slice B2) ----------------
NOT_CLAWED_BACK = ("Some of this payment's credit has already left the payer's wallet ({what}); it cannot be "
                   "taken back here. Nothing was changed.")


def _journal_entries(invoice: Dict[str, Any]) -> List[Dict[str, Any]]:
    return (invoice.get("financial_ledger") or {}).get("entries", [])


async def _surplus_payment(db, invoice: Dict[str, Any], payment_entry_id: str):
    """A payment on this barn invoice whose excess became credit: the payment, its lot, and its return
    if one is recorded."""
    _barn_invoice(invoice)
    payment = next((e for e in _journal_entries(invoice) if e.get("id") == payment_entry_id
                    and e.get("barn_credit") == "surplus_payment"), None)
    if payment is None:
        raise HTTPException(404, "That payment did not create barn credit on this invoice")
    lot = await db[ENTRIES].find_one({"kind": "surplus", "payment_entry_id": payment["id"],
                                      "invoice_id": invoice["id"]}, {"_id": 0})
    if lot is None:
        raise HTTPException(409, "This payment's credit was never recorded; finish recording the overpayment first")
    returned = next((e for e in _journal_entries(invoice) if e.get("kind") == "payment_returned"
                     and e.get("related_entry_id") == payment["id"]), None)
    return payment, lot, returned


async def claw_back(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any], *,
                    record_on: Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]],
                    current_of: Callable[[str], Awaitable[Dict[str, Any]]]) -> Dict[str, Any]:
    """A payment whose excess became credit came back unpaid. The credit it created is taken back first,
    unwinding any application of it to the payer's other invoices (newest first; each is reversed in the
    journal, which reopens that invoice, and its lots get their credit back). Then the return is recorded
    on this invoice for what it settled. Credit that has already left the wallet (transferred to another
    person, or refunded) is not taken back from anyone: the request is refused and changes nothing.
    Each step has its own key, so a stop between steps is finished by repeating the same request."""
    payment, lot, returned = await _surplus_payment(db, invoice, body["payment_entry_id"])
    if returned is None:
        _return_would_record(invoice, payment)  # checked before any credit is taken (#957 review)
    clawed = await db[ENTRIES].find_one({"source_ref": f"clawback:{lot['id']}"}, {"_id": 0})
    changed = False
    if clawed is None:
        # Hold the lot first: from here nothing but this clawback spends it, so credit an unwound application
        # gives back cannot be spent, refunded or transferred before it is taken (#957 review).
        # Every attempt stamps the hold in one write (keeping when it was first held), so a release can tell a
        # stopped clawback from a running one, and the attempt goes on only while the hold carries its stamp.
        now = _now()
        held = await db[ENTRIES].update_one(
            {"id": lot["id"], "$or": [{"claw_back": {"$exists": False}}, {"claw_back.payment_entry_id": payment["id"]}]},
            [{"$set": {"claw_back.payment_entry_id": payment["id"], "claw_back.at": {"$ifNull": ["$claw_back.at", now]},
                       "claw_back.attempt_at": now}}])
        if held.matched_count != 1:
            raise HTTPException(409, "This payment's credit changed meanwhile; repeat the same request")
        users = await db[ENTRIES].find({"lots.lot_id": lot["id"]}, {"_id": 0}).sort("at", -1).to_list(1000)
        gone = [e for e in users if e["kind"] in ("transferred_out", "refunded")]
        if gone:
            # This attempt has unwound nothing (checked before every unwind, and nothing leaves a held lot), so
            # it lets go of its hold and changes nothing. Applications an attempt unwound before a release
            # stay unwound.
            await db[ENTRIES].update_one({"id": lot["id"], "claw_back.attempt_at": now}, {"$unset": {"claw_back": ""}})
            raise HTTPException(409, NOT_CLAWED_BACK.format(what=", ".join(sorted({e["kind"].replace("_", " ") for e in gone}))))
        for applied in (e for e in users if e["kind"] == "applied"):
            if not await db[ENTRIES].find_one({"id": lot["id"], "claw_back.attempt_at": now}, {"_id": 1}):
                raise HTTPException(409, RELEASED_MEANWHILE)
            await _unapply(db, user, applied, body, record_on=record_on, current_of=current_of)
        clawed = await _write(db, barn_id=lot["barn_id"], payer_user_id=lot["payer_user_id"], kind="clawed_back",
                              delta=-int(lot["amount_cents"]), source_ref=f"clawback:{lot['id']}", at=_now(),
                              actor_id=user["id"], lot_id=lot["id"], clawing_back=now, invoice_id=invoice["id"],
                              payment_entry_id=payment["id"], reason=body["reason"], short=RELEASED_MEANWHILE)
        changed = True
    if returned is None:
        await record_on(invoice["id"], {"request_id": body["request_id"], "kind": "payment_returned",
                                        "related_entry_id": payment["id"], "amount_cents": payment["amount_cents"],
                                        "reason": body["reason"], "evidence_reference": body["evidence_reference"],
                                        "confirmed": True, "barn_credit": "surplus_returned"})
        changed = True
    return {"state": "completed", "invoice_id": invoice["id"], "credit": view(clawed), "changed": changed}


CLAWBACK_LEASE_MINUTES = 15
NOT_HELD = "This payment's credit is not held for a return"
RELEASED_MEANWHILE = ("This payment's credit was released, or another attempt to return it started, meanwhile. Nothing "
                      "more was unwound or taken; repeat the same request if the return is still needed")
ALREADY_TAKEN = ("This payment's credit has already been taken back; repeat the same return to finish it. "
                 "Nothing was changed.")


async def release_hold(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """Release the hold a stopped clawback left on a payment's credit, so the payer may use it again: for a
    return that turned out not to happen, or one that can never be finished here. Only while the credit has
    not been taken and the return is not recorded, and only once no attempt has run for
    CLAWBACK_LEASE_MINUTES, so a clawback still running is never undercut. Whatever it already unwound
    stays unwound (those invoices are open again and the credit is back in the lot). A billing person (never the
    payer) releases it, whoever ran the clawback: a small barn may have one billing person (lead, 9 Nov). The
    release is kept on the lot; the same request again changes nothing."""
    payment, lot, returned = await _surplus_payment(db, invoice, body["payment_entry_id"])
    if user["id"] in _beneficiaries(lot):
        raise HTTPException(403, PAYS_THEMSELVES)
    done = next((r for r in lot.get("hold_releases") or []
                 if r.get("request_id") == body["request_id"] and r.get("actor_id") == user["id"]), None)
    if done:  # the state now: a return repeated since may have held the credit again, or taken it
        hold = lot.get("claw_back") or {}
        state = "taken" if hold.get("taken_at") else "held_again" if hold else "released"
        return {"state": state, "credit": view(lot),
                "reopened_invoice_ids": done.get("reopened_invoice_ids") or [], "changed": False}
    if returned is not None or await db[ENTRIES].find_one({"source_ref": f"clawback:{lot['id']}"}, {"_id": 1}):
        raise HTTPException(409, ALREADY_TAKEN)
    hold = lot.get("claw_back")
    if not hold or hold.get("payment_entry_id") != payment["id"]:
        raise HTTPException(409, NOT_HELD)
    last = hold.get("attempt_at") or hold.get("at")
    free_at = datetime.fromisoformat(release_after(hold))
    if datetime.now(timezone.utc) < free_at:
        raise HTTPException(409, "A return of this payment was last tried at "
                                 f"{datetime.fromisoformat(last):%H:%M} UTC and may still be running; "
                                 f"release it after {free_at:%H:%M} UTC")
    stamp = {"claw_back.attempt_at": hold["attempt_at"]} if hold.get("attempt_at") else {
        "claw_back.at": hold.get("at"), "claw_back.attempt_at": {"$exists": False}}
    reopened = await _reopened_by(db, lot["id"])
    release = {"request_id": body["request_id"], "actor_id": user["id"], "at": _now(), "reason": body["reason"],
               "evidence_reference": body["evidence_reference"], "payment_entry_id": payment["id"],
               "held_since": hold.get("at"), "reopened_invoice_ids": reopened}
    changed = await db[ENTRIES].update_one({"id": lot["id"], "claw_back.payment_entry_id": payment["id"],
                                            "claw_back.taken_at": {"$exists": False}, **stamp},
                                           {"$unset": {"claw_back": ""}, "$push": {"hold_releases": release}})
    if changed.matched_count != 1:
        raise HTTPException(409, "A return of this payment was tried again meanwhile; nothing was released")
    return {"state": "released", "credit": view(lot), "reopened_invoice_ids": reopened, "changed": True}


async def _reopened_by(db, lot_id: str) -> List[str]:
    """The invoices a clawback of this lot reopened: applications of it already undone by an unwind."""
    applied = await db[ENTRIES].find({"kind": "applied", "lots.lot_id": lot_id}, {"_id": 0, "id": 1,
                                                                                   "invoice_id": 1}).to_list(1000)
    undone = {e["source_ref"] for e in await db[ENTRIES].find(
        {"source_ref": {"$in": [f"unapply:{a['id']}" for a in applied]}}, {"_id": 0, "source_ref": 1}).to_list(1000)}
    return sorted({a["invoice_id"] for a in applied if f"unapply:{a['id']}" in undone})


NOT_ABANDONED = "This application was recorded on its invoice; there is nothing to give back"
MAKER_CAN_FINISH = ("The person who made this application can still finish it ({maker}): ask them to repeat the "
                    "same request, which finishes it or gives the credit back. Nothing was changed.")


async def give_back_abandoned(db, operator: Dict[str, Any], entry_id: str, body: Dict[str, Any], *,
                              maker_can_repeat: Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Optional[str]]]
                              ) -> Dict[str, Any]:
    """Give back the credit of an application its maker can no longer finish (FU-FIN-05). Only an application
    whose journal entry was never written, never given back and never undone by a return; never by its payer;
    only while ``maker_can_repeat`` (the maker's current account and billing authority at the invoice's barn)
    says no, naming who can otherwise. Under the invoice's command, as apply_credit's give-back: the claim
    compares the invoice read, so an entry written since then refuses it. The same request again returns the
    give-back already made."""
    from core import invoice_financial_commands as commands
    applied = await db[ENTRIES].find_one({"id": entry_id, "kind": "applied"}, {"_id": 0})
    if applied is None:
        raise HTTPException(404, "That application of barn credit was not found")
    if operator["id"] in {applied.get("payer_user_id")}:
        raise HTTPException(403, PAYS_THEMSELVES)
    returned_ref = f"{applied['source_ref']}:returned"
    done = await db[ENTRIES].find_one({"source_ref": returned_ref}, {"_id": 0})
    if done:
        return {"state": "given_back", "credit": view(done), "invoice_id": applied.get("invoice_id"), "changed": False}
    if await db[ENTRIES].find_one({"source_ref": f"unapply:{applied['id']}"}, {"_id": 1}):
        raise HTTPException(409, "A return already undid this application; there is nothing to give back")
    invoice = await db.invoices.find_one({"id": applied.get("invoice_id"), "barn_id": applied.get("barn_id")}, {"_id": 0})
    if invoice is None:
        raise HTTPException(404, "The invoice this application was for was not found")
    if any(e.get("barn_credit") == "applied" and e.get("evidence_reference") == f"barn-credit:{applied['id']}"
           for e in _journal_entries(invoice)):
        raise HTTPException(409, NOT_ABANDONED)
    maker = await maker_can_repeat(applied, invoice)
    if maker:
        raise HTTPException(409, MAKER_CAN_FINISH.format(maker=maker))
    held = await commands.claim(db, invoice, actor_id=operator["id"], actor=operator, kind="barn_credit_give_back",
                                details={"application_entry_id": applied["id"], "amount_cents": applied["amount_cents"],
                                         "request_id": f"operator-give-back-{applied['id']}"})
    try:
        done = await db[ENTRIES].find_one({"source_ref": returned_ref}, {"_id": 0})
        if done:  # another operator gave it back while this one was deciding: theirs stands, recorded once
            await commands.finish(db, invoice, held, state="rejected")
            return {"state": "given_back", "credit": view(done), "invoice_id": applied.get("invoice_id"), "changed": False}
        entry = await _write(db, barn_id=applied["barn_id"], payer_user_id=applied["payer_user_id"], kind="returned",
                             delta=int(applied["amount_cents"]), source_ref=returned_ref, at=_now(),
                             actor_id=operator["id"], invoice_id=applied.get("invoice_id"),
                             restore_lots=applied.get("lots"), reason=body["reason"],
                             evidence_reference=body["evidence_reference"], given_back_for=applied.get("actor_id"))
    except BaseException:
        await commands.finish(db, invoice, held, state="rejected")
        raise
    await commands.finish(db, invoice, held)
    return {"state": "given_back", "credit": view(entry), "invoice_id": applied.get("invoice_id"), "changed": True}


def _return_would_record(invoice: Dict[str, Any], payment: Dict[str, Any]) -> None:
    """The return this clawback ends with must be one the journal will accept, before credit is taken."""
    from copy import deepcopy
    from core import financial_journal as journal
    if invoice.get("status") not in journal.ALLOCATABLE_STATUSES:
        raise HTTPException(409, "This invoice is not available for financial allocations")
    ledger = deepcopy(journal.initialize(invoice))
    ledger["entries"].append({"id": "clawback-probe", "kind": "payment_returned", "amount_cents": payment["amount_cents"],
                              "currency": ledger["currency"], "related_entry_id": payment["id"],
                              "evidence_reference": "clawback-probe", "barn_credit": "surplus_returned"})
    try:
        journal.position({**invoice, "financial_ledger": ledger})
    except ValueError as error:
        raise HTTPException(409, str(error)) from None


async def _unapply(db, user, applied: Dict[str, Any], body: Dict[str, Any], *, record_on, current_of) -> None:
    """Undo one application of credit: reverse its journal credit on that invoice, then give its lots back.
    A give-back already restored a refused application; one already undone is skipped."""
    if await db[ENTRIES].find_one({"source_ref": {"$in": [f"{applied['source_ref']}:returned",
                                                          f"unapply:{applied['id']}"]}}, {"_id": 1}):
        return
    other = await current_of(applied["invoice_id"])
    credit_entry = next((e for e in _journal_entries(other) if e.get("barn_credit") == "applied"
                         and e.get("evidence_reference") == f"barn-credit:{applied['id']}"), None)
    if credit_entry is None:
        raise HTTPException(409, f"An application of this credit (entry {applied['id']}, invoice "
                                 f"{applied.get('invoice_id')}) is still being recorded; repeat the same request")
    already = any(e.get("kind") == "reversal" and e.get("related_entry_id") == credit_entry["id"]
                  for e in _journal_entries(other))
    if not already:
        await record_on(other["id"], {"request_id": f"clawback-{applied['id']}", "kind": "reversal",
                                      "related_entry_id": credit_entry["id"], "amount_cents": credit_entry["amount_cents"],
                                      "reason": f"Credit taken back: the payment it came from was returned. {body['reason']}",
                                      "evidence_reference": body["evidence_reference"], "confirmed": True,
                                      "barn_credit": "unapplied"})
    await _write(db, barn_id=applied["barn_id"], payer_user_id=applied["payer_user_id"], kind="unapplied",
                 delta=int(applied["amount_cents"]), source_ref=f"unapply:{applied['id']}", at=_now(),
                 actor_id=user["id"], invoice_id=applied["invoice_id"], restore_lots=applied.get("lots"))
