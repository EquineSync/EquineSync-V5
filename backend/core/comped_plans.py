"""Comped plans: a platform administrator gives a workspace a paid plan free of charge.

A comp is a subscription row like any other, so every reader that asks "is this
plan active?" honours it: ``status`` is ``active`` (core/entitlements
ENTITLEMENT_ACTIVE_STATUSES; a status of "comped" would read as no plan), the
barn's pointer names it, and the account projection is synced. What makes it a
comp is ``billing_provider: "comped"`` with ``comped_by``, ``amount_cents: 0``
and no Stripe or store ids, so dunning (Stripe ids only), the subscription
mailer (``pending_emails`` empty) and revenue (basis "zero") leave it alone, and
the admin refund, void and credit routes refuse it.

The plan decides the workspace, exactly as a checkout would (#708): a person's
own plans (owner, trainer, provider Premium) go on that person's private
workspace; barn, enterprise and community plans go on the named facility barn.
A comp never replaces a plan someone is paying for (Stripe or a store); end that
first. One comp row per workspace (``comp_<barn id>``): granting again changes
its plan, and ending it releases the barn's pointer only if it still holds it.

One transaction per action (the lead, 7693571225 on #1981): a grant, an end, and
a free period's grant, new end and end each write their subscription row, the
workspace's pointer, the account records and their ``billing_actions`` row in one
MongoDB transaction (``in_transaction``). A failure before the commit leaves
nothing written, so the request sent again does the whole action; a write to the
same plan in the same instant (a barn-plan move, another grant, an end) conflicts
with it, and one of the two wins whole.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from fastapi import HTTPException
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

T = TypeVar("T")

PROVIDER = "comped"
# Every collection a comp's or a free period's transaction writes. Each must exist before the first transaction runs,
# or a fresh database can fail that transaction (``ensure_collections``, at startup and before each one).
COLLECTIONS = ("subscriptions", "barns", "account_subscriptions", "account_usage_limits", "billing_actions")
# A transient conflict (another writer touched the same plan or pointer) is tried again: nothing was committed.
TRANSIENT_WAITS = (0.1, 0.2, 0.4, 0.8, 1.5, 2.0)
# A commit MongoDB cannot confirm is sent this many times in all, each waiting at most max_commit_time_ms (10s), and
# not sent again once this long has passed since the first (a request is not held for minutes).
COMMIT_TRIES = 3
COMMIT_RESEND_SECONDS = 15.0
_MAX_TIME_EXPIRED = 50
_NAMESPACE_EXISTS = 48
_ensured: set = set()


class PointerMoved(Exception):
    """Raised inside a grant's transaction when the workspace's pointer, or the record the grant's checks read, is not
    the one read: the transaction is aborted, so nothing of the grant is written, and the caller answers 409."""


class WriteUnconfirmed(Exception):
    """MongoDB could not confirm an action's commit, and the action's ``billing_actions`` row is not there to show it
    was written (``run_recorded``). The caller answers 503: the same request sent again does the action, or, if it
    was written after all, answers that it was."""


_UNREAD = object()


async def ensure_collections(db) -> None:
    """Create any collection a comp's transaction writes that does not exist yet (as core/barn_plan does). Called at
    startup and before each transaction; once per database and process."""
    key = (id(getattr(db, "client", None)), getattr(db, "name", None))
    if key in _ensured:
        return
    for name in COLLECTIONS:
        try:
            await db.create_collection(name, check_exists=False)
        except CollectionInvalid:
            pass
        except OperationFailure as error:
            if error.code != _NAMESPACE_EXISTS:
                raise
    _ensured.add(key)


def commit_unknown(error: BaseException) -> bool:
    """Whether MongoDB could not confirm the commit, so it is unknown whether the action was written. The routes then
    answer an error; the same request sent again reads what was committed and answers from it."""
    return isinstance(error, PyMongoError) and error.has_error_label("UnknownTransactionCommitResult")


async def _commit(session) -> None:
    """Commit, and send the commit again while MongoDB cannot confirm it, as the driver advises (a commit is safe to
    send again): a commit still on its way, or waiting for a majority, then lands and is confirmed (the second
    independent review of PR D). A transient error is raised as it is: nothing was committed, and the transaction is
    tried again from the start. Any other error from the commit leaves it unknown whether the primary applied it, so
    it is raised as an unconfirmed commit (``commit_unknown``), never as one known to have written nothing."""
    started = time.monotonic()
    for tries_left in range(COMMIT_TRIES - 1, -1, -1):
        try:
            await session.commit_transaction()
            return
        except PyMongoError as error:
            if commit_unknown(error):
                # Not sent again once it ran out of time waiting for a majority, as the driver's with_transaction (the
                # third independent review): the next would wait as long. The ledger row decides then.
                ran_out = isinstance(error, OperationFailure) and error.code == _MAX_TIME_EXPIRED
                if tries_left and not ran_out and time.monotonic() - started < COMMIT_RESEND_SECONDS:
                    continue
                raise
            if error.has_error_label("TransientTransactionError"):
                raise
            raise PyMongoError(f"the commit was not confirmed: {error}",
                               error_labels=["UnknownTransactionCommitResult"]) from error


async def in_transaction(db, work: Callable[[Any], Awaitable[T]]) -> T:
    """Run ``work(session)`` in one snapshot transaction, committed with a majority. A transient conflict is tried
    again from the start, a few times (nothing was committed); any other failure in the work aborts it, so nothing is
    written; a commit MongoDB cannot confirm is sent again (``_commit``)."""
    await ensure_collections(db)
    attempt = 0
    while True:
        try:
            async with await db.client.start_session() as session:
                session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                                          max_commit_time_ms=10000)
                try:
                    result = await work(session)
                except BaseException:
                    if session.in_transaction:
                        try:
                            await session.abort_transaction()
                        except PyMongoError:
                            pass  # ending the session aborts it too; the work's own error is the one raised
                    raise
                await _commit(session)
                return result
        except PyMongoError as error:
            if (commit_unknown(error) or attempt >= len(TRANSIENT_WAITS)
                    or not error.has_error_label("TransientTransactionError")):
                raise
            await asyncio.sleep(TRANSIENT_WAITS[attempt])
            attempt += 1


async def run_recorded(db, work: Callable[[Any], Awaitable[T]], *, ledger_id: str, act=None,
                       wrote_nothing: Optional[Callable[[Any], bool]] = None) -> T:
    """``in_transaction`` for an action whose ``billing_actions`` row (``ledger_id``, made before the transaction)
    is written in the same transaction, so that row says whether the action was committed. Answers the work's result.

    When MongoDB could not confirm the commit, even sent again (the independent reviews of PR D: it answered 500, and
    the same request sent again could read as refused): the row, read with a majority, decides. There, the action was
    committed, and the result of the work that was committed is answered; not there, ``WriteUnconfirmed`` (the commit
    may still land, so the caller says it could not be confirmed, never that nothing was written). Any other failure
    aborted the transaction, so nothing was written: ``act.no_effect()`` lets the audit record it as failed rather
    than uncertain, and the error is raised.

    ``wrote_nothing(result)`` says when the work answered that it wrote nothing (an end or a move that found its plan
    changed): that transaction had nothing to commit, so its result is answered as it is, with no ledger read (the
    third independent review: it answered 503 and was audited uncertain)."""
    last = {}

    async def recorded(session):
        last["result"] = await work(session)  # the last try's, the one committed if any was
        return last["result"]

    try:
        return await in_transaction(db, recorded)
    except PyMongoError as error:
        if not commit_unknown(error):
            if act is not None:
                act.no_effect()
            raise
        if wrote_nothing is not None and "result" in last and wrote_nothing(last["result"]):
            return last["result"]
        ledger = db.billing_actions.with_options(read_concern=ReadConcern("majority"))
        try:
            recorded_row = await ledger.find_one({"id": ledger_id}, {"_id": 0, "id": 1})
        except PyMongoError as read_error:
            # The read that decides it failed too (losing the primary can cause both): still unknown, so answered as
            # an unconfirmed commit, which says the same request can be sent again (the lead, accepting #2101).
            raise WriteUnconfirmed(ledger_id) from read_error
        if recorded_row:
            if act is not None:
                act.note(commit_confirmed_by="billing_actions")
            return last.get("result")
        raise WriteUnconfirmed(ledger_id) from error
    except PointerMoved:
        raise
    except Exception:
        # Raised inside the work, so the transaction was aborted: nothing was written.
        if act is not None:
            act.no_effect()
        raise


def unconfirmed_answer() -> HTTPException:
    """The 503 a route answers for ``WriteUnconfirmed``."""
    return HTTPException(503, {
        "code": "comp_write_unconfirmed",
        "message": "The database could not confirm whether this change was saved. Send the same request again: it "
                   "makes the change, or answers that it was made."})


# Every paid plan in the catalog (core/billing_provisioning PLAN_CATALOG); the two
# free plans are not comps.
PERSONAL_TIERS = frozenset({"individual_owner", "private_owner_plus", "service_provider_premium",
                            "trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"})
FACILITY_TIERS = frozenset({"starter_barn", "advanced_barn", "elite_barn", "enterprise", "community_program"})
PAID_TIERS = PERSONAL_TIERS | FACILITY_TIERS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def comp_id(barn_id: str) -> str:
    return f"comp_{barn_id}"


def _refuse(status: int, code: str, message: str) -> None:
    raise HTTPException(status, {"code": code, "message": message})


async def _plan_snapshot(db, tier: str) -> Dict[str, Any]:
    from routes.subscriptions_webhook_handlers import _resolve_plan_for_snapshot
    return (await _resolve_plan_for_snapshot(db, tier)).get("feature_limits") or {}


async def workspace_for(db, *, tier: str, user_id: Optional[str], barn_id: Optional[str]) -> Dict[str, Any]:
    """Where the plan belongs, read only: ``barn_id``, the barn row (None for a
    person's private workspace not created yet), ``person`` and ``owner_user_id``.
    A person's plan needs ``user_id``; a facility plan needs an existing ``barn_id``."""
    from core.billing_access import is_minor_account
    if tier not in PAID_TIERS:
        _refuse(422, "comp_plan_not_paid", "Only a paid plan can be comped.")
    if tier in PERSONAL_TIERS:
        if not user_id or barn_id:
            _refuse(422, "comp_target", "A person's plan is comped to a person: give user_id, not barn_id.")
        person = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        if not person:
            _refuse(404, "comp_target_missing", "User not found.")
        if is_minor_account(person):
            _refuse(422, "comp_target_minor", "A plan is never comped to a minor's account.")
        from routes.subscriptions import _billing_workspace_id
        workspace = _billing_workspace_id(person, tier)  # their private workspace, as checkout bills it
        barn = await db.barns.find_one({"id": workspace}, {"_id": 0})
        return {"barn_id": workspace, "barn": barn, "person": person, "owner_user_id": person["id"]}
    if not barn_id or user_id:
        _refuse(422, "comp_target", "A barn plan is comped to a barn: give barn_id, not user_id.")
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0})
    if not barn:
        _refuse(404, "comp_target_missing", "Barn not found.")
    return {"barn_id": barn_id, "barn": barn, "person": None,
            "owner_user_id": barn.get("owner_user_id") or barn.get("created_by")}


# A Stripe or store subscription in any other status may still bill (paused, unpaid,
# incomplete) and come back without re-pointing the barn, so it blocks a comp too.
TERMINAL_STATUSES = frozenset({"canceled", "cancelled", "incomplete_expired", "expired", "refunded", "revoked"})


async def current_paid_source(db, barn_id: str, barn: Optional[Dict[str, Any]], *, tier: str) -> Optional[Dict[str, Any]]:
    """A plan someone pays for (Stripe or a store) on this workspace that has not
    ended: the one the barn points at, or another row of the workspace's own kind.
    On a facility that is a barn plan; a person's plan left on a facility before #708
    belongs to that person, not to the barn, and does not block the barn's comp."""
    from core.store_subscriptions import MANAGED_PROVIDERS, current_subscription_for_barn, subscription_provider
    pointed = await current_subscription_for_barn(db, barn) if barn else None
    rows = await db.subscriptions.find({"barn_id": barn_id}, {"_id": 0}).to_list(200)
    from core.billing_workspace import _is_personal_row
    # A person's plan always goes on their private workspace (workspace_for); a private
    # workspace made by a store or Stripe webhook may carry no billing_scope, so the
    # shared rule (scope, account type or acct_owner_ id) decides for a named barn.
    personal = tier in PERSONAL_TIERS or barn is None or _is_personal_row({"id": barn_id, **(barn or {})})
    own_kind = [r for r in rows if personal or r.get("plan_tier_code") in FACILITY_TIERS]
    for sub in ([pointed] if pointed else []) + own_kind:
        status = str(sub.get("status") or "").strip().lower()
        if subscription_provider(sub) in MANAGED_PROVIDERS and status not in TERMINAL_STATUSES:
            return sub
    return None


async def held_rows(db, rows):
    """Drop comp rows their workspace no longer points at (a paid plan replaced the
    comp, or it was moved): readers that find plans by ``owner_user_id`` honour a
    comp only while it is the workspace's plan. Other rows pass unchanged."""
    out = []
    for row in rows:
        if row.get("billing_provider") == PROVIDER:
            barn = await db.barns.find_one({"id": row.get("barn_id")}, {"_id": 0, "subscription_id": 1})
            if (barn or {}).get("subscription_id") != row.get("id"):
                continue
        out.append(row)
    return out


def comp_row(*, barn_id: str, owner_user_id: Optional[str], tier: str, snapshot: Dict[str, Any],
             admin: Dict[str, Any], reason: str, now: str) -> Dict[str, Any]:
    return {
        "id": comp_id(barn_id), "barn_id": barn_id, "owner_user_id": owner_user_id,
        "plan_tier_code": tier, "plan_id": tier, "status": "active",
        "billing_provider": PROVIDER, "purchase_platform": "admin",
        "amount_cents": 0, "currency": "usd", "billing_cycle": None,
        "entitlements_snapshot": snapshot,
        "comped_by": admin.get("id"), "comped_by_platform_role": admin.get("platform_role"),
        "comped_at": now, "comp_reason": reason,
        "current_period_start": now, "current_period_end": None, "cancel_at_period_end": False, "trial_end": None,
        # Stripe-only fields stay null (the unique index covers strings only); dunning skips rows without them.
        "stripe_customer_id": None, "stripe_subscription_id": None, "stripe_price_id": None,
        "pending_emails": [], "updated_at": now, "last_event_at": now,
    }


async def apply_grant(db, *, target: Dict[str, Any], row: Dict[str, Any], session=None,
                      expected: Any = _UNREAD) -> bool:
    """In one transaction: create a person's private workspace if missing (as checkout does), write the comp row,
    point the barn at it only if its pointer is still the one read (compare and set), and sync the account projection.
    False when the pointer moved meanwhile (a checkout landed, or the plan moved to the barn its holder created,
    core/barn_plan.py): the transaction is aborted, so nothing of the grant is written, and the caller answers 409.

    ``expected`` is the record under the comp's id as the caller's checks read it (None: there was none). The record
    is read again in the transaction and must be that one, or the grant is refused the same way: a record ended and
    given another plan meanwhile can come back to the same id and the same pointer, which the pointer's compare and
    set alone does not see (the independent review of PR D).

    With ``session`` the grant joins the caller's transaction (the route adds its ``billing_actions`` row to it) and
    raises ``PointerMoved`` instead of answering False, so the caller's transaction is aborted with it. Without one it
    is its own transaction.

    A barn-plan move or another grant in the same instant writes the same row or pointer, so the two conflict and one
    wins whole: a grant answered "refused" has written nothing, and a grant answered done is the plan the account
    holds. (Before one transaction, the grant put the row back by hand after a lost pointer, and could not when the row
    had moved meanwhile: a refused grant changed the comp the barn held. Independent reviews, 15 Nov 2026.)"""
    if session is None:
        try:
            await in_transaction(db, lambda own: _grant_in(db, target, row, own, expected))
        except PointerMoved:
            return False
        return True
    await _grant_in(db, target, row, session, expected)
    return True


async def _grant_in(db, target: Dict[str, Any], row: Dict[str, Any], session, expected: Any = _UNREAD) -> None:
    from core.subscription_records import sync_account_subscription_records
    if expected is not _UNREAD:
        now_stored = await db.subscriptions.find_one({"id": row["id"]}, {"_id": 0}, session=session)
        if now_stored != expected:
            raise PointerMoved(row["id"])
    # The workspace is made inside the transaction (never written to ``target``: a transaction tried again makes it
    # again), so a grant that fails leaves no workspace behind.
    barn = target["barn"]
    if barn is None:
        from routes.subscriptions import _resolve_or_create_barn
        try:
            barn = await _resolve_or_create_barn(db, target["person"], tier=row["plan_tier_code"], session=session)
        except DuplicateKeyError:
            # barns.id is unique (core/tenancy.BARN_ID_INDEX). A workspace created in the same instant usually makes
            # this insert conflict, and the transaction is tried again, where the read finds it. Should the insert meet
            # the row as a duplicate instead, the transaction is aborted: refused (409), never a 500 (the lead's first
            # point on #2101, 7807824714).
            raise PointerMoved(row["id"])
    created_at = row["comped_at"]
    # A comp written over a free period that ended is open-ended, and a free period has its own end: the field goes
    # unless the row being written carries it (core/free_periods.py).
    from core.free_periods import FIELD as FREE_PERIOD_END
    cleared = {"canceled_at": "", "comp_ended_by": "", "comp_end_reason": ""}
    if FREE_PERIOD_END not in row:
        cleared[FREE_PERIOD_END] = ""
    await db.subscriptions.update_one(
        {"id": row["id"]},
        {"$set": {k: v for k, v in row.items() if k != "id"},
         "$setOnInsert": {"created_at": created_at},
         "$unset": cleared},
        upsert=True, session=session,
    )
    # Only over the pointer the caller's checks read: none when the workspace did not exist yet, so a workspace a
    # checkout made and pointed at a paid plan meanwhile is never written over (the second independent review).
    read_pointer = (target["barn"] or {}).get("subscription_id")
    pointed = await db.barns.update_one(
        {"id": barn["id"], "subscription_id": read_pointer},
        {"$set": {"subscription_id": row["id"], "subscription_tier_code": row["plan_tier_code"],
                  "subscription_entitlements": row["entitlements_snapshot"], "subscription_updated_at": created_at}},
        session=session,
    )
    if not pointed.matched_count:
        raise PointerMoved(row["id"])
    await sync_account_subscription_records(db, row, session=session)


async def apply_end(db, *, row: Dict[str, Any], admin: Dict[str, Any], reason: str, now: str,
                    only_if_unchanged: bool = False, session=None) -> Optional[Dict[str, Any]]:
    """Cancel the comp, release the barn's pointer if it still holds it, and sync, in one transaction: the release
    never fails apart from the cancel, so the same request sent again after a failure ends the plan whole rather than
    finding it cancelled with the pointer left (the lead's fourth case). With ``session`` it joins the caller's
    transaction (the route adds its ``billing_actions`` row); without one it is its own.

    With ``only_if_unchanged`` the cancel is written only over the plan that was read, still active under its id (the
    same grant, ``comped_at``, and the same end, or none), and None is answered, with nothing else done, when it is
    not: ended, moved to a new id by core/barn_plan.py, or ended and followed by another plan on the same record (its
    id is the workspace's). A new grant on the same record in the same instant then keeps its plan and its pointer."""
    if session is None:
        return await in_transaction(db, lambda own: _end_in(db, row, admin, reason, now, only_if_unchanged, own))
    return await _end_in(db, row, admin, reason, now, only_if_unchanged, session)


async def _end_in(db, row: Dict[str, Any], admin: Dict[str, Any], reason: str, now: str, only_if_unchanged: bool,
                  session) -> Optional[Dict[str, Any]]:
    from core.subscription_records import sync_account_subscription_records
    from routes.subscriptions_webhook_handlers import _mirror_inactive_subscription_to_barn
    ended = {"status": "canceled", "canceled_at": now, "comp_ended_by": admin.get("id"),
             "comp_end_reason": reason, "updated_at": now, "last_event_at": now}
    # An ended comp is no longer one a barn-plan move left behind.
    from core.barn_plan import LEFT_FIELD
    which = {"id": row["id"], "billing_provider": PROVIDER}
    if only_if_unchanged:
        from core.free_periods import FIELD as FREE_PERIOD_END
        which.update({"status": "active", "comped_at": row.get("comped_at"),
                      FREE_PERIOD_END: row.get(FREE_PERIOD_END)})
    written = await db.subscriptions.update_one(which, {"$set": ended, "$unset": {LEFT_FIELD: ""}}, session=session)
    if only_if_unchanged and written.matched_count != 1:
        return None
    barn = await db.barns.find_one({"id": row.get("barn_id")}, {"_id": 0, "subscription_id": 1}, session=session)
    if (barn or {}).get("subscription_id") == row["id"]:
        # Only a comp that still holds the barn releases it (never another plan's
        # release marker); the mirror resets entitlements and the pointer, compare and set.
        await _mirror_inactive_subscription_to_barn(db, barn_id=row.get("barn_id"), stripe_subscription_id=row["id"],
                                                    session=session)
        await db.barns.update_one({"id": row.get("barn_id"), "subscription_id": None, "last_inactive_subscription_id": row["id"]},
                                  {"$set": {"subscription_tier_code": "free"}}, session=session)
    final = {**row, **ended}
    await sync_account_subscription_records(db, final, session=session)
    return final
