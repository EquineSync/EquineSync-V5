"""A barn plan bought before the barn exists belongs to the barn once it is created.

Lead, 13 Nov 2026. A public sign-up starts in a private workspace. A barn owner who paid for a barn plan there and
then created their barn (POST /barn-access/create, or the editor command) got a new barn id while the subscription,
its Stripe customer and the entitlements stayed on the private workspace: the barn they had paid for read as unpaid,
and the Billing page offered them the plan again.

``settle`` is the one rule: a barn-tier plan whose buyer created a barn and manages it now is that barn's plan. It is
idempotent and is called after each side's own write, so the order does not matter:

* inside barn creation, in the transaction that moves the person into the barn, and once more after the commit;
* after a Stripe or store webhook stores or changes a barn-tier row (Stripe returns the person to the app before
  ``checkout.session.completed`` arrives, so the barn can exist first).

What moves, and what does not
-----------------------------
* The plan: one ``subscriptions`` row that is a barn tier, bought by this person, on their own workspace, which that
  workspace points at, in a status that can still be in force (``MOVES``). An ended plan (``STAYS``) is left where
  it ended. A person's own plan (trainer, owner or provider tier) never moves: it is theirs, not the barn's.
* With it: the barn row's pointer, Stripe customer, entitlements, plan code and dunning mirrors; and the money rows
  recorded for that plan (``subscription_invoices``, ``payments``, payment-ledger facts). Every re-keyed money row
  keeps where it came from (``moved_from_account_id``, ``moved_at``), and one audit row records the move.
* Not Stripe: the subscription's metadata keeps the old account id. Every handler prefers the stored row's account.
* Not when the barn already points at another plan, and not onto a barn the person did not create or does not manage.

Known limit: a manager who later leaves the barn they created leaves the plan, and the Stripe customer that pays for
it, with the barn.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.barn_scope import BARN_MANAGEMENT_ROLES, role_of
from core.billing_workspace import personal_workspace_id
from core.entitlements import normalize_subscription_status
from core.store_subscriptions import is_store_subscription, store_subscription_row_id
from core.subscription_payment_ledger import COLLECTION as LEDGER

logger = logging.getLogger(__name__)

BARN_TIERS = frozenset({"starter_barn", "advanced_barn", "elite_barn"})
# Stripe's subscription statuses, each judged. A plan that is or can still become the barn's plan moves; "incomplete"
# is among them because it turns active minutes later, and the handlers then keep it on the stored account.
MOVES = frozenset({"incomplete", "trialing", "active", "past_due", "unpaid", "paused"})
STAYS = frozenset({"canceled", "incomplete_expired"})   # ended: it stays on the account it ended on
BARN_SOURCE = "self_serve_signup"                       # core.barn_joining.create_own_barn
AUDIT_ACTION = "billing.barn_plan_moved"
# Read or written inside the transaction: they must exist before it starts (two transactions that each create a
# collection race on its namespace).
COLLECTIONS = ("users", "barns", "subscriptions", "subscription_invoices", "payments", LEDGER)
_PLAN_FIELDS = ("subscription_id", "subscription_entitlements", "subscription_tier_code")
_DUNNING_MIRRORS = ("dunning_stage", "dunning_restricted", "dunning_read_only")
TRANSIENT_ATTEMPTS = 4
AUDIT_CLAIM_STALE = timedelta(minutes=10)
_ensured: set = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def transactional(db) -> bool:
    """Whether this database can run the move: a real MongoDB client, by its type. An in-memory stand-in used by
    older tests has none, and a wrapper that answers every attribute with a collection has one only in name; neither
    holds a plan to move, and their barn creation writes as it always did."""
    return isinstance(getattr(db, "client", None), AsyncIOMotorClient)


async def ensure_collections(db) -> None:
    """Create any collection the move touches that does not exist yet. Called before a transaction starts."""
    key = (id(db.client), db.name)
    if key in _ensured:
        return
    existing = set(await db.list_collection_names())
    for name in COLLECTIONS:
        if name not in existing:
            try:
                await db.create_collection(name)
            except (CollectionInvalid, OperationFailure):   # made by someone else meanwhile
                pass
    _ensured.add(key)


async def created_barn_id(db, user: Optional[Dict[str, Any]], *, session=None) -> Optional[str]:
    """The barn this person created AND manages now, or None.

    Found from where they stand, not from ``created_barn_as_role`` alone: their row says they are in a barn and hold
    a management role there, and that barn's own record says they created it by sign-up. Someone who created a barn
    and left it, or was made a manager of someone else's barn, has none."""
    if not user or not user.get("id") or user.get("workspace") != "barn":
        return None
    barn_id = user.get("barn_id")
    if not barn_id or barn_id == personal_workspace_id(user) or role_of(user) not in BARN_MANAGEMENT_ROLES:
        return None
    barn = await db.barns.find_one({"id": barn_id, "created_by": user["id"], "source": BARN_SOURCE},
                                   {"_id": 0, "id": 1}, session=session)
    return barn_id if barn else None


def _moves(sub: Dict[str, Any]) -> bool:
    return ((sub.get("plan_tier_code") or "").strip().lower() in BARN_TIERS
            and normalize_subscription_status(sub.get("status")) in MOVES)


async def _settle_in(db, owner_user_id: Optional[str], session) -> Dict[str, Any]:
    """The move itself, inside the caller's transaction. Returns what moved and what was left, with reasons."""
    outcome: Dict[str, Any] = {"owner_user_id": owner_user_id, "moved": [], "left": []}
    if not owner_user_id:
        return outcome
    user = await db.users.find_one({"id": owner_user_id}, {"_id": 0}, session=session)
    barn_id = await created_barn_id(db, user, session=session)
    if not barn_id:
        return outcome
    workspace = personal_workspace_id(user)
    personal = await db.barns.find_one({"id": workspace}, {"_id": 0}, session=session) or {}
    pointer = personal.get("subscription_id")
    rows = await db.subscriptions.find({"barn_id": workspace, "owner_user_id": owner_user_id},
                                       session=session).to_list(length=50)
    for sub in rows:
        if not _moves(sub):
            continue
        ids = [value for value in (sub.get("id"), sub.get("stripe_subscription_id")) if value]
        name = sub.get("stripe_subscription_id") or sub.get("id")
        if not pointer or pointer not in ids:
            outcome["left"].append({"subscription_id": name, "reason": "workspace_points_elsewhere"})
            continue
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1}, session=session) or {}
        if barn.get("subscription_id") and barn["subscription_id"] not in ids:
            outcome["left"].append({"subscription_id": name, "reason": "barn_already_has_a_plan"})
            continue
        store = is_store_subscription(sub)
        new_id = store_subscription_row_id(barn_id) if store else sub.get("id")
        if store and await db.subscriptions.find_one({"id": new_id}, {"_id": 1}, session=session):
            outcome["left"].append({"subscription_id": name, "reason": "barn_already_has_a_store_plan"})
            continue
        stamp = {"moved_from_account_id": workspace, "moved_at": _now()}
        moved = await db.subscriptions.update_one(
            {"_id": sub["_id"], "barn_id": workspace},
            {"$set": {"barn_id": barn_id, "id": new_id, "updated_at": stamp["moved_at"], **stamp}}, session=session)
        if moved.matched_count != 1:
            outcome["left"].append({"subscription_id": name, "reason": "changed_while_moving"})
            continue
        # The Stripe customer moves with a Stripe plan: left on both rows it reads as shared with another account.
        customer = None if store else (sub.get("stripe_customer_id") or personal.get("stripe_customer_id"))
        mirrors = {key: personal[key] for key in _DUNNING_MIRRORS if key in personal}
        await db.barns.update_one({"id": barn_id}, {"$set": {
            "subscription_id": new_id if store else pointer,
            "subscription_entitlements": personal.get("subscription_entitlements") or sub.get("entitlements_snapshot") or {},
            "subscription_tier_code": sub.get("plan_tier_code"),
            "subscription_updated_at": stamp["moved_at"],
            **({"stripe_customer_id": customer} if customer else {}), **mirrors}}, session=session)
        cleared = list(_PLAN_FIELDS) + list(mirrors)
        if customer and personal.get("stripe_customer_id") == customer:
            cleared.append("stripe_customer_id")
        await db.barns.update_one({"id": workspace, "subscription_id": pointer}, {
            "$unset": {key: "" for key in cleared},
            "$set": {"subscription_updated_at": stamp["moved_at"], "plan_moved_to_barn_id": barn_id}}, session=session)
        counts = {"invoices": 0, "payments": 0, "ledger_facts": 0}
        if store:
            facts = {"account_id": workspace, "source": "store"}   # one store plan per account: its facts are this plan's
        else:
            sid = sub.get("stripe_subscription_id")
            invoices = await db.subscription_invoices.find(
                {"barn_id": workspace, "subscription_id": sid}, {"_id": 0, "stripe_invoice_id": 1},
                session=session).to_list(length=2000)
            payments = await db.payments.find(
                {"barn_id": workspace, "subscription_id": sid},
                {"_id": 0, "stripe_payment_intent_id": 1, "stripe_invoice_id": 1}, session=session).to_list(length=2000)
            invoice_ids = sorted({row["stripe_invoice_id"] for row in invoices + payments if row.get("stripe_invoice_id")})
            intents = sorted({row["stripe_payment_intent_id"] for row in payments if row.get("stripe_payment_intent_id")})
            counts["invoices"] = (await db.subscription_invoices.update_many(
                {"barn_id": workspace, "subscription_id": sid}, {"$set": {"barn_id": barn_id, **stamp}},
                session=session)).modified_count
            counts["payments"] = (await db.payments.update_many(
                {"barn_id": workspace, "subscription_id": sid}, {"$set": {"barn_id": barn_id, **stamp}},
                session=session)).modified_count
            facts = {"account_id": workspace, "source": "stripe", "$or": [
                {"refs.stripe_subscription_id": sid}, {"refs.stripe_invoice_id": {"$in": invoice_ids}},
                {"refs.stripe_payment_intent_id": {"$in": intents}}]}
        counts["ledger_facts"] = (await db[LEDGER].update_many(
            facts, {"$set": {"account_id": barn_id, **stamp}}, session=session)).modified_count
        outcome["moved"].append({"subscription_id": name, "row_id": new_id, "from_account_id": workspace,
                                 "to_account_id": barn_id, "plan_tier_code": sub.get("plan_tier_code"),
                                 "status": normalize_subscription_status(sub.get("status")), **counts})
        pointer = None   # the workspace points at nothing now: a second barn-tier row there cannot also move
    return outcome


async def after_commit(db, outcome: Optional[Dict[str, Any]]) -> None:
    """What follows a committed move and is safe to repeat: the account mirrors are re-derived from the rows, and the
    move is audited. A move whose audit row was never written is audited by the next call (``settle`` looks)."""
    from core.subscription_records import sync_account_subscription_by_id

    for move in (outcome or {}).get("moved", []):
        await sync_account_subscription_by_id(db, subscription_id=move["row_id"])
        for collection in (db.account_subscriptions, db.account_usage_limits):
            await collection.delete_many({"account_id": move["from_account_id"]})   # it holds no plan now
    owner_user_id = (outcome or {}).get("owner_user_id")
    if not owner_user_id:
        return
    from core import audit

    unaudited = await db.subscriptions.find(
        {"owner_user_id": owner_user_id, "moved_from_account_id": {"$nin": [None, ""]},
         "plan_move_audited_at": {"$in": [None]}},
        {"_id": 1, "id": 1, "stripe_subscription_id": 1, "barn_id": 1, "moved_from_account_id": 1, "moved_at": 1,
         "plan_tier_code": 1}).to_list(length=20)
    by_name = {move["subscription_id"]: move for move in (outcome or {}).get("moved", [])}
    for sub in unaudited:
        name = sub.get("stripe_subscription_id") or sub.get("id")
        counts = {key: by_name[name][key] for key in ("invoices", "payments", "ledger_facts")} if name in by_name else None
        # Two calls can arrive here together (a webhook and barn creation). The row is claimed first, in one write,
        # so one of them audits it; the claim is given back if the audit store refuses, and a claim left by a
        # process that died is taken over after AUDIT_CLAIM_STALE.
        stale = (datetime.now(timezone.utc) - AUDIT_CLAIM_STALE).isoformat()
        claimed = await db.subscriptions.update_one(
            {"_id": sub["_id"], "plan_move_audited_at": {"$in": [None]},
             "$or": [{"plan_move_audit_claimed_at": {"$in": [None]}}, {"plan_move_audit_claimed_at": {"$lt": stale}}]},
            {"$set": {"plan_move_audit_claimed_at": _now()}})
        if claimed.modified_count != 1:
            continue
        try:
            await audit.record_required(
                action=AUDIT_ACTION, user={"id": owner_user_id}, barn_id=sub.get("barn_id"),
                resource_type="subscription", resource_id=name, outcome="success",
                metadata={"from_account_id": sub.get("moved_from_account_id"), "to_account_id": sub.get("barn_id"),
                          "plan_tier_code": sub.get("plan_tier_code"), "moved_at": sub.get("moved_at"),
                          # None when this row is being audited by a later call than the one that moved it.
                          "rows_moved": counts},
                _db=db)
        except BaseException:
            await db.subscriptions.update_one({"_id": sub["_id"]}, {"$unset": {"plan_move_audit_claimed_at": ""}})
            raise
        await db.subscriptions.update_one({"_id": sub["_id"]}, {"$set": {"plan_move_audited_at": _now()}})


async def settle(db, owner_user_id: Optional[str], *, session=None) -> Dict[str, Any]:
    """Put this person's barn plan on the barn they created, if it is not there. Idempotent; a call with nothing to do
    changes nothing.

    With ``session`` the move joins the caller's transaction and the caller runs ``after_commit`` once it commits.
    Without one it is its own transaction and finishes here."""
    if session is not None:
        return await _settle_in(db, owner_user_id, session)
    if not owner_user_id or not transactional(db):
        return {"owner_user_id": None, "moved": [], "left": []}
    outcome = await _in_transaction(db, lambda own: _settle_in(db, owner_user_id, own))
    await after_commit(db, outcome)
    return outcome


async def _in_transaction(db, work):
    """Run ``work(session)`` in one snapshot transaction. A transient conflict (another writer touched the same
    plan or account row) is tried again a few times: nothing was committed, so the whole of it is safe to repeat."""
    await ensure_collections(db)
    attempt = 0
    while True:
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction(read_concern=ReadConcern("snapshot"),
                                                     write_concern=WriteConcern("majority"), max_commit_time_ms=10000):
                    return await work(session)
        except PyMongoError as error:
            attempt += 1
            if attempt >= TRANSIENT_ATTEMPTS or not error.has_error_label("TransientTransactionError"):
                raise
            await asyncio.sleep(0.05 * attempt)


async def move_into_barn(db, owner_user_id: str, write_user_row) -> Dict[str, Any]:
    """Barn creation's commit point: ``write_user_row(session)`` puts the person in their new barn, and their barn
    plan moves with them, in one transaction. Either both happened or neither did."""
    async def work(session):
        await write_user_row(session)
        return await _settle_in(db, owner_user_id, session)
    return await _in_transaction(db, work)


async def finish(db, owner_user_id: str, outcome: Optional[Dict[str, Any]]) -> None:
    """After barn creation has committed. The barn exists and the person is in it whatever happens here, so nothing
    in this step fails the creation: it is all repeated by the next call for this person's plan.

    The second ``settle`` is what makes the two orders converge: a webhook that stored the plan while the creation
    was committing saw no barn yet, and the creation's transaction did not see its row."""
    try:
        await after_commit(db, outcome)
        await settle(db, owner_user_id)
    except Exception:
        logger.exception("barn plan: follow-up after barn creation failed for user %s; the next plan event repeats it",
                         owner_user_id)


async def settle_for_subscription(db, *, stripe_subscription_id: Optional[str] = None,
                                  subscription_id: Optional[str] = None) -> Dict[str, Any]:
    """After a webhook stored or changed a subscription row: settle its buyer's barn plan. A row that is not a barn
    tier costs one read."""
    query: Dict[str, Any] = ({"stripe_subscription_id": stripe_subscription_id} if stripe_subscription_id
                             else {"id": subscription_id})
    if not next(iter(query.values())):
        return {"owner_user_id": None, "moved": [], "left": []}
    sub = await db.subscriptions.find_one(query, {"_id": 0, "owner_user_id": 1, "plan_tier_code": 1})
    if not sub or (sub.get("plan_tier_code") or "").strip().lower() not in BARN_TIERS:
        return {"owner_user_id": None, "moved": [], "left": []}
    return await settle(db, sub.get("owner_user_id"))


def moved_rows(outcome: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return list((outcome or {}).get("moved", []))
