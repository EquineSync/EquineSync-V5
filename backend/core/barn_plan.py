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
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.barn_scope import BARN_MANAGEMENT_ROLES, role_of
from core.billing_workspace import personal_workspace_id
from core.comped_plans import comp_id
from core.entitlements import normalize_subscription_status
from core.store_subscriptions import is_active, is_store_subscription, store_subscription_row_id
from core.subscription_payment_ledger import COLLECTION as LEDGER

logger = logging.getLogger(__name__)

BARN_TIERS = frozenset({"starter_barn", "advanced_barn", "elite_barn"})
# Stripe's subscription statuses, each judged. A plan that is or can still become the barn's plan moves; "incomplete"
# is among them because it turns active minutes later, and the handlers then keep it on the stored account.
MOVES = frozenset({"incomplete", "trialing", "active", "past_due", "unpaid", "paused"})
STAYS = frozenset({"canceled", "incomplete_expired"})   # ended: it stays on the account it ended on
# The statuses for which the Stripe webhook clears an account's pointer and remembers the plan as the last it let go
# (routes/subscriptions_webhook_handlers.py, before _mirror_inactive_subscription_to_barn). The store webhook has its
# own rule, any status that is not in force (routes/store_subscriptions_webhook.py): see ``_let_go``.
LET_GO = frozenset({"canceled", "unpaid", "incomplete_expired"})
BARN_SOURCE = "self_serve_signup"                       # core.barn_joining.create_own_barn
AUDIT_ACTION = "billing.barn_plan_moved"
# Read or written inside the transaction: they must exist before it starts (two transactions that each create a
# collection race on its namespace).
COLLECTIONS = ("users", "barns", "subscriptions", "subscription_invoices", "payments", LEDGER)
_PLAN_FIELDS = ("subscription_id", "subscription_entitlements", "subscription_tier_code")
# What says which row a subscription is, as against what state it is in.
# A plan that can still be in force and that the move left on its buyer's own account, with why and since when
# (``{"reason", "barn_id", "at"}``). What the move left was returned to its caller and stored nowhere, so someone
# paying for a barn plan their barn does not have reached no one; the admin alerts read this (the lead's review,
# 15 Nov 2026). It goes when the plan moves, ends or stops being a barn's plan. The move clears it when it runs, and
# the end of a Stripe plan or a comp clears it too, but no move runs for an account nothing ever moved off: so the
# alert also judges the row as it is NOW (still a barn tier, in a status that can be in force) and never lists a
# stale mark (independent review, 15 Nov 2026). Each reason is its own kind of alert.
LEFT_FIELD = "plan_move_left"          # a stored field's name: renaming it would orphan the marks already written
# Stored statuses that are plainly an end, as they are usually spelt. The alert's query leaves these rows out, to
# read fewer; it walks the other marked rows oldest first, ``left_now`` judges each as it is read, and it stops once
# 500 are listed.
LEFT_NEVER_LISTED = ("canceled", "cancelled", "incomplete_expired")
# The statuses the alert lists: a plan in force, which bills (or will, at the end of its trial). The mark is written
# for every status a move would move (``MOVES``), but a plan still incomplete, unpaid or paused bills nothing, and
# the alert's words say the buyer may be paying (the lead's money review, 15 Nov 2026). It is judged as the row is
# read, so such a plan is listed from the moment it comes into force.
LEFT_LISTED = frozenset({"trialing", "active", "past_due"})
LEFT_ALERT_KEYS = {
    "barn_already_has_a_plan": "barn_plan_left_barn_has_plan",
    "workspace_points_elsewhere": "barn_plan_left_account_holds_another",
    "barn_has_its_own_store_plan": "barn_plan_left_barn_has_store_plan",
    "barn_has_its_own_comped_plan": "barn_plan_left_barn_has_comp",
}
_ROW_IDENTITY = frozenset({"_id", "id", "barn_id", "created_at", "moved_from_account_id", "moved_at", "moved_from_row_id",
                           LEFT_FIELD,
                           "plan_move_audited_at", "plan_move_audit_claimed_at", "plan_mirrors_stale",
                           "plan_mirrors_stale_account_id"})
_DUNNING_MIRRORS = ("dunning_stage", "dunning_restricted", "dunning_read_only")
# With the mark: the old account whose mirrors are stale too. A row that moved names that account for good
# (``moved_from_account_id``); a barn row the store webhook made, into which a stray row from the old account was
# merged, names none, and the stray row's mirrors on the old account were then never taken down (CodeRabbit, 14 Nov).
MIRRORS_OF = "plan_mirrors_stale_account_id"
# The waits between tries of a transaction another writer conflicted with: about five seconds in all. A person creating
# their barn at the moment their payment's webhook lands should wait a little, not be refused (lead, 14 Nov 2026).
TRANSIENT_WAITS = (0.1, 0.2, 0.4, 0.8, 1.5, 2.0)
_NAMESPACE_EXISTS = 48
_NOTHING: Dict[str, Any] = {"owner_user_id": None, "moved": [], "refiled": [], "left": []}
AUDIT_CLAIM_STALE = timedelta(minutes=10)
# How long the follow-up of a barn creation waits before each further try (``finish``).
FINISH_WAITS = (0.2, 1.0)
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
    for name in COLLECTIONS:
        # Asked for outright, as core/arena_admission does: no listing first (that needs listCollections, and a
        # failure there would fail every barn creation). Only "it already exists" is passed over; anything else is
        # a real failure and is raised.
        try:
            await db.create_collection(name, check_exists=False)
        except CollectionInvalid:
            pass
        except OperationFailure as error:
            if error.code != _NAMESPACE_EXISTS:
                raise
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


async def _refile(db, sub: Dict[str, Any], workspace: str, barn_id: str, stamp: Dict[str, Any], session) -> Dict[str, int]:
    """Re-key the money rows recorded for THIS plan on the person's own account to the barn. Each keeps where it came
    from. Safe to repeat: a row already on the barn is not matched. Only rows that name the plan are touched, because
    this also runs for the life of a moved plan and the person may hold a plan of their own on that account later:
    a Stripe plan's rows by its subscription id (and the invoices and payments recorded for it); a store plan's facts
    by the plan code the store webhook records on each fact. A plan with neither (comped, manual) has no money rows.

    A store fact recorded before facts carried a plan code names none (``None`` matches a missing field too), and
    goes with the account's one store row when that row moves. Known limit (fourth independent review, 13 Nov 2026):
    that row is rewritten when its product changes, so if it was a personal plan before it became this barn plan,
    the earlier plan's facts go to the barn too. No new fact is like this: the store webhook returns on an unknown
    product before it records one, so every fact written from now on names its plan.

    Second known limit (reviews of 14 Nov 2026): a store fact names its plan's tier, not its purchase. While another
    store barn plan of this person's is on the old account (``_store_plan_stays``), the put-right pass re-files no
    store fact from there, because it cannot tell that plan's facts from a late fact of the plan that moved. Such a
    late fact, filed on the old account without rewriting the row there, stays on the old account for as long as
    that other row does: the barn's ledger is short of it, and nothing here repairs it. The fix is the store
    webhook recording the purchase's identity on each fact; it is a follow-up."""
    counts = {"invoices": 0, "payments": 0, "ledger_facts": 0}
    if is_store_subscription(sub):
        facts = {"account_id": workspace, "source": "store",
                 "refs.plan_tier_code": {"$in": sorted(BARN_TIERS) + [None]}}
    else:
        sid = sub.get("stripe_subscription_id")
        if not sid:
            return counts   # never match "no subscription id": that is every unrelated row on the account
        mine = {"subscription_id": sid}
        invoices = await db.subscription_invoices.find(mine, {"_id": 0, "stripe_invoice_id": 1},
                                                       session=session).to_list(length=2000)
        payments = await db.payments.find(mine, {"_id": 0, "stripe_payment_intent_id": 1, "stripe_invoice_id": 1},
                                          session=session).to_list(length=2000)
        invoice_ids = sorted({row["stripe_invoice_id"] for row in invoices + payments if row.get("stripe_invoice_id")})
        intents = sorted({row["stripe_payment_intent_id"] for row in payments if row.get("stripe_payment_intent_id")})
        counts["invoices"] = (await db.subscription_invoices.update_many(
            {"barn_id": workspace, **mine}, {"$set": {"barn_id": barn_id, **stamp}}, session=session)).modified_count
        counts["payments"] = (await db.payments.update_many(
            {"barn_id": workspace, **mine}, {"$set": {"barn_id": barn_id, **stamp}}, session=session)).modified_count
        # Paid and cancel facts name the invoice or the subscription; refund and dispute facts name the payment.
        facts = {"account_id": workspace, "source": "stripe", "$or": [
            {"refs.stripe_subscription_id": sid}, {"refs.stripe_invoice_id": {"$in": invoice_ids}},
            {"refs.stripe_payment_intent_id": {"$in": intents}}]}
    counts["ledger_facts"] = (await db[LEDGER].update_many(
        facts, {"$set": {"account_id": barn_id, **stamp}}, session=session)).modified_count
    return counts


def _billing_moves(sub: Dict[str, Any], workspace: str, barn_id: str) -> Dict[str, Any]:
    """The billing decision a moved row carries: the barn, when the row was decided for the account it leaves;
    nothing for a row decided otherwise or not at all. Read from the row as this transaction read it."""
    return {"dunning_billing_barn_id": barn_id} if sub.get("dunning_billing_barn_id") == workspace else {}


def _clears(personal: Dict[str, Any], ids: List[str], customer: Optional[str], *, mirrors: bool) -> List[str]:
    """The fields of the person's own account row that belonged to the plan that left it. The dunning mirrors go
    only when that account's plan was this one (``mirrors``): put right later, they may be another plan's."""
    cleared = [key for key in _DUNNING_MIRRORS if key in personal] if mirrors else []
    if personal.get("subscription_id") in ids:
        cleared += list(_PLAN_FIELDS)
    if personal.get("last_inactive_subscription_id") in ids:
        cleared.append("last_inactive_subscription_id")
    if customer and personal.get("stripe_customer_id") == customer:
        cleared.append("stripe_customer_id")   # left on both rows it reads as shared with another account
    return cleared


def _let_go(state: Dict[str, Any], *, store: bool) -> bool:
    """Whether the webhook that owns this plan would have cleared its account's pointer: each provider by its own
    rule. A store plan is let go whenever it is not in force (paused included); a Stripe plan in ``LET_GO``."""
    if store:
        return not is_active(state)
    return normalize_subscription_status(state.get("status")) in LET_GO


async def _free_limits(db) -> Dict[str, Any]:
    """What an account with no plan in force is entitled to: the free plan's limits, which is what both webhooks
    write when an account lets go of a plan (``_mirror_inactive_subscription_to_barn``)."""
    from routes.subscriptions_webhook_handlers import _resolve_plan_for_snapshot   # local: that module imports this one

    return (await _resolve_plan_for_snapshot(db, "free")).get("feature_limits") or {}


def _mark() -> str:
    """A new value for ``plan_mirrors_stale``. A token, not True: the reader clears only the mark it read, so a mark
    set while it was working is kept (third independent review, 13 Nov 2026)."""
    return uuid4().hex


def _same_store_plan(sub: Dict[str, Any], target: Dict[str, Any], workspace: str, status: str) -> bool:
    """Whether the store row on the old account (``sub``) and the barn's store row (``target``) are one plan, so
    that the two are to be made one row.

    - Two rows that each name a store purchase, and name different ones, are never one plan.
    - Otherwise, the barn's row came from this workspace (it records so): yes. That is the plan that moved, and
      ``sub`` is a later event for it filed on the old account by a writer that read the buyer's row before the move.
    - Otherwise the barn's row was written by the store webhook for the barn itself, and carries no such record.
      The two are one plan only if they are the same store purchase (``store_transaction_hash``, made from the
      purchase's original transaction id). Two events for one purchase, one that read the person before the move
      and one after it, land this way; told apart by the record alone they were left as two rows (independent
      review, 14 Nov 2026).
    - And, for the same purchase, an ENDED row on the old account only if it is at least as new as the barn's row:
      an end filed late. An older ended row is a plan that ended there before the barn's own purchase, even when the
      store reuses the purchase's identity for a re-subscription (Apple does).

    A row in force on the old account is NOT taken for the barn's plan merely for being in force: the first pass
    leaves such rows behind on purpose (the account pointed elsewhere, or the barn already had a plan), and one of
    those beside a barn row another manager bought is a different plan (second delta review). A row with no
    purchase identity (written before rows carried one) is never the same purchase: it is left where it is."""
    ours, theirs = sub.get("store_transaction_hash"), target.get("store_transaction_hash")
    if ours and theirs and ours != theirs:
        # Two purchases, whatever else is so. The record of having come from this workspace stays on the barn's row
        # for good (the store webhook writes over the row's other fields and leaves it): after the plan that moved
        # has ended, another purchase written onto that row still carries it (third delta review, 14 Nov 2026).
        return False
    if target.get("moved_from_account_id") == workspace:
        return True
    if not (ours and theirs):
        return False
    return status in MOVES or (sub.get("store_last_event_at_ms") or 0) >= (target.get("store_last_event_at_ms") or 0)


def left_now(sub: Dict[str, Any]) -> bool:
    """Whether a row's mark is still worth showing: it carries one, it is still a barn's plan, and it is in force
    (``LEFT_LISTED``). The tier and the status are read with the normalizers the move itself uses (a row with no
    status reads as active there; a tier is compared lowercased). The move marks more than this lists: a plan still
    incomplete, unpaid or paused keeps its mark and is listed once it comes into force. Whether the reason still
    holds (the barn still has its other plan, say) is the move's to judge, when it next runs. The row's provider is
    not read: a comped plan left behind is listed too, which is why the words say "if this plan is billed".

    Never raises: the alerts route reads every marked row through this, and one odd row (a field of another type,
    from an import or a hand edit) must not take every alert away from support (independent reviews, 15 Nov 2026)."""
    left, tier, status = sub.get(LEFT_FIELD), sub.get("plan_tier_code"), sub.get("status")
    # The reason is one of the known ones, as text: the alert uses it as a key (a list there would raise).
    if not (isinstance(left, dict) and isinstance(left.get("reason"), str) and left["reason"] in LEFT_ALERT_KEYS):
        return False
    if not isinstance(tier, str) or not (status is None or isinstance(status, str)):
        return False
    return tier.strip().lower() in BARN_TIERS and normalize_subscription_status(status) in LEFT_LISTED


async def _leave(db, outcome: Dict[str, Any], sub: Dict[str, Any], name: str, reason: str, barn_id: str, session) -> None:
    """The move leaves this plan where it is. Said to the caller, and kept on the row (``LEFT_FIELD``) while the plan
    can still be in force: an ended plan stays on the account it ended on and bills nobody, so it carries no mark.
    Written once for a reason: a repeat keeps the first time."""
    outcome["left"].append({"subscription_id": name, "reason": reason})
    if normalize_subscription_status(sub.get("status")) in MOVES:
        await db.subscriptions.update_one(
            {"_id": sub["_id"], f"{LEFT_FIELD}.reason": {"$ne": reason}},
            {"$set": {LEFT_FIELD: {"reason": reason, "barn_id": barn_id, "at": _now()}}}, session=session)
    else:
        await _unmark_left(db, sub, session)


async def _unmark_left(db, sub: Dict[str, Any], session) -> None:
    if sub.get(LEFT_FIELD):
        await db.subscriptions.update_one({"_id": sub["_id"]}, {"$unset": {LEFT_FIELD: ""}}, session=session)


async def _settle_in(db, owner_user_id: Optional[str], session) -> Dict[str, Any]:
    """The move itself, inside the caller's transaction. Returns what moved, what was put right, and what was left,
    with reasons.

    Two passes. The first moves a barn plan that is on the person's own account. The second puts right what a
    writer working from an older read left behind for a plan already on the barn: an account pointer set again, or
    an invoice, payment or fact filed on the old account (independent reviews, 13 Nov 2026: webhook handlers read a
    row and write later, and the move can commit in between)."""
    outcome: Dict[str, Any] = {"owner_user_id": owner_user_id, "moved": [], "refiled": [], "left": []}
    if not owner_user_id:
        return outcome
    user = await db.users.find_one({"id": owner_user_id}, {"_id": 0}, session=session)
    barn_id = await created_barn_id(db, user, session=session)
    if not barn_id:
        return outcome
    workspace = personal_workspace_id(user)
    personal = await db.barns.find_one({"id": workspace}, {"_id": 0}, session=session) or {}
    # Every row, not the first fifty: an account with a long history of ended plans would otherwise never have its
    # plan in force looked at, on this call or any later one (CodeRabbit, 14 Nov 2026).
    rows = await db.subscriptions.find({"barn_id": workspace, "owner_user_id": owner_user_id},
                                       session=session).to_list(length=None)
    for sub in rows:
        if (sub.get("plan_tier_code") or "").strip().lower() not in BARN_TIERS:
            await _unmark_left(db, sub, session)   # changed to a plan that is not a barn's: nothing is left to move
            continue
        ids = [value for value in (sub.get("id"), sub.get("stripe_subscription_id")) if value]
        name = sub.get("stripe_subscription_id") or sub.get("id")
        store = is_store_subscription(sub)
        # A comped plan's row id is made from its account too (core.comped_plans.comp_id). Moved, it takes the id made
        # from the barn, as a store row does: left with the old account's id, the next comp granted to that account
        # finds this row under that id and writes it back there, and the barn and the person's own account then
        # point at one row (the lead's review, 15 Nov 2026).
        comp = not store and sub.get("id") == comp_id(workspace)
        new_id = store_subscription_row_id(barn_id) if store else comp_id(barn_id) if comp else sub.get("id")
        status = normalize_subscription_status(sub.get("status"))
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1, "last_inactive_subscription_id": 1},
                                       session=session) or {}
        target = await db.subscriptions.find_one({"id": new_id}, session=session) if store or comp else None
        if comp and target is not None:
            # The barn has a comp record of its own under that id (in force or ended): nothing is merged or
            # overwritten, and the row here stays where it is.
            await _leave(db, outcome, sub, name, "barn_has_its_own_comped_plan", barn_id, session)
            continue
        if target is not None and not _same_store_plan(sub, target, workspace, status):
            # A store row's id is made from its account, so the barn's store row has this id whatever plan it is.
            # This one is the barn's own purchase, made after the barn existed: a different plan. The row here is
            # left where it is (an ended plan stays on the account it ended on), and the barn's own plan is not
            # touched (lead's review, 14 Nov 2026).
            await _leave(db, outcome, sub, name, "barn_has_its_own_store_plan", barn_id, session)
            continue
        known = ids + [new_id]
        # The barn already holds it (points at it, or let it go last): it was moved, and a write made from an older
        # read put the row back on the old account.
        the_barns_already = (barn.get("subscription_id") in known
                             or (not barn.get("subscription_id") and barn.get("last_inactive_subscription_id") in known))
        if status not in MOVES and not the_barns_already:
            await _unmark_left(db, sub, session)
            continue   # an ended plan the barn never held stays on the account it ended on
        pointer = personal.get("subscription_id")
        # The account's plan is the one it points at, or, with no pointer, the one it let go last: a plan that went
        # unpaid has its pointer cleared and is remembered there (as billing_workspace.subscription_holds_barn reads).
        held_here = pointer in ids or (not pointer and personal.get("last_inactive_subscription_id") in ids)
        if not (held_here or the_barns_already):
            await _leave(db, outcome, sub, name, "workspace_points_elsewhere", barn_id, session)
            continue
        if barn.get("subscription_id") and barn["subscription_id"] not in known:
            await _leave(db, outcome, sub, name, "barn_already_has_a_plan", barn_id, session)
            continue
        stamp = {"moved_from_account_id": workspace, "moved_at": _now()}
        # Which account the plan bills (#960: ``dunning_billing_barn_id``, recorded once when the plan was made) moves
        # with it: a plan decided for the account it is leaving is the barn's from now on, so dunning stamps, holds
        # and lifts the barn for it. A row not decided yet stays undecided, and is decided the first time dunning
        # asks, from where it then sits (round three of #960, the group lead's ruling, 18 Nov 2026: the stored record
        # stays true for every reader).
        billing = _billing_moves(sub, workspace, barn_id)
        state = sub
        if target is not None:
            # A store event filed on the old account after the move made a second row there. One plan, one row: the
            # barn's row takes the newer state, and the stray row goes.
            if (sub.get("store_last_event_at_ms") or 0) >= (target.get("store_last_event_at_ms") or 0):
                fields = {**{key: value for key, value in sub.items() if key not in _ROW_IDENTITY}, **billing}
                await db.subscriptions.update_one(
                    {"_id": target["_id"]},
                    {"$set": {**fields, "updated_at": stamp["moved_at"], "plan_mirrors_stale": _mark(),
                              MIRRORS_OF: workspace}}, session=session)
            else:
                state = target   # the stray row is the older one: the barn's row already says what is true
                await db.subscriptions.update_one(
                    {"_id": target["_id"]}, {"$set": {"plan_mirrors_stale": _mark(), MIRRORS_OF: workspace}},
                    session=session)
            await db.subscriptions.delete_one({"_id": sub["_id"], "barn_id": workspace}, session=session)
        else:
            # A store or comped row takes a new id here. What it was called is kept on the row, for the audit and
            # for anyone tracing a record that names the old id (the lead's review, 15 Nov 2026).
            renamed = {"moved_from_row_id": sub.get("id")} if new_id != sub.get("id") else {}
            moved = await db.subscriptions.update_one(
                {"_id": sub["_id"], "barn_id": workspace},
                {"$set": {"barn_id": barn_id, "id": new_id, "updated_at": stamp["moved_at"], "plan_mirrors_stale": _mark(),
                          **stamp, **renamed, **billing},
                 "$unset": {LEFT_FIELD: ""}}, session=session)
            if moved.matched_count != 1:
                outcome["left"].append({"subscription_id": name, "reason": "changed_while_moving"})
                continue
        status = normalize_subscription_status(state.get("status"))
        # The Stripe customer that pays for this plan goes with it. The row's own, or for a Stripe-billed row that
        # carries none, the account's. A comped or manual plan is billed to nobody: the account's customer (there
        # as soon as any paid checkout was opened, even an abandoned one) is not this plan's and stays.
        customer = None if store else (sub.get("stripe_customer_id")
                                       or (personal.get("stripe_customer_id") if sub.get("stripe_subscription_id") else None))
        mirrors = {key: personal[key] for key in _DUNNING_MIRRORS if key in personal} if held_here else {}
        # The barn points at its plan unless the plan is one an account lets go of (the webhook clears the pointer
        # of an unpaid or ended plan and remembers it as the last): then the barn remembers it the same way, under
        # the id its row has now. A store row's id is made from its account, and the mirrors are written only for
        # the id the barn remembers (billing_workspace.subscription_holds_barn).
        points = not _let_go(state, store=store) and (pointer in ids or the_barns_already)
        # A plan the barn does not point at entitles it to what any account without a plan has, never to paid
        # limits. Judged first, and not from the old account's row: the webhook that lets a plan go writes the free
        # limits there, but it may not have yet (its status write and its pointer write are two writes, and this
        # move can commit between them). Otherwise the old account's entitlements are this plan's only while that
        # account held it: put right later, they may be a plan of the person's own. And only when the old account's
        # row is the state being kept: when the barn's row is the newer one, the old account's limits are an older
        # state's, and the barn keeps its own (CodeRabbit, 14 Nov 2026).
        if not points:
            entitlements = await _free_limits(db)
        elif held_here and state is sub and personal.get("subscription_entitlements") is not None:
            entitlements = personal["subscription_entitlements"]
        else:
            entitlements = state.get("entitlements_snapshot") or {}
        await db.barns.update_one({"id": barn_id}, {"$set": {
            **({"subscription_id": new_id} if points else
               {"subscription_id": None, "last_inactive_subscription_id": sub.get("stripe_subscription_id") or new_id}),
            "subscription_entitlements": entitlements,
            "subscription_tier_code": state.get("plan_tier_code"),
            "subscription_updated_at": stamp["moved_at"],
            **({"stripe_customer_id": customer} if customer else {}), **mirrors}}, session=session)
        cleared = _clears(personal, ids, customer, mirrors=held_here)
        await db.barns.update_one({"id": workspace}, {
            **({"$unset": {key: "" for key in cleared}} if cleared else {}),
            "$set": {"subscription_updated_at": stamp["moved_at"], "plan_moved_to_barn_id": barn_id}}, session=session)
        if held_here:
            # The old account's restriction has just gone to the barn (``mirrors``) and left the account. The plans
            # that set it stay filed here: an ended plan stays on the account it ended on, an unpaid one the account
            # no longer points at is left. From this write on each of them holds the barn instead (#960 R1, the group
            # lead's ruling, 18 Nov 2026: a move never sheds a restriction): dunning stamps their later stages on the
            # barn, lifts the barn when they are settled, and does not let the barn's own plan lift it while they are
            # owed (core.dunning.held_account). Every row with a stage, not only those already marked as debts: a
            # cancel whose end check has not run yet has a stage and no mark. A row with no stage owes nothing and is
            # not written. In this transaction, so the mirrors and the rows that answer for them move together.
            from core.dunning import HOLDS_BARN_FIELD, STAGE_NONE
            await db.subscriptions.update_many(
                {"barn_id": workspace, "dunning_stage": {"$nin": [None, STAGE_NONE]}, HOLDS_BARN_FIELD: {"$in": [None]}},
                {"$set": {HOLDS_BARN_FIELD: barn_id}}, session=session)
        counts = await _refile(db, sub, workspace, barn_id, stamp, session)
        outcome["moved"].append({"subscription_id": name, "row_id": new_id, "from_account_id": workspace,
                                 "to_account_id": barn_id, "plan_tier_code": state.get("plan_tier_code"),
                                 "status": status, **counts})
        personal = {key: value for key, value in personal.items() if key not in cleared}
    # Second pass: plans already on the barn.
    settled = await db.subscriptions.find(
        {"barn_id": barn_id, "owner_user_id": owner_user_id, "moved_from_account_id": workspace},
        session=session).to_list(length=None)
    for sub in settled:
        ids = [value for value in (sub.get("id"), sub.get("stripe_subscription_id")) if value]
        name = sub.get("stripe_subscription_id") or sub.get("id")
        customer = None if is_store_subscription(sub) else sub.get("stripe_customer_id")
        cleared = _clears(personal, ids, customer, mirrors=False)
        if cleared:
            await db.barns.update_one({"id": workspace}, {"$unset": {key: "" for key in cleared}}, session=session)
            personal = {key: value for key, value in personal.items() if key not in cleared}
        if is_store_subscription(sub) and await _store_plan_stays(db, workspace, owner_user_id, session):
            # A store barn plan of this person's is on the old account still: the first pass left it there (another
            # purchase than this row's, or one that ended there). A store fact names its plan's tier, not its
            # purchase, so the store facts on that account cannot be told from that plan's own: they stay with it.
            # Re-filed, a purchase left on the old account had its payments booked to the barn (review of the last
            # commit, 14 Nov 2026).
            counts = {"invoices": 0, "payments": 0, "ledger_facts": 0}
        else:
            counts = await _refile(db, sub, workspace, barn_id,
                                   {"moved_from_account_id": workspace, "moved_at": _now()}, session)
        # A barn that points at a plan has that plan's limits. A change of plan writes the new limits on the row and
        # then on the account that holds it; the move can commit between the two, giving the barn the limits it
        # found on the old account (the old ones) while the second write goes to an account that no longer holds
        # the plan. Written again here from the row. Only for a row that records its limits (an older row may not),
        # and only while the barn still points at this plan (CodeRabbit on #1466, 15 Nov 2026).
        limits = sub.get("entitlements_snapshot")
        limits_put_right = False
        if isinstance(limits, dict) and limits:
            put = await db.barns.update_one(
                {"id": barn_id, "subscription_id": {"$in": ids}, "subscription_entitlements": {"$ne": limits}},
                {"$set": {"subscription_entitlements": limits, "subscription_updated_at": _now()}}, session=session)
            limits_put_right = put.modified_count == 1
        if cleared or any(counts.values()) or limits_put_right:
            await db.subscriptions.update_one({"_id": sub["_id"]}, {"$set": {"plan_mirrors_stale": _mark()}}, session=session)
            outcome["refiled"].append({"subscription_id": name, "row_id": sub.get("id"), "from_account_id": workspace,
                                       "to_account_id": barn_id, "account_fields_cleared": sorted(cleared),
                                       "limits_put_right": limits_put_right, **counts})
    return outcome


async def _store_plan_stays(db, workspace: str, owner_user_id: str, session) -> bool:
    """Whether a store-bought barn plan of this person's is on their old account now (read inside the move's
    transaction, after its first pass)."""
    rows = await db.subscriptions.find({"barn_id": workspace, "owner_user_id": owner_user_id},
                                       session=session).to_list(length=None)
    return any(is_store_subscription(row) and (row.get("plan_tier_code") or "").strip().lower() in BARN_TIERS
               for row in rows)


async def _refresh_mirrors(db, owner_user_id: str) -> None:
    """The account mirrors (``account_subscriptions``, ``account_usage_limits``) of every plan this person's move
    touched, re-derived by the existing sync. Hangs on a mark set inside the move's transaction, not on "this call
    moved it", so a failure here is finished by the next call, and a plan put right a second time is done again.

    The barn's mirrors come from its row. The old account's come from the plan it holds now, if any: the one it
    points at, or with no pointer the one it let go last (a plan of the person's own that went unpaid still shows as
    unpaid there). With neither, no subscription of its own exists to derive them from and they go.

    The mark is cleared only if it is still the one read here: a move that commits while this runs sets a new one,
    and its own call then finds it."""
    from core.subscription_records import sync_account_subscription_by_id, sync_account_subscription_records

    stale = await db.subscriptions.find(
        {"owner_user_id": owner_user_id, "plan_mirrors_stale": {"$nin": [None, False]}},
        {"_id": 1, "id": 1, "moved_from_account_id": 1, "plan_mirrors_stale": 1, MIRRORS_OF: 1}).to_list(length=20)
    for sub in stale:
        await sync_account_subscription_by_id(db, subscription_id=sub.get("id"))
        old = sub.get("moved_from_account_id") or sub.get(MIRRORS_OF)
        if old:
            own = await _plan_the_account_holds(db, old)
            if own:
                await sync_account_subscription_records(db, own)
            else:
                for collection in (db.account_subscriptions, db.account_usage_limits):
                    await collection.delete_many({"account_id": old})
                # A plan of the person's own stored in that moment (its webhook writes the account's pointer, then
                # its mirrors) may have had its mirrors taken by the delete. Looked at again, after it: whatever
                # the account holds now has its mirrors derived again (CodeRabbit, 14 Nov 2026).
                own = await _plan_the_account_holds(db, old)
                if own:
                    await sync_account_subscription_records(db, own)
        await db.subscriptions.update_one({"_id": sub["_id"], "plan_mirrors_stale": sub["plan_mirrors_stale"]},
                                          {"$set": {"plan_mirrors_stale": False}, "$unset": {MIRRORS_OF: ""}})


async def _plan_the_account_holds(db, account_id: str) -> Optional[Dict[str, Any]]:
    """The subscription an account's mirrors are derived from: the one it points at, or with no pointer the one it
    let go last. None when it holds neither."""
    account = await db.barns.find_one(
        {"id": account_id}, {"_id": 0, "subscription_id": 1, "last_inactive_subscription_id": 1}) or {}
    holds = account.get("subscription_id") or account.get("last_inactive_subscription_id")
    if not holds:
        return None
    return await db.subscriptions.find_one(
        {"barn_id": account_id, "$or": [{"id": holds}, {"stripe_subscription_id": holds}]}, {"_id": 0})


async def after_commit(db, outcome: Optional[Dict[str, Any]]) -> None:
    """What follows a committed move and is safe to repeat: the account mirrors are re-derived, then each moved plan
    with no audit row yet is audited. Each hangs on its own stored mark (``plan_mirrors_stale``,
    ``plan_move_audited_at``), so a failure anywhere is finished by the next call."""
    from core import audit

    owner_user_id = (outcome or {}).get("owner_user_id")
    if not owner_user_id:
        return
    await _refresh_mirrors(db, owner_user_id)
    unaudited = await db.subscriptions.find(
        {"owner_user_id": owner_user_id, "moved_from_account_id": {"$nin": [None, ""]},
         "plan_move_audited_at": {"$in": [None]}},
        {"_id": 1, "id": 1, "stripe_subscription_id": 1, "barn_id": 1, "moved_from_account_id": 1, "moved_at": 1,
         "plan_tier_code": 1, "moved_from_row_id": 1}).to_list(length=20)
    # Keyed on the row's id as it is NOW (``row_id``). A store or comped row is renamed by the move, and a move's
    # ``subscription_id`` is what it was called before: looked up under that, such a plan's audit had no counts.
    by_row = {move["row_id"]: move for move in (outcome or {}).get("moved", [])}
    for sub in unaudited:
        name = sub.get("stripe_subscription_id") or sub.get("id")
        moved = by_row.get(sub.get("id"))
        counts = {key: moved[key] for key in ("invoices", "payments", "ledger_facts")} if moved else None
        # Two calls can arrive here together (a webhook and barn creation). The row is claimed first, in one write,
        # so one of them audits it; the claim is given back on any failure, and a claim left by a process that died
        # is taken over after AUDIT_CLAIM_STALE.
        stale = (datetime.now(timezone.utc) - AUDIT_CLAIM_STALE).isoformat()
        claimed = await db.subscriptions.update_one(
            {"_id": sub["_id"], "plan_move_audited_at": {"$in": [None]},
             "$or": [{"plan_move_audit_claimed_at": {"$in": [None]}}, {"plan_move_audit_claimed_at": {"$lt": stale}}]},
            {"$set": {"plan_move_audit_claimed_at": _now()}})
        if claimed.modified_count != 1:
            continue
        try:
            # An audit row already there means it was written and the stamp after it was lost (a crash between the
            # two): written again it would be a second row for one move (CodeRabbit, 14 Nov 2026). The look is
            # inside the same guard as the write: if either fails the claim is given back, so the next call can
            # audit at once and need not wait out AUDIT_CLAIM_STALE.
            already = await db.audit_log.find_one({"action": AUDIT_ACTION, "resource_id": name}, {"_id": 1})
            if not already:
                await audit.record_required(
                    action=AUDIT_ACTION, user={"id": owner_user_id}, barn_id=sub.get("barn_id"),
                    resource_type="subscription", resource_id=name, outcome="success",
                    metadata={"from_account_id": sub.get("moved_from_account_id"), "to_account_id": sub.get("barn_id"),
                              # What the record was called on that account, when the move renamed it; else None.
                              "from_row_id": sub.get("moved_from_row_id"),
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
        return dict(_NOTHING)
    outcome = await _in_transaction(db, lambda own: _settle_in(db, owner_user_id, own))
    if outcome["moved"]:
        # A money row another event inserted while this move was in flight was not in its snapshot, and that event's
        # own check ran before this commit. One more pass sees it (barn creation makes the same second call).
        again = await _in_transaction(db, lambda own: _settle_in(db, owner_user_id, own))
        outcome["refiled"] += again["refiled"]
        outcome["moved"] += again["moved"]
    await after_commit(db, outcome)
    return outcome


def commit_unknown(error: BaseException) -> bool:
    """Whether a failure leaves it unknown whether the transaction committed: MongoDB could not confirm the commit.
    Every other failure of a transaction is known: it raised before committing, or was aborted, and nothing in it
    was written."""
    return isinstance(error, PyMongoError) and error.has_error_label("UnknownTransactionCommitResult")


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
            if commit_unknown(error) or attempt >= len(TRANSIENT_WAITS) or not error.has_error_label("TransientTransactionError"):
                raise
            await asyncio.sleep(TRANSIENT_WAITS[attempt])
            attempt += 1


async def where_the_person_is(db, owner_user_id: str) -> Dict[str, Any]:
    """The person's barn and workspace as stored now: what decides an outcome nothing else can."""
    return await db.users.find_one({"id": owner_user_id}, {"_id": 0, "barn_id": 1, "workspace": 1}) or {}


async def move_into_barn(db, owner_user_id: str, barn_id: str, write_user_row) -> Optional[Dict[str, Any]]:
    """Barn creation's commit point: ``write_user_row(session)`` puts the person in their new barn, and their barn
    plan moves with them, in one transaction. Either both happened or neither did.

    When MongoDB cannot say whether the commit happened, the person's row decides: in the new barn means it did
    (the plan moved with it; ``finish`` then does the rest from stored state), anything else is raised."""
    async def work(session):
        await write_user_row(session)
        return await _settle_in(db, owner_user_id, session)
    try:
        return await _in_transaction(db, work)
    except PyMongoError as error:
        if not commit_unknown(error):
            raise
        try:
            placed = await where_the_person_is(db, owner_user_id)
        except Exception:
            # The read that would have settled it failed too (the same outage, most likely). The outcome is still
            # unknown, and must be raised as that: raised as the read's own failure it would carry no label, and
            # the creation would be told "nothing was saved" when it may have committed (independent review,
            # 14 Nov 2026).
            raise error
        if placed.get("barn_id") != barn_id:
            raise
        logger.warning("barn plan: the commit that created barn %s was not confirmed, and the person is in it", barn_id)
        return {**_NOTHING, "owner_user_id": owner_user_id}


async def finish(db, owner_user_id: str, outcome: Optional[Dict[str, Any]]) -> None:
    """After barn creation has committed. The barn exists and the person is in it whatever happens here, so nothing
    in this step fails the creation: it is all repeated by the next call for this person's plan.

    The second ``settle`` is what makes the two orders converge: a webhook that stored the plan while the creation
    was committing saw no barn yet, and the creation's transaction did not see its row."""
    # Tried again here, a few times, before it is left to the next plan event: a comped plan has no later event, so
    # one failed read left its mirrors and its audit undone for good (CodeRabbit on #1466, 14 Nov 2026). Every step
    # is safe to repeat. What still fails after these tries is left as before, and the marks on the rows remain.
    for wait in (0, *FINISH_WAITS):
        if wait:
            await asyncio.sleep(wait)
        try:
            await after_commit(db, outcome or {**_NOTHING, "owner_user_id": owner_user_id})
            await settle(db, owner_user_id)
            return
        except Exception:
            logger.exception("barn plan: follow-up after barn creation failed for user %s; tried again, then left "
                             "to the next plan event", owner_user_id)


async def settle_for_subscription(db, *, stripe_subscription_id: Optional[str] = None,
                                  subscription_id: Optional[str] = None) -> Dict[str, Any]:
    """After a webhook stored or changed a subscription row: settle its buyer's barn plan. A row that is not a barn
    tier costs one read."""
    query: Dict[str, Any] = ({"stripe_subscription_id": stripe_subscription_id} if stripe_subscription_id
                             else {"id": subscription_id})
    if not next(iter(query.values())):
        return dict(_NOTHING)
    sub = await db.subscriptions.find_one(query, {"_id": 0, "owner_user_id": 1, "plan_tier_code": 1})
    if not sub or (sub.get("plan_tier_code") or "").strip().lower() not in BARN_TIERS:
        return dict(_NOTHING)
    return await settle(db, sub.get("owner_user_id"))


async def settle_for_account(db, account_id: Optional[str]) -> Dict[str, Any]:
    """After a webhook filed something on a person's own account: if a barn plan has moved off that account, put
    anything just filed there with the plan. A handler resolves the account from the row it read, and the move can
    commit before it writes. One read by id for an account no plan ever left."""
    if not account_id or not transactional(db):
        return dict(_NOTHING)
    row = await db.barns.find_one({"id": account_id}, {"_id": 0, "plan_moved_to_barn_id": 1, "owner_user_id": 1})
    if not row or not row.get("plan_moved_to_barn_id"):
        return dict(_NOTHING)
    owner = row.get("owner_user_id") or (await db.subscriptions.find_one(
        {"moved_from_account_id": account_id}, {"_id": 0, "owner_user_id": 1}) or {}).get("owner_user_id")
    return await settle(db, owner)


def moved_rows(outcome: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Plans this call put on a barn, whether moved now or put right."""
    return list((outcome or {}).get("moved", [])) + list((outcome or {}).get("refiled", []))
