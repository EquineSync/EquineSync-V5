"""G1 WS-E safeguarding (HLF-115 protected reporting and guardian-notice
exceptions; HLF-116 emergency veterinary authorization limits).

A protected report is a concern about an adult (a guardian, a member of
staff, a provider, anyone) raised by anyone in the barn. It is read only by
the barn's safeguarding leads (admins and barn managers) who are not its
subject; it is never copied to a guardian; and while it is open and names a
student, that guardian is not copied on the platform's messages to the
student (the guardian-notice exception), so a report about a guardian does
not reach the guardian through the child's inbox. Founder C48 ("Only if
cleared", 2 Nov 2026): a report closed unsubstantiated or withdrawn lets the
guardian back in; one closed substantiated or referred externally keeps them
withheld until a safeguarding lead restores them.

An emergency veterinary authorization is the owner's standing instruction
for their horse: whether the barn may call the vet and authorize treatment
without reaching them first, up to what amount, and under what conditions.
Staff read it on the incident; only the owner writes it.
"""
from __future__ import annotations
from core.access_editor_commands import update_one as access_update, final_insert, notify_final, CURRENT

import math
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

from core.community_help import notify_users
from core import emergency_vet_record
from core import emergency_vet_lists as vet_lists
from core import emergency_procedures as procedures

REPORTS_COLLECTION = "safeguarding_reports"
LEAD_ROLES = {"admin", "barn_manager"}
REPORT_OPEN, REPORT_CLOSED = "open", "closed"
CLOSE_OUTCOMES = ("substantiated", "unsubstantiated", "referred_externally", "withdrawn")
# C48: these closes keep the guardian withheld until a lead restores them.
WITHHOLDING_CLOSE_OUTCOMES = ("substantiated", "referred_externally")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def is_lead(user: Dict[str, Any]) -> bool:
    return (user.get("role") or "").strip().lower() in LEAD_ROLES


def withholds_guardian(row: Dict[str, Any], *, current_guardian: bool = False) -> bool:
    """Whether this report keeps its subject off the named student's notices
    now: open, or closed substantiated or referred externally and not yet
    restored by a lead (C48)."""
    if not (row.get("guardian_notice_exception") or current_guardian) or not row.get("about_user_id"):
        return False
    if row.get("status") == REPORT_OPEN:
        return True
    return row.get("outcome") in WITHHOLDING_CLOSE_OUTCOMES and not row.get("guardian_restored_at")


def safe_report(row: Dict[str, Any], *, for_reporter: bool = False, current_guardian: bool = False) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "barn_id", "status", "created_at", "about_user_id", "about_description", "about_role",
                                  "student_profile_id", "guardian_notice_exception", "closed_at", "outcome", "close_note",
                                  "closed_by_name", "evidence_urls", "details")}
    if not for_reporter:
        # Leads only: the reporter may be the minor or the other parent, and never
        # learns whether or when a lead lets the guardian back in (C48).
        withheld = withholds_guardian(row, current_guardian=current_guardian)
        out["guardian_withheld"] = withheld
        out["guardian_notice_scope"] = ("all" if row.get("guardian_notice_exception") else "rider_link") if withheld else "none"
        out["guardian_restored_at"] = row.get("guardian_restored_at")
    out["reported_by_name"] = row.get("reported_by_name") if not row.get("anonymous") else None
    out["reported_by_user_id"] = row.get("reported_by_user_id") if (for_reporter or not row.get("anonymous")) else None
    out["anonymous"] = bool(row.get("anonymous"))
    return out


async def leads_for(db, barn_id: str, *, excluding: Optional[Set[str]] = None) -> List[str]:
    rows = await db.users.find({"barn_id": barn_id, "role": {"$in": sorted(LEAD_ROLES)}}, {"_id": 0, "id": 1}).to_list(200)
    return [r["id"] for r in rows if r.get("id") and r["id"] not in (excluding or set())]


async def advance_admission_fence(db, barn_id: str, student_id: str, *, session) -> None:
    """Reports and account admissions must contend on a row outside staff reads and billing guard tokens."""
    if not session.in_transaction:
        raise RuntimeError("A student admission fence requires its owning transaction")
    key = {"barn_id": barn_id, "student_profile_id": student_id}
    await db.student_guardian_admission_fences.update_one(
        {"_id": key}, {"$inc": {"revision": 1}}, upsert=True, session=session)


async def fence_rider_notice_pair(db, barn_id, student_id, guardian_id, *, session):
    """Order rider notices with initially unflagged reports without changing the admission or profile revision."""
    if not session.in_transaction:
        raise RuntimeError("A rider notice fence requires its owning transaction")
    key = {"barn_id": barn_id, "student_profile_id": student_id, "guardian_user_id": guardian_id}
    await db.rider_guardian_notice_fences.update_one({"_id": key}, {"$inc": {"revision": 1}}, upsert=True, session=session)


def _pair(row):
    return row.get("student_profile_id"), row.get("about_user_id")


async def _later_guardians(db, barn_id, reports):
    """Verified recipients for unflagged cases in the lead's view. The filing-time fact stays unchanged."""
    from core.account_memberships import principal_is_current
    from core.care_item_instructions import guardian_stands_for_minor
    from core.rider_access import is_live_record

    pairs = {_pair(r) for r in reports if not r.get("guardian_notice_exception") and all(_pair(r))
             and r.get("status") in (REPORT_OPEN, REPORT_CLOSED) and withholds_guardian(r, current_guardian=True)}
    if not pairs:
        return set()
    # A batch of unrelated reports normally has no current matching links.
    links = db.guardian_links.find({"status": "active", "$or": [
        {"student_profile_id": sid, "guardian_user_id": uid} for sid, uid in sorted(pairs)
    ]}, {"_id": 0, "student_profile_id": 1, "guardian_user_id": 1})
    candidates = {(link["student_profile_id"], link["guardian_user_id"]) async for link in links}
    current = set()
    for sid, uid in sorted(candidates):
        profiles = await db.student_profiles.find({"id": sid}).to_list(2)
        if (len(profiles) == 1 and profiles[0].get("barn_id") == barn_id and is_live_record(profiles[0])
                and await guardian_stands_for_minor(db, uid, {"student_profile_id": sid})
                and principal_is_current(await db.users.find_one({"id": uid}))):
            current.add((sid, uid))
    return current


async def create_report(db, user: Dict[str, Any], *, details: str, about_user_id: Optional[str], about_description: Optional[str],
                        student_profile_id: Optional[str], anonymous: bool, evidence_urls: List[str]) -> Dict[str, Any]:
    details = (details or "").strip()
    if len(details) < 10:
        raise HTTPException(422, "Describe the concern in a sentence or more")
    barn_id = user.get("barn_id")
    about = None
    if about_user_id:
        about = await db.users.find_one({"id": about_user_id}, {"_id": 0, "id": 1, "role": 1, "barn_id": 1})
        if not about or about.get("barn_id") != barn_id:
            raise HTTPException(404, "That person was not found in this barn")
        if about_user_id == user.get("id"):
            raise HTTPException(422, "A protected report is about someone else")
    student = None
    if student_profile_id:
        student = await db.student_profiles.find_one({"id": student_profile_id, "barn_id": barn_id}, {"_id": 0, "id": 1})
        if not student:
            raise HTTPException(404, "Student not found")
    row = {
        "id": new_id("sgr"), "barn_id": barn_id, "status": REPORT_OPEN,
        "details": details[:5000], "evidence_urls": [u for u in (evidence_urls or []) if isinstance(u, str) and u.startswith(("http://", "https://"))][:10],
        "about_user_id": about_user_id, "about_role": (about or {}).get("role"), "about_description": (about_description or "").strip()[:300] or None,
        "student_profile_id": student_profile_id,
        # the exception applies when the subject is a guardian of the named student
        "guardian_notice_exception": False,
        "reported_by_user_id": user.get("id"), "reported_by_name": user.get("full_name") or user.get("email"), "reported_by_role": user.get("role"),
        "anonymous": bool(anonymous), "created_at": _now_iso(), "closed_at": None,
    }
    told = await leads_for(db, barn_id, excluding={about_user_id, user.get("id")} - {None})
    async def insert_report(session=None):
        report = dict(row)
        if session is not None:
            link = await db.guardian_links.find_one(
                {"student_profile_id": student_profile_id, "guardian_user_id": about_user_id, "status": "active"},
                {"_id": 1}, session=session)
            if link:
                current = await db.student_profiles.find_one(
                    {"id": student_profile_id, "barn_id": barn_id}, {"_id": 1}, session=session)
                if not current:
                    raise HTTPException(404, "Student not found")
                await advance_admission_fence(db, barn_id, student_profile_id, session=session)
                report["guardian_notice_exception"] = True
            else:
                await fence_rider_notice_pair(db, barn_id, student_profile_id, about_user_id, session=session)
        if told:
            options = {"session": session} if session is not None else {}
            await db[REPORTS_COLLECTION].insert_one(dict(report), **options)
        else:
            await final_insert(db, REPORTS_COLLECTION, report, session=session)
        return report

    if about_user_id and student_profile_id:
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern

        try:
            async with await db.client.start_session() as session:
                row = await session.with_transaction(insert_report, read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except PyMongoError:
            raise HTTPException(503, "The report could not be confirmed. Check with a safeguarding lead.") from None
    else:
        row = await insert_report()

    if told:
        await notify_final(db, told, result=row, event_type="safeguarding.report_opened",
                           title="A protected safeguarding report was opened",
                           summary="Open Incident Reports to read it. It is visible to safeguarding leads only.",
                           resource_id=row["id"], now=datetime.now(timezone.utc), category="community_help")
    return row


async def list_reports(db, user: Dict[str, Any], *, include_closed: bool = False) -> Dict[str, Any]:
    barn_id = user.get("barn_id")
    q: Dict[str, Any] = {"barn_id": barn_id}
    if not include_closed:
        q["status"] = REPORT_OPEN
    rows = await db[REPORTS_COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).to_list(500)
    uid = user.get("id")
    mine = [safe_report(r, for_reporter=True) for r in rows if r.get("reported_by_user_id") == uid]
    lead_rows, withholding = [], []
    if is_lead(user):
        # a lead never reads a report about themselves
        # A lead's own report reads as its reporter's view, here as everywhere (lead review).
        visible = [r for r in rows if r.get("about_user_id") != uid]
        later = await _later_guardians(db, barn_id, [r for r in visible if r.get("reported_by_user_id") != uid])
        lead_rows = [safe_report(r, for_reporter=r.get("reported_by_user_id") == uid, current_guardian=_pair(r) in later)
                     for r in visible]
        # Apply the display bound after checking the relationship. Unrelated reports must not crowd out a real hold.
        cursor = db[REPORTS_COLLECTION].find(
            {"barn_id": barn_id, "status": REPORT_CLOSED, "outcome": {"$in": list(WITHHOLDING_CLOSE_OUTCOMES)},
             "guardian_restored_at": None, "about_user_id": {"$nin": [None, uid]}, "reported_by_user_id": {"$ne": uid}},
            {"_id": 0}).sort("closed_at", -1)
        held = []
        while len(held) < 200 and (batch := await cursor.to_list(200)):
            current = await _later_guardians(db, barn_id, batch)
            held.extend(r for r in batch if withholds_guardian(r, current_guardian=_pair(r) in current))
        held = held[:200]
        # A lead restoring sees who and for whom, not only the reporter's free text.
        names = {u["id"]: u.get("full_name") or "" for u in await db.users.find(
            {"id": {"$in": sorted({r["about_user_id"] for r in held})}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(held) or 1)}
        students = {s["id"]: s.get("full_name") or "" for s in await db.student_profiles.find(
            {"id": {"$in": sorted({r["student_profile_id"] for r in held if r.get("student_profile_id")})}, "barn_id": barn_id},
            {"_id": 0, "id": 1, "full_name": 1}).to_list(len(held) or 1)}
        withholding = [{**safe_report(r, current_guardian=True), "guardian_name": names.get(r["about_user_id"]) or "A guardian",
                        "student_name": students.get(r.get("student_profile_id")) or "the student"} for r in held]
    return {"is_lead": is_lead(user), "reports": lead_rows, "mine": mine, "withholding": withholding}


async def sweep_decision_effects(db, limit=25):
    """One bounded pass over effects of committed decisions, including ordinary direct writes."""
    from core.safeguarding_decision_effects import sweep
    return await sweep(db, limit)


async def _apply_report_decision(db, user, report_id, action, decide):
    """Commit the lead's decision together with the exact, privacy-safe editor recovery proof."""
    from bson import ObjectId
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    from core.student_contact_authority import Store

    if not is_lead(user):
        raise HTTPException(403, "Safeguarding leads only")
    from core import safeguarding_decision_effects as effects

    barn_id = user.get("barn_id")
    decision_id = str(uuid.uuid4())
    audit_id = ObjectId()

    async def apply(session):
        store = Store(db, session)
        row = await store[REPORTS_COLLECTION].find_one({"id": report_id, "barn_id": barn_id})
        if not row or row.get("about_user_id") == user.get("id"):
            raise HTTPException(404, "Report not found")
        if row.get("reported_by_user_id") == user.get("id"):
            refusal = "close their own report" if action == "close" else "restore the guardian"
            raise HTTPException(409, f"The reporter cannot {refusal}; another lead must")
        fields, result = await decide(store, row)
        if withholds_guardian(row) and not withholds_guardian({**row, **fields}) and row.get("student_profile_id"):
            # Serialize clearing an at-filing hold with the same student fence used to establish it.
            await advance_admission_fence(db, barn_id, row["student_profile_id"], session=session)
        written = await access_update(db, REPORTS_COLLECTION, {"_id": row["_id"]}, {"$set": fields},
                                      final_result=result, session=session)
        if written.matched_count != 1:
            raise HTTPException(409, "This report changed. Review the current report.")
        await effects.record(store, decision_id, audit_id, action, row, fields, user)
        return result

    try:
        async with await db.client.start_session() as session:
            result = await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                    write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, "The report action could not be confirmed. Check the current report.") from None
    await effects.deliver_decision(db, decision_id)
    return result


async def close_report(db, user: Dict[str, Any], report_id: str, *, outcome: str, note: str) -> Dict[str, Any]:
    async def close(store, row):
        if row.get("status") != REPORT_OPEN:
            raise HTTPException(409, "Report is already closed")
        if outcome not in CLOSE_OUTCOMES:
            raise HTTPException(422, f"outcome must be one of: {', '.join(CLOSE_OUTCOMES)}")
        if not (note or "").strip():
            raise HTTPException(422, "A closing note is required")
        fields = {"status": REPORT_CLOSED, "closed_at": _now_iso(), "closed_by_user_id": user.get("id"),
                  "closed_by_name": user.get("full_name"), "outcome": outcome, "close_note": note.strip()[:2000]}
        closed = {**row, **fields}
        current = await _later_guardians(store, row["barn_id"], [closed])
        return fields, safe_report(closed, current_guardian=_pair(closed) in current)

    return await _apply_report_decision(db, user, report_id, "close", close)


async def _remaining_notice_scope(store, row):
    sid, uid = _pair(row)
    # At-filing holds have always been keyed by student and guardian, including
    # legacy rows without barn_id. Only later-appointment cases require this barn.
    others = await store[REPORTS_COLLECTION].find({
        "id": {"$ne": row["id"]}, "student_profile_id": sid, "about_user_id": uid,
        "$and": [_active_case_filter(), {"$or": [{"guardian_notice_exception": True}, {"barn_id": row["barn_id"]}]}],
    }, {"_id": 0, "id": 1, "student_profile_id": 1, "about_user_id": 1, "status": 1, "outcome": 1,
        "guardian_notice_exception": 1, "guardian_restored_at": 1}).to_list(None)
    if any(other.get("guardian_notice_exception") is True for other in others):
        return "all"
    if (sid, uid) in await _later_guardians(store, row["barn_id"], others):
        return "rider_link"
    return "none"


async def restore_guardian_notices(db, user: Dict[str, Any], report_id: str) -> Dict[str, Any]:
    """A lead restores this closed case only. Every other applicable case still controls its own scope."""
    async def restore(store, row):
        current = await _later_guardians(store, row["barn_id"], [row])
        if row.get("status") != REPORT_CLOSED or not withholds_guardian(row, current_guardian=_pair(row) in current):
            raise HTTPException(409, "This report does not keep a guardian off the student's notices")
        fields = {"guardian_restored_at": _now_iso(), "guardian_restored_by_user_id": user.get("id")}
        out = safe_report({**row, **fields})
        scope = await _remaining_notice_scope(store, row)
        out.update(guardian_notice_scope=scope, guardian_withheld=scope != "none")
        return fields, out

    return await _apply_report_decision(db, user, report_id, "restore", restore)


def _active_case_filter():
    return {"$or": [{"status": REPORT_OPEN}, {"status": REPORT_CLOSED,
                    "outcome": {"$in": list(WITHHOLDING_CLOSE_OUTCOMES)}, "guardian_restored_at": None}]}


def _withholding_filter(student_profile_id: str) -> Dict[str, Any]:
    return {"student_profile_id": student_profile_id, "guardian_notice_exception": True,
            "about_user_id": {"$ne": None}, **_active_case_filter()}


async def later_rider_notice_holds(store, barn_id, student_id, eligible):
    """Only the rider notice uses the established, currently eligible recipient set for a later appointment."""
    if not eligible:
        return set()
    for uid in sorted(eligible):
        await fence_rider_notice_pair(store.db, barn_id, student_id, uid, session=store.session)
    rows = store[REPORTS_COLLECTION].find(
        {"barn_id": barn_id, "student_profile_id": student_id, "about_user_id": {"$in": sorted(eligible)},
         "guardian_notice_exception": {"$ne": True}, **_active_case_filter()}, {"_id": 0, "about_user_id": 1})
    return {row["about_user_id"] async for row in rows}


async def notice_cases(db, student_profile_id: Optional[str]):
    """One read for a student's notices (C48, lead ruling): (the guardians withheld now, {guardian: case id}).
    A case is every report about the same guardian for the same student; its id is the oldest report's id, chosen
    from this same read, so an audit row about a case guardian always has a case to be filed under."""
    if not student_profile_id:
        return set(), {}
    rows = await db[REPORTS_COLLECTION].find(
        {"student_profile_id": student_profile_id, "guardian_notice_exception": True, "about_user_id": {"$ne": None}},
        {"_id": 0, "id": 1, "about_user_id": 1, "created_at": 1, "status": 1, "outcome": 1, "guardian_restored_at": 1,
         "guardian_notice_exception": 1}).sort([("created_at", 1), ("id", 1)]).to_list(None)
    cases: Dict[str, str] = {}
    withheld: Set[str] = set()
    for row in rows:
        cases.setdefault(row["about_user_id"], row["id"])
        if withholds_guardian(row):
            withheld.add(row["about_user_id"])
    return withheld, cases


async def case_report_ids_for_party(db, user_id: Optional[str], barn_id: Optional[str] = None) -> List[str]:
    """Every report id in a case this person is party to (the subject or the reporter of any report about the same
    guardian for the same student): the safeguarding.* audit rows filed under them are not served to this person
    (/audit-logs, the admin portal's audit pages). Two queries: the person's own reports (on the about_user_id and
    reported_by_user_id indexes, barn-scoped or not), then every report of those cases (on (student_profile_id,
    status))."""
    if not user_id:
        return []
    scope = {"barn_id": barn_id} if barn_id else {}
    mine = await db[REPORTS_COLLECTION].find({**scope, "$or": [{"about_user_id": user_id}, {"reported_by_user_id": user_id}]},
                                             {"_id": 0, "id": 1, "student_profile_id": 1, "about_user_id": 1}).to_list(None)
    ids = {r["id"] for r in mine if r.get("id")}
    pairs = {(r.get("student_profile_id"), r.get("about_user_id")) for r in mine if r.get("about_user_id") and r.get("student_profile_id")}
    if pairs:
        ids |= {r["id"] for r in await db[REPORTS_COLLECTION].find(
            {**scope, "$or": [{"student_profile_id": s, "about_user_id": g} for s, g in sorted(pairs)]},
            {"_id": 0, "id": 1}).to_list(None) if r.get("id")}
    return sorted(ids)


def case_rows_hidden(report_ids: List[str]) -> Dict[str, Any]:
    """The Mongo clause that leaves out safeguarding.* audit rows filed under these reports."""
    return {"$nor": [{"action": {"$regex": r"^safeguarding\."}, "resource_id": {"$in": list(report_ids)}}]}


async def record_case_row(db, action: str, case_id: str, barn_id: Optional[str], metadata: Dict[str, Any]) -> None:
    """A case's notice audit row: a system row (no actor, no request) under the case id, with counts only."""
    from core import audit
    await audit.record(action=action, user=None, request=None, barn_id=barn_id, resource_type="safeguarding_report",
                       resource_id=case_id, outcome="success", metadata=metadata, _db=db)


async def guardian_notice_exceptions(db, student_profile_id: Optional[str]) -> Set[str]:
    """Guardians who must not be copied on messages to this student: the
    subjects of protected reports naming the student that are open, or were
    closed substantiated or referred externally and not restored by a lead
    (C48)."""
    if not student_profile_id:
        return set()
    rows = await db[REPORTS_COLLECTION].find(
        _withholding_filter(student_profile_id),
        {"_id": 0, "about_user_id": 1},
    ).to_list(None)   # no cap: closed withholding reports stay until restored (C48), and a cap would fail open
    return {r["about_user_id"] for r in rows if r.get("about_user_id")}


async def guardian_notice_exception_periods(db, student_profile_id: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """Every period in which a protected report withheld a guardian from notices about this student, whether it still
    does or not (FF-30-R009: a signature made while withheld isn't consent, the lead on #2117). A report's exception
    is set when it is made, in the same write as its ``created_at``, and never later, so each report with it withheld
    its subject from ``created_at`` until:

    * ``closed_at``, for a report closed with an outcome that lets the guardian back in (unsubstantiated, withdrawn);
    * ``guardian_restored_at``, for one closed substantiated or referred externally that a lead restored;
    * no end, while it is open, or closed substantiated or referred externally and not restored.

    {guardian: [{"start", "end", "ended"}]}. A start, or an end that ``ended`` says there is, of None isn't known; a
    report whose state isn't one of these has an end that isn't known. Read every report, closed and restored ones
    too: no cap, as guardian_notice_exceptions reads. A failed read raises."""
    if not student_profile_id:
        return {}
    rows = await db[REPORTS_COLLECTION].find(
        {"student_profile_id": student_profile_id, "guardian_notice_exception": True, "about_user_id": {"$ne": None}},
        {"_id": 0, "about_user_id": 1, "created_at": 1, "status": 1, "outcome": 1, "closed_at": 1,
         "guardian_restored_at": 1}).to_list(None)
    periods: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        if row.get("status") == REPORT_OPEN:
            end, ended = None, False
        elif row.get("status") == REPORT_CLOSED and row.get("outcome") in WITHHOLDING_CLOSE_OUTCOMES:
            end = row.get("guardian_restored_at") or None
            ended = end is not None
        elif row.get("status") == REPORT_CLOSED:
            end, ended = row.get("closed_at") or None, True   # it let them back in as it closed
        else:
            end, ended = None, True   # not known when, or whether, it stopped withholding
        if row.get("about_user_id"):
            periods.setdefault(row["about_user_id"], []).append(
                {"start": row.get("created_at") or None, "end": end, "ended": ended})
    return periods


# ---- HLF-116 emergency veterinary authorization ----

AUTHORIZATION_FIELDS = ("authorized", "max_amount", "currency", "call_owner_first", "conditions", "preferred_vet", "preferred_vet_phone", "notes")


# FF-10-R008 (emergency authority, slice 1): the authorization says who set it and in what capacity (the owner, or a
# minor owner's verified guardian). The ownership boundary applies with either setting of the provenance switch.
EMERGENCY_AUTHORITY_ENV = "CARE_EMERGENCY_AUTHORITY_ENABLED"
SET_AS = ("owner", "guardian")


def emergency_authority_enabled() -> bool:
    return str(os.environ.get(EMERGENCY_AUTHORITY_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


# #1597 paragraph 10: where a horse's barn and its trainer both have an emergency care clause the owner approved, the
# owner chooses here which applies (clause_applies: "barn" or "trainer"; none chosen, the trainer's), and staff read the
# choice with the rest of the authorization. Only while CARE_EMERGENCY_CLAUSE_ENABLED is on: off, nothing of it is read
# or stored. A sale ends it with the rest of the instruction.
CLAUSE_APPLIES = ("barn", "trainer")


def clause_choice_offered() -> bool:
    from core.emergency_care_clause_records import enabled
    return enabled()


def authorization_view(horse: Dict[str, Any]) -> Dict[str, Any]:
    row, lapsed = emergency_vet_record.current_record(horse)
    view = {"set": bool(row), **{k: row.get(k) for k in AUTHORIZATION_FIELDS},
            "updated_at": row.get("updated_at"), "updated_by_name": row.get("updated_by_name")}
    # #1588: the approved and excluded vets, whenever stored (an earlier owner's row is {} here), whatever the switch
    # says; with the switch on the owner is offered them, lapsed or not.
    view.update(vet_lists.stored(row))
    if vet_lists.enabled():
        view["vet_lists_offered"] = True
    # #1588: the emergency procedure approvals, whenever stored (an earlier owner's row is {} here); with the switch on
    # the owner is offered them.
    view.update(procedures.stored(row))
    if procedures.enabled():
        view["procedures_offered"] = True
    offered = clause_choice_offered()
    if offered:
        view["clause_choice_offered"] = True
    if lapsed:
        view["state"] = "lapsed"
        period = emergency_vet_record.ownership_period(horse)
        if horse.get(emergency_vet_record.RECORD) is None and period.get("ended_record") is True and period.get("owner_change_confirmed") is True:
            view.update({"owner_change_confirmed": True, "owner_changed_at": period.get("at")})
        return view
    if offered:
        view["clause_applies"] = row.get("clause_applies") if row.get("clause_applies") in CLAUSE_APPLIES else None
    if emergency_authority_enabled():
        view["set_as"] = row.get("set_as") if row.get("set_as") in SET_AS else None
        view["state"] = "set" if row else "not_set"
    return view


def validate_authorization(body: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    out["authorized"] = bool(body.get("authorized"))
    amount = body.get("max_amount")
    if amount is not None and amount != "":
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            raise HTTPException(422, "max_amount must be a number")
        except OverflowError:
            raise HTTPException(422, "max_amount is out of range")
        if not math.isfinite(amount):  # NaN passes both comparisons below
            raise HTTPException(422, "Enter the amount as a number")
        if amount < 0 or amount > 1_000_000:
            raise HTTPException(422, "max_amount is out of range")
    else:
        amount = None
    if out["authorized"] and amount is None:
        raise HTTPException(422, "Set the amount the barn may authorize before reaching you")
    out["max_amount"] = amount
    out["currency"] = (body.get("currency") or "USD").strip().upper()[:3]
    out["call_owner_first"] = bool(body.get("call_owner_first", True))
    for k in ("conditions", "preferred_vet", "preferred_vet_phone", "notes"):
        out[k] = (str(body.get(k) or "").strip()[:1000]) or None
    if vet_lists.enabled():     # #1588: off, the body's lists are not read (the route keeps any stored ones)
        out.update(vet_lists.validate(body, out["preferred_vet"]))
    if procedures.enabled():    # #1588: off, the body's procedure approvals are not read (the route keeps stored ones)
        out.update(procedures.validate(body))
    if clause_choice_offered():
        choice = body.get("clause_applies")
        if choice is not None and choice != "" and not (isinstance(choice, str) and choice in CLAUSE_APPLIES):
            raise HTTPException(422, "clause_applies is \"barn\", \"trainer\" or left empty")
        if choice is not None:          # left out or null: the route keeps the stored choice (keep_clause_choice)
            out["clause_applies"] = choice or None
    return out


def keep_clause_choice(clean: Dict[str, Any], row: Any) -> Dict[str, Any]:
    """The lead on #1588 (8021765743): a save that leaves the clause choice out, or sends null, keeps the current owner's
    stored choice. An older copy of the app sends none, and the route replaces the whole record, so the choice would be
    cleared and the trainer's clause would then apply unseen. An empty value clears it. ``row`` is the current record
    (core/emergency_vet_record.current_record): an earlier owner's choice never carries. As with the procedure items,
    with CARE_EMERGENCY_CLAUSE_ENABLED off the body's choice isn't read and the stored one stays as it is."""
    if "clause_applies" not in clean:
        stored = row.get("clause_applies") if isinstance(row, dict) else None
        if stored in CLAUSE_APPLIES:
            clean["clause_applies"] = stored
        elif clause_choice_offered():
            clean["clause_applies"] = None      # nothing chosen: the trainer's applies
    return clean
