"""routes/provider_credentials.py — professional credential claims and their
manual verification (FF-27-R002). See core/provider_credentials.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``credentials``.

Provider side (provider roles only):
  POST /service-provider/credentials                    claim a credential
  GET  /service-provider/credentials                    own claims and their status
  POST /service-provider/credentials/{id}/withdraw
  POST /service-provider/credentials/{id}/answer        one answer to a decline (Q24-3)

Reviewer side (super_admin, platform_admin, support_admin on a privileged
session; every decision also needs a fresh step-up):
  GET  /admin/provider-credentials?status=pending_review
  GET  /admin/provider-credentials/{id}
  POST /admin/provider-credentials/{id}/decision        verify | reject | suspend
                                                        | revoke | reinstate | restrict
  POST /admin/provider-credentials/{id}/reopen          super_admin only: reopen a final decline (Q24-3)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import audit
from core import privileged_session
from core import provider_credentials as pc
from core.permissions import has_platform_role, require_platform_role
from core.provider_access import is_provider_user


class CredentialIn(BaseModel):
    kind: Literal["veterinary_license", "farrier_certification", "professional_license", "certification"]
    credential_label: str = Field(..., min_length=1, max_length=120)
    issuer: str = Field(..., min_length=1, max_length=200)
    jurisdiction: str = Field(..., min_length=2, max_length=40)
    license_number: str = Field(..., min_length=1, max_length=80)
    claimed_expires_at: Optional[str] = Field(None, max_length=40)


class WithdrawIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


class AnswerIn(BaseModel):
    evidence: str = Field(..., min_length=1, max_length=pc.EVIDENCE_MAX)
    source: Optional[str] = Field(None, max_length=500)


class ReopenIn(BaseModel):
    reason: str = Field(..., max_length=1000)
    expected_revision: int = Field(..., ge=0)


class DecisionIn(BaseModel):
    action: Literal["verify", "reject", "suspend", "revoke", "reinstate", "restrict"]
    expected_revision: int = Field(..., ge=0)
    reason: Optional[str] = Field(None, max_length=1000)
    source: Optional[str] = Field(None, max_length=500)
    identity_match: Optional[bool] = None
    authority_status_seen: Optional[str] = Field(None, max_length=200)
    expires_at: Optional[str] = Field(None, max_length=40)
    restrictions: Optional[List[str]] = Field(None, max_length=20)
    evidence_note: Optional[str] = Field(None, max_length=2000)
    no_expiry_confirmed: bool = False


def _clean(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value or None


def _instant(value: Optional[str], field: str) -> Optional[str]:
    try:
        parsed = pc.parse_instant(_clean(value))
    except ValueError as error:
        raise HTTPException(422, f"{field} {error}") from None
    return pc.iso(parsed) if parsed else None


# The string shapes the queue's database order reads, all of which pc.parse_instant reads the same way: a date alone, or
# a time with its offset (Z or +hh:mm), as pc.iso writes, each field in its range (a day past its month's end is left to
# $dateFromString, which refuses it, and the check below). A string in any other shape, padded included, is merged in
# by Python.
_DATE = r"[1-9][0-9]{3}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
_DATE_ONLY = rf"^{_DATE}$"
_TIME_WITH_OFFSET = (rf"^{_DATE}T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9]([.][0-9]{{1,6}})?)?"
                     r"(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$")


# The time each waiting claim waits from, as the database can read it exactly as pc.parse_instant does, or null:
# waiting_since when it holds a value, else created_at (pc.waiting_instant's ``or``: a missing, null, empty, zero or
# false waiting_since falls back); then a stored date as it is, or a string in a pc.iso shape the database parses, a
# date alone being good through the end of that day, UTC.
_WAITING_AT = [
    {"$addFields": {"_waiting_from": {"$cond": [
        {"$in": [{"$ifNull": ["$waiting_since", None]}, [None, "", 0, False]]}, "$created_at", "$waiting_since"]}}},
    {"$addFields": {"_waiting_text": {"$cond": [{"$eq": [{"$type": "$_waiting_from"}, "string"]},
                                                "$_waiting_from", ""]}}},
    {"$addFields": {"_waiting_at": {"$switch": {"branches": [
        {"case": {"$eq": [{"$type": "$_waiting_from"}, "date"]}, "then": "$_waiting_from"},
        {"case": {"$regexMatch": {"input": "$_waiting_text", "regex": _DATE_ONLY}},
         "then": {"$add": [{"$dateFromString": {"dateString": "$_waiting_text", "timezone": "UTC", "onError": None}},
                           86_399_999]}},
        {"case": {"$regexMatch": {"input": "$_waiting_text", "regex": _TIME_WITH_OFFSET}},
         "then": {"$dateFromString": {"dateString": "$_waiting_text", "onError": None}}},
    ], "default": None}}}},
    # As milliseconds since the epoch: the reads sort, match and return this, never the date itself, so a time past
    # what Python's datetime holds (year 10000 once its offset is applied) can't break the read.
    {"$addFields": {"_waiting_ms": {"$toLong": "$_waiting_at"}}},
]
# Keeps the database's own _id (to merge the reads, whatever the rows' ids) and _waiting_ms (to check it).
_WAITING_PROJECT = {"$project": {"_waiting_from": 0, "_waiting_text": 0, "_waiting_at": 0}}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)


def _agrees(row: Dict[str, Any]) -> bool:
    """Whether the database read this claim's waiting time as pc.waiting_instant does, to the millisecond (the
    database's dates hold milliseconds and $dateFromString truncates)."""
    at, stored = pc.waiting_instant(row), row.get("_waiting_ms")
    if at is None or not isinstance(stored, int) or isinstance(stored, bool):
        return False
    return (at - _EPOCH) // _MS == stored


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-credentials"])

    def _require_enabled() -> None:
        if not pc.enabled():
            raise HTTPException(404, "Not found")

    def _require_provider(user) -> None:
        _require_enabled()
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")

    def _require_reviewer(user, *, decides: bool = False) -> None:
        _require_enabled()
        # Q24-1: support admins read the queue and the detail; only platform and super admins decide.
        require_platform_role(user, *(pc.DECIDER_ROLES if decides else pc.QUEUE_ROLES))

    # ------------------------------ provider ------------------------------

    @router.post("/service-provider/credentials")
    async def claim(body: CredentialIn, request: Request, user=Depends(get_current_user)):
        _require_provider(user)
        number = body.license_number.strip()
        jurisdiction = body.jurisdiction.strip().upper()
        if (not number or not body.credential_label.strip() or not body.issuer.strip()
                or len(jurisdiction) < 2):
            raise HTTPException(422, "Label, issuer, jurisdiction and number must not be blank.")
        key = pc.license_key(number)
        if not key:
            raise HTTPException(422, "The licence number must contain letters or digits.")
        now = pc.now_utc()
        same = await db[pc.COLLECTION].find(
            {"provider_user_id": user["id"], "jurisdiction": jurisdiction, "license_key": key},
            {"_id": 0}).to_list(None)
        states = {pc.effective_status(r, now) for r in same}
        if pc.REVOKED in states:   # revoke is final: nothing moves a revoked row (pc.TRANSITIONS)
            raise HTTPException(409, "This credential is revoked on record; it can't be claimed again.")
        if states & set(pc.ADVERSE_BLOCKING):
            raise HTTPException(409, "This credential is suspended on record; it can't be claimed again. "
                                     "A platform admin can reinstate it after a recheck.")
        if states & set(pc.DUPLICATE_BLOCKING):
            raise HTTPException(409, "You already have this credential on record.")
        if any(r.get("status") == pc.REJECTED for r in same):
            # Q24-3: a declined number is answered once, never simply claimed again. A declined row leaves that status
            # only by its answer or a super admin's reopen, and a renewal stays possible after an answer was verified
            # and the credential later expired. The match is this route's own: the same jurisdiction text and
            # licence key, so another spelling of either is a different number here (two-letter jurisdictions: C3b).
            if pc.answer_used(same):
                raise HTTPException(409, "This credential was declined after your answer, so it can't be claimed "
                                         "again.")
            raise HTTPException(409, "This credential was declined. You can answer that decision once from your "
                                     "credentials.")
        pending = await db[pc.COLLECTION].count_documents(
            {"provider_user_id": user["id"], "status": pc.PENDING_REVIEW})
        if pending >= pc.MAX_PENDING_CLAIMS:
            raise HTTPException(409, "Too many credentials are awaiting review; wait for a decision first.")
        row = pc.new_credential(
            provider=user, kind=body.kind, credential_label=body.credential_label.strip(),
            issuer=body.issuer.strip(), jurisdiction=jurisdiction, license_number=number,
            claimed_expires_at=_instant(body.claimed_expires_at, "claimed_expires_at"), now=now)
        # A renewal: the reviewer sees what it renews, and the earlier restrictions carry forward unless they
        # explicitly clear them.
        row.update(pc.renewal_fields(row["id"], same, now))
        await db[pc.COLLECTION].insert_one(dict(row))
        await audit.record(action="provider_credential.claimed", user=user, request=request,
                           resource_type="provider_credential", resource_id=row["id"],
                           metadata={"kind": row["kind"], "jurisdiction": jurisdiction})
        return pc.owner_view(row)

    @router.get("/service-provider/credentials")
    async def list_own(user=Depends(get_current_user)):
        _require_provider(user)
        # One read of every row: the 100 newest are shown, and each decline is read against all of its licence
        # number, so a row and what is said about it are never two different revisions (CodeRabbit on #1706).
        everything = await db[pc.COLLECTION].find({"provider_user_id": user["id"]}, {"_id": 0}) \
            .sort("created_at", -1).to_list(None)
        rows = everything[:100]
        now = pc.now_utc()
        declines = pc.decline_states(everything, now)
        return {"items": [{**pc.owner_view(r, now), "decline_state": declines.get(r.get("id"))} for r in rows],
                "summary": pc.summary(rows, now)}

    @router.post("/service-provider/credentials/{credential_id}/withdraw")
    async def withdraw(credential_id: str, request: Request, body: Optional[WithdrawIn] = None,
                       user=Depends(get_current_user)):
        _require_provider(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        now = pc.now_utc()
        if row.get("status") not in pc.WITHDRAWABLE:
            raise HTTPException(409, f"This credential is {pc.effective_status(row, now)}; it stays on record "
                                     "and only a platform reviewer can change it.")
        if pc.answered(row):
            # Q24-3: withdrawing an answered claim and claiming the number afresh would be a second answer.
            raise HTTPException(409, "You answered a decline on this credential, so it can't be withdrawn. "
                                     "A platform admin decides it.")
        entry = pc.history_entry("withdrawn", user["id"], now, before=row["status"], after=pc.WITHDRAWN,
                                 reason=_clean((body or WithdrawIn()).reason))
        result = await db[pc.COLLECTION].update_one(
            {"id": credential_id, "provider_user_id": user["id"], "status": row["status"],
             "revision": row.get("revision", 0)},
            {"$set": {"status": pc.WITHDRAWN, "updated_at": pc.iso(now)}, "$inc": {"revision": 1},
             "$push": {"history": entry}})
        if result.matched_count != 1:
            raise HTTPException(409, "This credential changed. Reload it and try again.")
        await audit.record(action="provider_credential.withdrawn", user=user, request=request,
                           resource_type="provider_credential", resource_id=credential_id)
        return pc.owner_view(await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0}), now)

    def _reads_kept_records(user) -> bool:
        """The lead, 24 Nov 2026, on the Founder's PV-1 ("Only platform credential reviewers can read it"): a deleted
        account's kept record is read by the people who review, platform and super admins. A support admin reads
        the queue and the detail of living accounts (Q24-1) and nothing of a kept record."""
        return has_platform_role(user, *pc.DECIDER_ROLES) and privileged_session.ok(user)

    async def _account_gone(row) -> bool:
        """Whether this record's account was deleted: the row carries the stamp, or its account is deleted and the row
        isn't closed yet (a step that failed, an account under a legal hold, a row written while it was deleted)."""
        return pc.account_deleted(row) or await pc.provider_account_deleted(db, row.get("provider_user_id"))

    async def _with_the_number(row, work):
        """Run ``work(session, rows)`` in one snapshot transaction that every answer and reopen of this row's licence
        number shares. ``rows`` is every row of the number as the transaction sees them. Each such transaction writes
        the number's one row in pc.ANSWERS, so of two sent together one commits and the other meets a write conflict
        and is run again, against what the first left. Nothing is written unless the whole of it commits, so a request
        that dies part-way leaves nothing behind."""
        number = {"provider_user_id": row.get("provider_user_id"), "jurisdiction": row.get("jurisdiction"),
                  "license_key": row.get("license_key")}
        lock = pc.number_lock_id(number["provider_user_id"], number["jurisdiction"], number["license_key"])
        try:
            # Outside the transaction: the row (and its collection) exist before any transaction writes it.
            await db[pc.ANSWERS].update_one(
                {"_id": lock}, {"$setOnInsert": {**number, "created_at": pc.iso(pc.now_utc())}}, upsert=True)
        except DuplicateKeyError:
            pass   # another request made it first

        async def attempt(session):
            rows = await db[pc.COLLECTION].find(number, {"_id": 0}, session=session).to_list(None)
            touched = await db[pc.ANSWERS].update_one({"_id": lock}, {"$inc": {"writes": 1}}, session=session)
            if touched.matched_count != 1:
                # The number's row isn't there to write (removed since it was made above): without that write
                # nothing serializes this request, so it commits nothing.
                raise HTTPException(409, "The credential changed. Reload it and try again.")
            return await work(session, rows)
        async with await db.client.start_session() as session:
            return await session.with_transaction(attempt, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)

    @router.post("/service-provider/credentials/{credential_id}/answer")
    async def answer(credential_id: str, body: AnswerIn, request: Request, user=Depends(get_current_user)):
        """Q24-3: the provider's one answer to a decline, with new evidence. The claim goes back to waiting."""
        _require_provider(user)
        first = await db[pc.COLLECTION].find_one({"id": credential_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not first:
            raise HTTPException(404, "Credential not found")
        evidence, source = _clean(body.evidence), _clean(body.source)
        already = "You have already answered the decline of this credential."

        def not_declined(row, now):
            if pc.waits_on_answer(row):
                return HTTPException(409, already)
            return HTTPException(409, f"This credential is {pc.effective_status(row, now)}; there is no decline to "
                                      "answer.")
        # Refused before anything is written: an empty answer, and a claim that isn't declined.
        if not evidence:
            raise HTTPException(422, "Say what new evidence there is.")
        if first.get("status") != pc.REJECTED:
            raise not_declined(first, pc.now_utc())

        async def work(session, same):
            # Everything is read and checked again inside the transaction: what it sees is what it commits against.
            row = next((r for r in same if r.get("id") == credential_id), None)
            if not row:
                raise HTTPException(404, "Credential not found")
            now = pc.now_utc()
            if pc.account_deleted(row) or await pc.provider_account_deleted(db, user["id"]):
                # The account was deleted while this request was under way, whether or not its record is closed yet.
                raise HTTPException(409, pc.ACCOUNT_DELETED_ANSWER_REFUSAL)
            if row.get("status") != pc.REJECTED:
                raise not_declined(row, now)
            if pc.sibling_on_record(row, same, now):
                # Another row of this number is waiting, verified, suspended or revoked: that row is the record.
                raise HTTPException(409, "Another record of this credential is on file, so this decline can't be "
                                         "answered.")
            if pc.answer_used(same):
                raise HTTPException(409, already)
            ts = pc.iso(now)
            entry = pc.history_entry(pc.EVENT_ANSWERED, user["id"], now, before=pc.REJECTED,
                                     after=pc.PENDING_REVIEW, evidence=evidence, source=source)
            # The answer renews an expired credential of this number, as a new claim would (pc.renewal_fields).
            changes = {"status": pc.PENDING_REVIEW, "updated_at": ts, "waiting_since": ts,
                       "answer": {"at": ts, "evidence": evidence, "source": source},
                       **pc.renewal_fields(credential_id, same, now)}
            result = await db[pc.COLLECTION].update_one(
                {"id": credential_id, "provider_user_id": user["id"], "status": pc.REJECTED,
                 "revision": row.get("revision", 0)},
                {"$set": changes, "$inc": {"revision": 1}, "$push": {"history": entry}}, session=session)
            if result.matched_count != 1:
                raise HTTPException(409, "The credential changed. Reload it and try again.")
            # The response is the row as this transaction wrote it, never a later decision's revision beside
            # "answered" (CodeRabbit on #1706).
            return now, await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0}, session=session)

        now, saved = await _with_the_number(first, work)
        await audit.record(action="provider_credential.answered", user=user, request=request,
                           resource_type="provider_credential", resource_id=credential_id)
        return {**pc.owner_view(saved, now), "decline_state": pc.DECLINE_ANSWERED}

    # ------------------------------ reviewer ------------------------------

    @router.get("/admin/provider-credentials")
    async def queue(status: str = pc.PENDING_REVIEW, user=Depends(get_current_user)):
        _require_reviewer(user)
        if status not in pc.STORED_STATUSES:
            raise HTTPException(422, f"status must be one of: {', '.join(pc.STORED_STATUSES)}")
        # A support admin's list leaves a deleted account's closed records out in the query itself, before the 500
        # shown are taken: kept records stay seven years and would crowd the living ones out (CodeRabbit on #1711).
        reads_kept = _reads_kept_records(user)
        shown: Dict[str, Any] = {"status": status}
        if not reads_kept:
            # Closed records carry the stamp. Rows the closing step hasn't reached (a step that failed, a legal hold
            # keeping the hourly pass away) are left out by their account: the providers with an unclosed row of this
            # status whose account is deleted.
            shown[pc.DELETED_AT] = None
            deleted = await pc.deleted_provider_ids(db, await db[pc.COLLECTION].distinct("provider_user_id", shown))
            if deleted:
                shown["provider_user_id"] = {"$nin": sorted(deleted)}
        if status == pc.PENDING_REVIEW:
            # Q24-2: oldest waiting first, by when each went (back) to waiting, as pc.waiting_instant reads it, and the
            # 500 shown are the 500 longest waits however many wait. The database can order only the times it reads
            # exactly as parse_instant does (``_waiting_at``: a stored date, or a pc.iso-shaped string it parses), so
            # it gives the 500 earliest of those; every other waiting claim (normally none: no writer stores another
            # shape) is fetched too, and the two are merged on the parsed instant, where a time parse_instant reads in
            # any other shape takes its place and an unreadable one sorts last. CodeRabbit and review on #1530.
            # The database's dates hold milliseconds and $dateFromString truncates, so where it reads a time as
            # parse_instant does its order agrees with the parsed instant, except that times within one millisecond
            # tie. Its order is taken a page at a time until 500 claims it read as Python does are in hand (a value it
            # reads early that Python can't read, or reads later, takes no readable claim's place), and every claim
            # tying with the 500th of those is fetched too, so such a tie is settled on the parsed instant as well. A
            # value the database reads later than that 500th but Python reads earlier would be missed; no shape the
            # two patterns accept does that (whole-minute offsets, at most six fraction digits, truncation).
            fields = [{"$match": shown}, *_WAITING_AT]
            readable = fields + [{"$match": {"_waiting_ms": {"$ne": None}}}]
            earliest, agreeing = [], []
            while True:
                page = await db[pc.COLLECTION].aggregate(readable + [
                    {"$sort": {"_waiting_ms": 1, "created_at": 1, "_id": 1}}, {"$skip": len(earliest)},
                    {"$limit": 500}, _WAITING_PROJECT]).to_list(500)
                earliest += page
                agreeing += [r for r in page if _agrees(r)]
                if len(page) < 500 or len(agreeing) >= 500:
                    break
            ties = []
            if len(agreeing) >= 500:
                ties = await db[pc.COLLECTION].aggregate(
                    readable + [{"$match": {"_waiting_ms": agreeing[499]["_waiting_ms"]}}, _WAITING_PROJECT]
                ).to_list(None)
            others = await db[pc.COLLECTION].aggregate(
                fields + [{"$match": {"_waiting_ms": None}}, _WAITING_PROJECT]).to_list(None)
            merged = {}
            for row in earliest + ties + others:
                key = row.pop("_id", None)
                row.pop("_waiting_ms", None)
                merged.setdefault(key, row)
            far = pc.now_utc()
            rows = sorted(merged.values(),
                          key=lambda r: (lambda at: (at is None, at or far))(pc.waiting_instant(r)))[:500]
        else:
            rows = await db[pc.COLLECTION].find(shown, {"_id": 0}).sort("created_at", 1).to_list(500)
        if not reads_kept:
            # An account deleted since the query above was built: its rows are dropped here.
            deleted = await pc.deleted_provider_ids(db, (r.get("provider_user_id") for r in rows))
            rows = [r for r in rows if not pc.account_deleted(r) and r.get("provider_user_id") not in deleted]
        ids = sorted({r.get("provider_user_id") for r in rows if r.get("provider_user_id")})
        people = {u["id"]: u for u in await db.users.find(
            {"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1}).to_list(len(ids) or 1)}
        now = pc.now_utc()
        return {"items": [{**pc.reviewer_view(r, now), **pc.queue_age(r, now), "provider": people.get(r.get("provider_user_id"))}
                          for r in rows], "count": len(rows), "overdue_after_working_days": pc.OVERDUE_WORKING_DAYS}

    @router.get("/admin/provider-credentials/{credential_id}")
    async def detail(credential_id: str, user=Depends(get_current_user)):
        _require_reviewer(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        related = await db[pc.COLLECTION].find(
            {"provider_user_id": row.get("provider_user_id"), "jurisdiction": row.get("jurisdiction"),
             "license_key": row.get("license_key"), "id": {"$ne": credential_id}}, {"_id": 0}).to_list(None)
        now = pc.now_utc()
        # Q24-1: the screen offers decisions only to whoever the decision route will accept: a decider, never on
        # their own credential, and (Q24-3) never on an answer to their own decline. ``decide_blocked`` says which.
        # ``decline_state`` is what the decline allows its provider: one answer still, an answer waiting, or nothing
        # more (final). The lead, 15 Nov 2026: a super admin may reopen a final decline, never their own credential.
        own = row.get("provider_user_id") == user.get("id")
        gone = await _account_gone(row)   # a deleted account's kept record: read here, never decided or reopened
        if gone and not _reads_kept_records(user):
            raise HTTPException(404, "Credential not found")   # to a support admin, as a record that isn't there
        blocked = ("account_deleted" if gone else "own_credential" if own
                   else "own_decline" if pc.declined_by(row) == user.get("id") else None)
        # A deleted account's decline allows its provider nothing more.
        declined = None if gone else pc.decline_state(row, [row, *related], now)
        # The two role reads stay last, directly above the decision route: test_privileged_session_p01d scans for a
        # privileged-session check within 700 characters of every role check (this route's own gate is at its top).
        view = {**pc.reviewer_view(row, now), "related": [pc.reviewer_view(r, now) for r in related],
                "decide_blocked": blocked, "decline_state": declined}
        view["account_deleted"] = gone
        view["can_decide"] = blocked is None and has_platform_role(user, *pc.DECIDER_ROLES)
        view["can_reopen"] = (declined == pc.DECLINE_FINAL and not own and not gone
                              and has_platform_role(user, "super_admin"))
        return view

    @router.post("/admin/provider-credentials/{credential_id}/decision")
    async def decide(credential_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        _require_reviewer(user, decides=True)
        privileged_session.enforce_step_up(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        if await _account_gone(row):
            raise HTTPException(409, pc.ACCOUNT_DELETED_REFUSAL)
        if row.get("provider_user_id") == user.get("id"):
            raise HTTPException(403, "A reviewer cannot decide their own credential.")
        if pc.declined_by(row) == user.get("id"):
            # Q24-3: a different reviewer decides the answer to a decline.
            raise HTTPException(403, "Another platform admin decides an answer to your own decision.")
        if body.expected_revision != row.get("revision", 0):
            # The checks above read this revision: a decision is made on what was checked, or not at all.
            raise HTTPException(409, "This credential changed since you loaded it. Reload and review again.")
        froms, target = pc.TRANSITIONS[body.action]
        if row.get("status") not in froms:
            raise HTTPException(409, f"This credential is {row.get('status')}; that decision can't be made on it.")
        reason, source = _clean(body.reason), _clean(body.source)
        seen = _clean(body.authority_status_seen)
        given = None if body.restrictions is None else [r.strip() for r in body.restrictions if r and r.strip()]
        restrictions = given or []
        now = pc.now_utc()
        changes = {"status": target, "updated_at": pc.iso(now)}
        extra = {}
        if body.action in ("verify", "reinstate"):
            # D-V3: a manual check against the licensing authority, recorded in full.
            if not source or not seen:
                raise HTTPException(422, "Record the licensing authority source and the status it showed.")
            if body.identity_match is not True:
                raise HTTPException(422, "Verification needs a confirmed identity match; reject it instead.")
            expires = _instant(body.expires_at, "expires_at")
            if expires and pc.parse_instant(expires) <= now:
                raise HTTPException(422, "That expiry has already passed; the credential cannot be verified.")
            if body.action == "reinstate" and not expires and not body.no_expiry_confirmed:
                expires = row.get("expires_at")  # a reinstatement keeps the recorded expiry
            if not expires and not body.no_expiry_confirmed:
                raise HTTPException(422, "Record the credential's expiry, or confirm the authority shows none.")
            if given is None:
                # A reinstatement keeps the recorded restrictions; a renewal
                # carries the expired credential's. Clearing them is explicit.
                restrictions = list(row.get("restrictions") or row.get("prior_restrictions") or [])
            verification = {"reviewer_user_id": user["id"], "reviewed_at": pc.iso(now), "source": source,
                            "identity_match": True, "authority_status_seen": seen,
                            "evidence_note": _clean(body.evidence_note), "expires_at": expires,
                            "no_expiry_confirmed": bool(body.no_expiry_confirmed and not expires)}
            changes.update({"expires_at": expires, "restrictions": restrictions, "self_reported": False,
                            "verification": verification})
            extra = {"source": source, "authority_status_seen": seen, "expires_at": expires,
                     "restrictions": restrictions}
        elif body.action == "restrict":
            if not restrictions or not reason:
                raise HTTPException(422, "Record the restrictions and the reason.")
            changes["restrictions"] = restrictions
            extra = {"restrictions": restrictions}
        elif not reason:
            raise HTTPException(422, "A reason is required.")
        entry = pc.history_entry(body.action, user["id"], now, before=row["status"], after=target,
                                 reason=reason, **extra)
        if await _account_gone(row):
            # Read again just before the write: the account may have been deleted since the check above.
            raise HTTPException(409, pc.ACCOUNT_DELETED_REFUSAL)
        result = await db[pc.COLLECTION].update_one(
            {"id": credential_id, "status": row["status"], "revision": row.get("revision", 0)},
            {"$set": changes, "$inc": {"revision": 1},
             "$push": {"history": entry, **({"verification_history": changes["verification"]}
                                            if "verification" in changes else {})}})
        if result.matched_count != 1:
            raise HTTPException(409, "This credential changed since you loaded it. Reload and review again.")
        await audit.record(action=f"provider_credential.{body.action}", user=user, request=request,
                           resource_type="provider_credential", resource_id=credential_id,
                           metadata={"from": row["status"], "to": target,
                                     "provider_user_id": row.get("provider_user_id")})
        await pc.tell_provider(db, row, body.action)
        return pc.reviewer_view(await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0}), now)

    @router.post("/admin/provider-credentials/{credential_id}/reopen")
    async def reopen(credential_id: str, body: ReopenIn, request: Request, user=Depends(get_current_user)):
        """The lead, 15 Nov 2026: so one final decline doesn't lock a licence number out for ever, a super admin may
        reopen it, with a reason. It goes back to waiting and starts a new answer epoch; nothing else changes."""
        _require_enabled()
        require_platform_role(user, "super_admin")
        privileged_session.enforce_step_up(user)
        row = await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Credential not found")
        if await _account_gone(row):
            raise HTTPException(409, pc.ACCOUNT_DELETED_REFUSAL)
        if row.get("provider_user_id") == user.get("id"):
            raise HTTPException(403, "A reviewer cannot reopen their own credential.")
        reason = _clean(body.reason)
        if not reason or len(reason) < pc.REOPEN_REASON_MIN:
            raise HTTPException(422, f"Give a reason of at least {pc.REOPEN_REASON_MIN} characters.")

        async def work(session, same):
            # Read and checked inside the transaction every answer and reopen of this number shares, so two reopens
            # of two rows of one number can't both commit: the second is run again and finds the first on file.
            current = next((r for r in same if r.get("id") == credential_id), None)
            if not current:
                raise HTTPException(404, "Credential not found")
            if await _account_gone(current):   # read again here: the account may have been deleted since the check above
                raise HTTPException(409, pc.ACCOUNT_DELETED_REFUSAL)
            if current.get("status") != pc.REJECTED:
                raise HTTPException(409, f"This credential is {current.get('status')}; only a final decline can be "
                                         "reopened.")
            if pc.sibling_on_record(current, same):
                raise HTTPException(409, "Another record of this credential is on file, so this decline isn't "
                                         "reopened.")
            if not pc.answer_used(same):
                raise HTTPException(409, "The provider can still answer this decline, so it isn't final.")
            if body.expected_revision != current.get("revision", 0):
                raise HTTPException(409, "This credential changed since you loaded it. Reload and review again.")
            now = pc.now_utc()
            ts = pc.iso(now)
            entry = pc.history_entry(pc.EVENT_REOPENED, user["id"], now, before=pc.REJECTED,
                                     after=pc.PENDING_REVIEW, reason=reason)
            # A reopened decline renews an expired credential of its number as an answer does: a row that never
            # took the number's answer has no carried restrictions of its own (CodeRabbit on #1706).
            result = await db[pc.COLLECTION].update_one(
                {"id": credential_id, "status": pc.REJECTED, "revision": current.get("revision", 0)},
                {"$set": {"status": pc.PENDING_REVIEW, "updated_at": ts, "waiting_since": ts,
                          **pc.renewal_fields(credential_id, same, now)},
                 "$inc": {"revision": 1}, "$push": {"history": entry}}, session=session)
            if result.matched_count != 1:
                raise HTTPException(409, "This credential changed since you loaded it. Reload and review again.")
            return now

        now = await _with_the_number(row, work)
        await audit.record(action="provider_credential.reopened", user=user, request=request,
                           resource_type="provider_credential", resource_id=credential_id,
                           metadata={"from": pc.REJECTED, "to": pc.PENDING_REVIEW,
                                     "provider_user_id": row.get("provider_user_id")})
        return pc.reviewer_view(await db[pc.COLLECTION].find_one({"id": credential_id}, {"_id": 0}), now)

    return router
