"""Emergency (break-glass) access to one barn's records (FF-42-R006).

Founder decisions, 27 Oct 2026 ("minimal policy now", canon Identity model
V2.0 L507):
- Only the super_admin, after step-up MFA.
- A written reason, one barn, read-only.
- Auto-expiry after 60 minutes.
- The barn owner is notified afterwards, and the use is reviewed and logged
  within 7 days.
Design answers the same day:
- Platform assist's deep reads (a horse's record and ledger, a barn's view)
  need an open grant for that barn; account search and lookups stay for
  support as they are.
- The founder may review their own use; overdue reviews are flagged.
- The barn's owner and managers get an in-app notice with the date, the
  hour and the written reason; it does not name the staff member.

Read-only holds by construction: a grant unlocks only platform assist's GET
views for its barn, and no route writes through a grant. A grant is bound to
the operator and to the privileged session that opened it, so signing out or
a revoked session ends it.

Behind ``IDENTITY_FEATURES=break_glass``. While it is off, the grant routes
are 404 and platform assist works exactly as before.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "break_glass"
COLLECTION = "break_glass_grants"
OPERATOR_ROLE = "super_admin"
GRANT_MINUTES = 60
REVIEW_DAYS = 7
NOTICE_LEASE_MINUTES = 5
# A grant still waiting for its audit row after this long was abandoned (crash).
PENDING_ABANDON_MINUTES = 2
MANAGEMENT_ROLES = ("admin", "barn_owner", "barn_manager")

PENDING = "pending_audit"
OPEN = "open"
CLOSED = "closed"
REVIEW_PENDING = "pending"
REVIEW_DONE = "reviewed"
REVIEW_NOT_REQUIRED = "not_required"
logger = logging.getLogger(__name__)
# Databases whose indexes exist, by (client, name). One flag for the whole
# process let a sweep on one database mark another as indexed: that database
# then never got bg_one_open_per_operator, and a second open grant succeeded.
_indexed: set = set()


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat()


def _session_id(user: Dict[str, Any]) -> Optional[str]:
    return ((user or {}).get("_privileged_session") or {}).get("sid")


def view(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return None if row is None else {k: v for k, v in row.items() if k not in ("_id", "sid", "open_key")}


def _db_key(db) -> tuple:
    return (id(getattr(db, "client", None)), getattr(db, "name", None))


async def ensure_indexes(db) -> None:
    key = _db_key(db)
    if key in _indexed:
        return
    await db[COLLECTION].create_index("id", unique=True, name="bg_id_unique")
    await db[COLLECTION].create_index("open_key", unique=True, sparse=True, name="bg_one_open_per_operator")
    await db[COLLECTION].create_index([("status", 1), ("expires_at", 1)], name="bg_status_expiry")
    await db[COLLECTION].create_index([("review_status", 1), ("review_due_at", 1)], name="bg_review_due")
    _indexed.add(key)


async def open_grant(db, user: Dict[str, Any], *, barn_id: str, reason: str) -> Dict[str, Any]:
    """Create one grant for one barn, not yet usable. One open grant per
    operator at a time. The route activates it only after the required audit
    row is acknowledged, so a grant that was never audited is never usable."""
    if not _session_id(user):
        raise HTTPException(403, "Emergency access needs a privileged session.")
    await ensure_indexes(db)
    await close_expired(db)
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "id": 1, "name": 1})
    if not barn:
        raise HTTPException(404, "Barn not found")
    now = now_utc()
    row = {
        "id": f"bgg_{uuid.uuid4().hex[:16]}", "operator_user_id": user["id"], "sid": _session_id(user),
        "open_key": user["id"], "barn_id": barn_id, "barn_name": barn.get("name"), "reason": reason,
        "status": PENDING, "opened_at": iso(now), "expires_at": iso(now + timedelta(minutes=GRANT_MINUTES)),
        "closed_at": None, "closed_reason": None, "owner_notified_at": None, "notice_claimed_at": None,
        "notice_recipient_count": 0,
        "review_status": REVIEW_PENDING, "review_due_at": iso(now + timedelta(days=REVIEW_DAYS)),
        "reviewed_by": None, "reviewed_at": None, "review_summary": None, "reads": 0,
    }
    # The unique index settles two opens at the same moment; this answers the
    # ordinary case plainly even where the index could not be built.
    if await db[COLLECTION].find_one({"open_key": user["id"]}, {"_id": 1}):
        raise HTTPException(409, "You already have an open emergency access grant. Close it first.")
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, "You already have an open emergency access grant. Close it first.") from None
    return view(row)


async def activate_grant(db, grant_id: str) -> Dict[str, Any]:
    result = await db[COLLECTION].update_one({"id": grant_id, "status": PENDING}, {"$set": {"status": OPEN}})
    if result.modified_count != 1:
        raise HTTPException(409, "This emergency access grant could not be opened. Try again.")
    return view(await db[COLLECTION].find_one({"id": grant_id}, {"_id": 0}))


async def abandon_pending(db, grant_id: str, *, reason: str = "open_not_audited") -> bool:
    """Close a grant that never became usable. Nothing was read through it, so
    the barn is not told and no review is due; it stays listed."""
    now = iso(now_utc())
    result = await db[COLLECTION].update_one(
        {"id": grant_id, "status": PENDING},
        {"$set": {"status": CLOSED, "closed_at": now, "closed_reason": reason, "owner_notified_at": now,
                  "notice_skipped": "never_active", "review_status": REVIEW_NOT_REQUIRED},
         "$unset": {"open_key": ""}})
    return result.modified_count == 1


async def active_grant_for(db, user: Dict[str, Any], barn_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The caller's open, unexpired grant for this barn on this session, or None."""
    if not barn_id or (user or {}).get("platform_role") != OPERATOR_ROLE:
        return None
    row = await db[COLLECTION].find_one(
        {"operator_user_id": user.get("id"), "barn_id": barn_id, "status": OPEN,
         "expires_at": {"$gt": iso(now_utc())}}, {"_id": 0})
    if not row or not row.get("sid") or row.get("sid") != _session_id(user):
        return None
    return row


async def require_grant(db, user: Dict[str, Any], barn_id: Optional[str]) -> Dict[str, Any]:
    row = await active_grant_for(db, user, barn_id)
    if row is None:
        raise HTTPException(403, {"code": "break_glass_required",
                                  "message": "This barn's records need an open emergency access grant for this barn."})
    await db[COLLECTION].update_one({"id": row["id"]}, {"$inc": {"reads": 1}})
    return row


async def _barn_management_ids(db, barn_id: str) -> List[str]:
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    ids = set()
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "owner_user_id": 1})
    if (barn or {}).get("owner_user_id"):
        ids.add(barn["owner_user_id"])
    for row in await db.users.find({"barn_id": barn_id, "role": {"$in": list(MANAGEMENT_ROLES)}},
                                   {"_id": 0, "id": 1}).to_list(50):
        ids.add(row["id"])
    for row in await db.account_memberships.find(
            {"barn_id": barn_id, "membership_status": "active", "role": {"$in": list(MANAGEMENT_ROLES)}},
            {"_id": 0, "user_id": 1}).to_list(50):
        if row.get("user_id"):
            ids.add(row["user_id"])
    people = await db.users.find({"id": {"$in": sorted(ids)}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(ids) or 1)
    return sorted(p["id"] for p in people if principal_is_current(p))


async def _store_notice(db, grant_id: str, uid: str, summary: str, now: str) -> None:
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.update_one(db, 
        {"event_id": grant_id, "event_type": "break_glass_used", "user_id": uid},
        {"$setOnInsert": {
            "id": str(uuid.uuid4()), "user_id": uid, "event_id": grant_id, "event_type": "break_glass_used",
            "category": "break_glass", "title": "Emergency access to your barn's records", "summary": summary,
            "task_id": None, "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now,
        }}, upsert=True)


async def _notify_barn(db, row: Dict[str, Any]) -> int:
    """Tell the barn's owner and managers, once, after the grant closes.

    Each notice is an upsert keyed on (grant, recipient), and the grant is
    marked notified only after every notice is stored, so a failure part way
    leaves the grant for the next pass and a retry never sends twice. A short
    claim keeps two passes from sending at once; a crashed pass's claim lapses
    after NOTICE_LEASE_MINUTES."""
    now_dt = now_utc()
    stale = iso(now_dt - timedelta(minutes=NOTICE_LEASE_MINUTES))
    claimed = await db[COLLECTION].update_one(
        {"id": row["id"], "owner_notified_at": None,
         "$or": [{"notice_claimed_at": None}, {"notice_claimed_at": {"$lte": stale}}]},
        {"$set": {"notice_claimed_at": iso(now_dt)}})
    if claimed.modified_count != 1:
        return 0
    try:
        recipients = await _barn_management_ids(db, row["barn_id"])
        opened = (row.get("opened_at") or "")[:16].replace("T", " ")
        summary = (f"EquineSync support opened emergency access to {row.get('barn_name') or 'your barn'}'s records "
                   f"on {opened} UTC for up to one hour, read-only. Reason given: {row.get('reason')}")
        now = iso(now_utc())
        for uid in recipients:
            await _store_notice(db, row["id"], uid, summary, now)
    except Exception:
        # Release the claim so the next pass retries straight away.
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {"notice_claimed_at": None}})
        raise
    # No current owner or manager is recorded on the grant, so the review sees it.
    await db[COLLECTION].update_one(
        {"id": row["id"], "owner_notified_at": None},
        {"$set": {"owner_notified_at": iso(now_utc()), "notice_recipient_count": len(recipients),
                  "notice_gap": not recipients}})
    return len(recipients)


async def close_grant(db, row: Dict[str, Any], *, reason: str, notify: bool = True) -> Optional[Dict[str, Any]]:
    result = await db[COLLECTION].update_one(
        {"id": row["id"], "status": OPEN},
        {"$set": {"status": CLOSED, "closed_at": iso(now_utc()), "closed_reason": reason}, "$unset": {"open_key": ""}})
    if result.modified_count != 1:
        return None
    fresh = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    if notify:
        try:
            await _notify_barn(db, fresh)
        except Exception:
            # The grant is closed either way; the notice is retried by the next sweep.
            logger.exception("Break-glass notice for grant %s failed; it will be retried", row["id"])
    return view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))


class NoticeFailures(RuntimeError):
    """One or more barn notices failed this pass; each is retried on the next."""


async def _close_expired(db) -> tuple:
    closed, failures = 0, []
    stale = iso(now_utc() - timedelta(minutes=PENDING_ABANDON_MINUTES))
    for row in await db[COLLECTION].find({"status": PENDING, "opened_at": {"$lte": stale}},
                                         {"_id": 0, "id": 1}).to_list(200):
        await abandon_pending(db, row["id"], reason="abandoned_before_audit")
    for row in await db[COLLECTION].find({"status": OPEN, "expires_at": {"$lte": iso(now_utc())}},
                                         {"_id": 0}).to_list(200):
        if await close_grant(db, row, reason="expired"):
            closed += 1
    # A notice that failed after its grant closed is sent on the next pass; one
    # grant's failure does not hold up the others.
    for row in await db[COLLECTION].find({"status": CLOSED, "owner_notified_at": None}, {"_id": 0}).to_list(200):
        try:
            await _notify_barn(db, row)
        except Exception:
            logger.exception("Break-glass notice for grant %s failed; it will be retried", row["id"])
            failures.append(row["id"])
    return closed, failures


async def close_expired(db) -> int:
    """For the routes: close what is due; notice failures wait for the sweep."""
    closed, _failures = await _close_expired(db)
    return closed


async def record_review(db, row: Dict[str, Any], user: Dict[str, Any], *, summary: str) -> Dict[str, Any]:
    if row.get("status") != CLOSED:
        raise HTTPException(409, "Close the grant before reviewing it.")
    result = await db[COLLECTION].update_one(
        {"id": row["id"], "review_status": REVIEW_PENDING},
        {"$set": {"review_status": REVIEW_DONE, "reviewed_by": user["id"], "reviewed_at": iso(now_utc()),
                  "review_summary": summary}})
    if result.modified_count != 1:
        raise HTTPException(409, "This grant has already been reviewed.")
    return view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))


async def flag_overdue_reviews(db) -> int:
    """Remind super_admins once about each review that is past its 7 days."""
    flagged = 0
    for row in await db[COLLECTION].find(
            {"review_status": REVIEW_PENDING, "review_due_at": {"$lte": iso(now_utc())}, "overdue_flagged_at": None},
            {"_id": 0}).to_list(200):
        claimed = await db[COLLECTION].update_one({"id": row["id"], "overdue_flagged_at": None},
                                                  {"$set": {"overdue_flagged_at": iso(now_utc())}})
        if claimed.modified_count != 1:
            continue
        now = iso(now_utc())
        for admin in await db.users.find({"platform_role": OPERATOR_ROLE}, {"_id": 0, "id": 1}).to_list(10):
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()), "user_id": admin["id"], "event_id": row["id"],
                "event_type": "break_glass_review_overdue", "category": "break_glass",
                "title": "An emergency access review is overdue",
                "summary": f"Review the emergency access to {row.get('barn_name') or row['barn_id']} opened on "
                           f"{(row.get('opened_at') or '')[:10]}.",
                "task_id": None, "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now,
            })
        flagged += 1
    return flagged


async def sweep(db) -> Dict[str, int]:
    counts = {"closed": 0, "overdue": 0}
    if not enabled():
        return counts
    await ensure_indexes(db)
    counts["closed"], failures = await _close_expired(db)
    counts["overdue"] = await flag_overdue_reviews(db)
    if failures:
        # Raised after the whole pass so the job shows as failed on readiness.
        raise NoticeFailures(f"{len(failures)} barn notice(s) failed: {', '.join(failures)}")
    return counts


HORSE_SUMMARY_FIELDS = ("id", "name", "barn_id", "status")
INVOICE_SUMMARY_FIELDS = ("id", "barn_id", "status", "created_at", "due_date")


def limit_account_view(view_: Dict[str, Any]) -> Dict[str, Any]:
    """While the switch is on, an account lookup names the account's horses and
    invoices but does not carry their records: those are deep reads of a barn
    and need a grant through the horse or barn view."""
    def pick(rows, fields):
        return [{k: r.get(k) for k in fields if k in r} for r in rows or []]
    horses = view_.get("horses") or {}
    return {**view_,
            "horses": {"owned": pick(horses.get("owned"), HORSE_SUMMARY_FIELDS),
                       "followed": pick(horses.get("followed"), HORSE_SUMMARY_FIELDS)},
            "invoices": pick(view_.get("invoices"), INVOICE_SUMMARY_FIELDS),
            "break_glass_limited": True}
