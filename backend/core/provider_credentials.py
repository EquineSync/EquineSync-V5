"""Professional credentials: the claim, the manual verification, and what
others may see (FF-27-R002; FD-2026-09-20-01 D-V3 and D-V10, VET-03 items 2-4).

Behind ``PROVIDER_FEATURES=credentials``; every route is 404 while it is off.

A provider **claims** a credential (kind, licensing authority, jurisdiction,
number). The claim alone verifies nothing: it is ``pending_review`` until a
platform reviewer checks it manually against the licensing authority (D-V3)
and records what they saw: the source, the identity match, the status the
authority showed, restrictions, the expiry and an evidence note, each with
the reviewer and time. Self-attestation never sets ``verified``.

The stored ``status`` is the reviewer's decision; what anyone is shown is the
**effective** status, computed at read time so it cannot go stale:

=====================  =====================================================
``unknown``            no credential on record (not the same as unverified)
``pending``            claimed, awaiting review
``verified``           checked, current, no restrictions
``verified_restricted`` checked and current, with recorded restrictions
``expired``            verified, and the expiry has passed: no grace period
                       (D-V10)
``suspended``          the authority suspended it; reinstatable on recheck
``revoked``            the authority revoked it; final
``rejected``           the review could not verify it
``withdrawn``          the provider withdrew the claim
=====================  =====================================================

Others see only the summary projection: one item per credential (kind, label,
jurisdiction, effective status, verified expiry, whether restricted) and
whether any is adverse. There is deliberately no single "verified" flag:
eligibility follows the credential, its jurisdiction and its restrictions
(AT-12). An adverse state cannot be hidden: only a claim still pending review
can be withdrawn (a verified credential is ended by a reviewer, never by its
holder); claims match on the licence key (case and separators ignored) and
jurisdiction whatever the kind, so a suspended or revoked licence cannot be
claimed again; an expired one is renewed by a new claim that carries the
earlier restrictions forward, while the expired row stays visible. Licence numbers, evidence notes,
sources and reviewer identities stay with the provider and platform reviewers.
A change of provider role or category never touches a credential (AT-09).
Nothing here grants clinical or record authority: that remains VET-04's
eligibility check, which will consume ``effective_status``.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core import provider_features

logger = logging.getLogger(__name__)

COLLECTION = "provider_credentials"
FEATURE = "credentials"

KIND_VETERINARY_LICENSE = "veterinary_license"
KIND_FARRIER_CERTIFICATION = "farrier_certification"
KIND_PROFESSIONAL_LICENSE = "professional_license"
KIND_CERTIFICATION = "certification"
KINDS = (KIND_VETERINARY_LICENSE, KIND_FARRIER_CERTIFICATION, KIND_PROFESSIONAL_LICENSE, KIND_CERTIFICATION)
# The one readable name of each kind, for text another person reads and keeps (the owner's booking notice): never
# the raw token, and never the label the provider typed. A kind added to KINDS needs its name here (tested).
KIND_NAMES = {
    KIND_VETERINARY_LICENSE: "Veterinary licence",
    KIND_FARRIER_CERTIFICATION: "Farrier certification",
    KIND_PROFESSIONAL_LICENSE: "Professional licence",
    KIND_CERTIFICATION: "Certification",
}


def kind_name(kind: Any) -> str:
    """A kind's readable name; "Credential" for anything that is not a kind this code knows."""
    return KIND_NAMES.get(kind, "Credential") if isinstance(kind, str) else "Credential"


PENDING_REVIEW = "pending_review"
VERIFIED = "verified"
REJECTED = "rejected"
SUSPENDED = "suspended"
REVOKED = "revoked"
WITHDRAWN = "withdrawn"
STORED_STATUSES = (PENDING_REVIEW, VERIFIED, REJECTED, SUSPENDED, REVOKED, WITHDRAWN)

EFFECTIVE_UNKNOWN = "unknown"
EFFECTIVE_PENDING = "pending"
EFFECTIVE_VERIFIED = "verified"
EFFECTIVE_RESTRICTED = "verified_restricted"
EFFECTIVE_EXPIRED = "expired"

# Reviewer decisions, as (from stored status, to stored status).
TRANSITIONS = {
    "verify": ((PENDING_REVIEW,), VERIFIED),
    "reject": ((PENDING_REVIEW,), REJECTED),
    "suspend": ((VERIFIED,), SUSPENDED),
    "revoke": ((VERIFIED, SUSPENDED), REVOKED),
    "reinstate": ((SUSPENDED,), VERIFIED),
    "restrict": ((VERIFIED,), VERIFIED),
}
# A provider may withdraw only a claim still pending review: never a verified
# credential, so no suspension, revocation or expiry can be pre-empted.
WITHDRAWABLE = (PENDING_REVIEW,)
# Effective states of an existing row with the same licence key that refuse a
# new claim. An expired one may be renewed, and a withdrawn claim (never verified)
# may be claimed again. A declined one is answered once, not claimed again (Q24-3:
# the claim route refuses while a row of the number is stored rejected).
DUPLICATE_BLOCKING = ("pending", "verified", "verified_restricted")
ADVERSE_BLOCKING = ("suspended", "revoked")
ADVERSE = ("suspended", "revoked", "expired")
# Open pending claims one provider may hold at once.
MAX_PENDING_CLAIMS = 20
# Rows an owner summary never shows, excluded in the query itself.
HIDDEN_FROM_SUMMARY = (WITHDRAWN, REJECTED)

# Founder Q24-3, 15 Nov 2026 ("accept"): a declined provider may answer once with new evidence, and a different
# reviewer decides. "Once" is per licence number since its latest check, across rows. Whether it is used is read from
# the rows' histories (answer_used). ANSWERS holds one small row per provider, jurisdiction and licence key: every
# answer and reopen of that number writes it inside its own transaction, so two of them never commit side by side.
ANSWERS = "provider_credential_answers"
EVENT_ANSWERED = "answered"
EVENT_REOPENED = "reopened"
# What starts a new answer epoch: a recorded check against the authority, or a super admin's reopen.
EPOCH_EVENTS = ("verify", "reinstate", EVENT_REOPENED)
EVIDENCE_MAX = 2000
REOPEN_REASON_MIN = 10
# What a declined claim allows its provider (``decline_state``): one answer, nothing more once it is used, and
# "answered" while that answer waits for a different decider.
DECLINE_ANSWERABLE = "answerable"
DECLINE_ANSWERED = "answered"
DECLINE_FINAL = "final"


# The claim's field limits, one copy for the claim route (routes/provider_credentials.CredentialIn) and the claim a
# sign-up makes (claim_from_signup).
LABEL_MAX = 120
ISSUER_MAX = 200
JURISDICTION_MIN, JURISDICTION_MAX = 2, 40
NUMBER_MAX = 80


def license_key(number: str) -> str:
    """The licence number as a match key: case and separators ignored."""
    return "".join(ch for ch in (number or "").casefold() if ch.isalnum())

# Who reviews (founder, Q24-1, 15 Nov 2026: "platform only"): platform and super admins decide; support admins see
# the queue but don't decide. QUEUE_ROLES read the queue and a credential's detail; DECIDER_ROLES make every decision.
QUEUE_ROLES = ("super_admin", "platform_admin", "support_admin")
DECIDER_ROLES = ("super_admin", "platform_admin")
SUMMARY_FIELDS = ("id", "kind", "credential_label", "jurisdiction")


# What the provider is told after a reviewer's decision, and where it takes them.
NOTICE_LINK = "/dashboard/service-provider"
DECISION_NOTICES = {
    "verify": ("Credential verified", "Your {label} is verified."),
    "reject": ("Credential not verified", "We could not verify your {label}. The reason is on your Home page."),
    "suspend": ("Credential suspended", "Your {label} is suspended. The reason is on your Home page."),
    "revoke": ("Credential revoked", "Your {label} is revoked. The reason is on your Home page."),
    "reinstate": ("Credential reinstated", "Your {label} is verified again."),
    "restrict": ("Restrictions changed", "The restrictions on your {label} changed. They are on your Home page."),
}


async def tell_provider(db, row: Dict[str, Any], action: str) -> None:
    """The provider hears about a decision on their credential. Best effort: the decision is saved by now, so a
    lost notice is logged, never a failed decision. It names no reviewer."""
    from core import in_app_notices  # the one in-app notice writer (call time)

    title, summary = DECISION_NOTICES[action]
    now = iso(now_utc())
    try:
        await in_app_notices.insert_one(db, {
            "id": str(uuid.uuid4()), "user_id": row.get("provider_user_id"), "event_id": row.get("id"),
            "event_type": f"provider_credential.{action}", "category": "providers", "title": title,
            "summary": summary.format(label=row.get("credential_label") or "credential"), "link": NOTICE_LINK,
            "link_label": "Open", "task_id": None, "subject_horse_ids": [], "occurred_at": now, "read_at": None,
            "created_at": now})
    except Exception:
        logger.exception("Credential notice failed for %s", row.get("id"))


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def parse_instant(value: Optional[str]) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError("must be an ISO 8601 date or time")
    text = value.strip()
    try:
        if len(text) == 10:  # a date: the credential is good through that day, UTC
            parsed = datetime.fromisoformat(text + "T23:59:59.999999+00:00")
        else:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("a time must carry its offset")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as error:
        message = str(error) if str(error) == "a time must carry its offset" else "must be an ISO 8601 date or time"
        raise ValueError(message) from None


def effective_status(row: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> str:
    """What the credential means right now; expiry has no grace period."""
    if not row:
        return EFFECTIVE_UNKNOWN
    status = row.get("status")
    if status == PENDING_REVIEW:
        return EFFECTIVE_PENDING
    if status != VERIFIED:
        return status if status in STORED_STATUSES else EFFECTIVE_UNKNOWN
    try:
        expires = parse_instant(row.get("expires_at")) if row.get("expires_at") else None
    except ValueError:
        return EFFECTIVE_UNKNOWN  # an unreadable stored expiry never reads as verified
    if expires is not None and (now or now_utc()) >= expires:
        return EFFECTIVE_EXPIRED
    return EFFECTIVE_RESTRICTED if row.get("restrictions") else EFFECTIVE_VERIFIED


def history_entry(event: str, actor_id: Optional[str], now: datetime, *, before: Optional[str],
                  after: Optional[str], **extra) -> Dict[str, Any]:
    return {"at": iso(now), "event": event, "actor_user_id": actor_id, "from": before, "to": after, **extra}


class ClaimRefused(Exception):
    """A new claim that can't be made: the answer the claim route gives (``status`` and ``message``), and a reason
    code that names no value, for the sign-up claim's log line."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


async def check_new_claim(db, provider_user_id: str, jurisdiction: str, key: str, now: datetime) -> List[Dict[str, Any]]:
    """The checks every new claim of a licence number passes, whoever makes it: the claim route, and the claim a
    sign-up makes (FF-02-R003 (a)). The number is matched on its licence key and jurisdiction, so a suspended or revoked
    licence can't be claimed again, one on record can't be claimed twice, and a declined one is answered rather than
    claimed afresh (Q24-3). Returns the provider's rows of the same number, for ``renewal_fields``; raises
    ``ClaimRefused``."""
    same = await db[COLLECTION].find(
        {"provider_user_id": provider_user_id, "jurisdiction": jurisdiction, "license_key": key},
        {"_id": 0}).to_list(None)
    states = {effective_status(r, now) for r in same}
    if REVOKED in states:   # revoke is final: nothing moves a revoked row (TRANSITIONS)
        raise ClaimRefused(409, "revoked", "This credential is revoked on record; it can't be claimed again.")
    if states & set(ADVERSE_BLOCKING):
        raise ClaimRefused(409, "suspended", "This credential is suspended on record; it can't be claimed again. "
                                             "A platform admin can reinstate it after a recheck.")
    if states & set(DUPLICATE_BLOCKING):
        raise ClaimRefused(409, "on_record", "You already have this credential on record.")
    if any(r.get("status") == REJECTED for r in same):
        # Q24-3: a declined number is answered once, never simply claimed again. A declined row leaves that status
        # only by its answer or a super admin's reopen, and a renewal stays possible after an answer was verified
        # and the credential later expired. The match is this check's own: the same jurisdiction text and
        # licence key, so another spelling of either is a different number here (two-letter jurisdictions: C3b).
        if answer_used(same):
            raise ClaimRefused(409, "declined_answered", "This credential was declined after your answer, so it "
                                                         "can't be claimed again.")
        raise ClaimRefused(409, "declined", "This credential was declined. You can answer that decision once from "
                                            "your credentials.")
    pending = await db[COLLECTION].count_documents({"provider_user_id": provider_user_id, "status": PENDING_REVIEW})
    if pending >= MAX_PENDING_CLAIMS:
        raise ClaimRefused(409, "too_many_pending",
                           "Too many credentials are awaiting review; wait for a decision first.")
    return same


def new_credential(*, provider: Dict[str, Any], kind: str, credential_label: str, issuer: Optional[str],
                   jurisdiction: str, license_number: str, claimed_expires_at: Optional[str],
                   now: datetime) -> Dict[str, Any]:
    ts = iso(now)
    return {
        "id": f"pcred_{uuid.uuid4().hex[:24]}",
        "provider_user_id": provider.get("id"),
        "provider_role_at_claim": provider.get("role"),
        "kind": kind,
        "credential_label": credential_label,
        "issuer": issuer,
        "jurisdiction": jurisdiction,
        "license_number": license_number,
        "license_key": license_key(license_number),
        "claimed_expires_at": claimed_expires_at,
        "self_reported": True,
        "status": PENDING_REVIEW,
        "restrictions": [],
        "expires_at": None,
        "verification": None,
        "revision": 0,
        "history": [history_entry("claimed", provider.get("id"), now, before=None, after=PENDING_REVIEW)],
        "created_at": ts,
        "updated_at": ts,
    }


# ---- the claim a sign-up makes (FF-02-R003 (a); the lead's answer on #1672, 8135037928) ----
# A service provider who signs up with the "License / credential number" field filled (core/signup_requirements:
# credential_license) gets one pending claim, as if they had submitted it, marked SOURCE_SIGNUP. The kind follows the
# provider type, the label is the kind's name, the jurisdiction is the sign-up state as the claim route upper-cases
# it, and the number is the text as typed. No issuer was asked for, so none is recorded: the provider's card and the
# reviewer's queue say so, and the reviewer records it when deciding. A claim that can't be made never fails the
# sign-up: its reason is logged with the account id, never the text, and the text stays on the profile as before.
# Only at sign-up and only while the switch is on: accounts made before keep their text (no backfill).
SOURCE_SIGNUP = "signup"
SIGNUP_KINDS = {"veterinarian": KIND_VETERINARY_LICENSE, "farrier": KIND_FARRIER_CERTIFICATION,
                "dentist": KIND_PROFESSIONAL_LICENSE}   # a bodyworker, hauler or other provider: KIND_CERTIFICATION


def signup_kind(provider_type: Any) -> str:
    return SIGNUP_KINDS.get(str(provider_type or "").strip().lower(), KIND_CERTIFICATION)


async def claim_from_signup(db, user: Dict[str, Any], *, request: Any = None) -> Optional[Dict[str, Any]]:
    """Make the pending claim a new service provider's sign-up text gives, or nothing. Never raises."""
    if not enabled() or user.get("role") != "service_provider":
        return None
    profile = user.get("profile") if isinstance(user.get("profile"), dict) else {}
    text = profile.get("credential_license")
    if not isinstance(text, str) or not text.strip():
        return None   # nothing was given: no claim and nothing to log
    try:
        return await _claim_from_signup(db, user, profile, text, request)
    except ClaimRefused as refusal:
        logger.info("provider_credential.signup_claim_skipped reason=%s user_id=%s", refusal.code, user.get("id"))
    except Exception as error:   # the type alone: a store error's text can carry the number
        logger.warning("provider_credential.signup_claim_skipped reason=error:%s user_id=%s",
                       type(error).__name__, user.get("id"))
    return None


async def _claim_from_signup(db, user, profile, text, request) -> Dict[str, Any]:
    kind = signup_kind(profile.get("provider_type"))
    number = text.strip()
    jurisdiction = str(user.get("state") or "").strip().upper()
    # The claim route's own limits (routes/provider_credentials.CredentialIn) and its own checks, in its order.
    if len(number) > NUMBER_MAX:
        raise ClaimRefused(422, "number_too_long", "")
    if not JURISDICTION_MIN <= len(jurisdiction) <= JURISDICTION_MAX:
        raise ClaimRefused(422, "jurisdiction", "")
    key = license_key(number)
    if not key:
        raise ClaimRefused(422, "no_letters_or_digits", "")
    now = now_utc()
    same = await check_new_claim(db, user["id"], jurisdiction, key, now)
    row = new_credential(provider=user, kind=kind, credential_label=KIND_NAMES[kind], issuer=None,
                         jurisdiction=jurisdiction, license_number=number, claimed_expires_at=None, now=now)
    row["source"] = SOURCE_SIGNUP
    row.update(renewal_fields(row["id"], same, now))
    await db[COLLECTION].insert_one(dict(row))
    from core import audit
    await audit.record(action="provider_credential.claimed", user=user, request=request,
                       resource_type="provider_credential", resource_id=row["id"],
                       metadata={"kind": kind, "jurisdiction": jurisdiction, "source": SOURCE_SIGNUP})
    return row


def _went_to_waiting(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The history entry that last put the claim in the queue: its claim, an answer or a reopen."""
    for entry in reversed(row.get("history") or []):
        if entry.get("to") == PENDING_REVIEW:
            return entry
    return None


def answered(row: Dict[str, Any]) -> bool:
    """Whether the provider has ever answered a decline on this row (such a claim can't be withdrawn)."""
    return any(entry.get("event") == EVENT_ANSWERED for entry in row.get("history") or [])


def waits_on_answer(row: Dict[str, Any]) -> bool:
    """Whether the claim is in the queue because its provider answered a decline."""
    entry = _went_to_waiting(row) if row.get("status") == PENDING_REVIEW else None
    return bool(entry) and entry.get("event") == EVENT_ANSWERED


def declined_by(row: Dict[str, Any]) -> Optional[str]:
    """Who made the decline a waiting answer answers: they don't decide it (Q24-3). None when no answer waits."""
    if not waits_on_answer(row):
        return None
    seen_answer = False
    for entry in reversed(row.get("history") or []):
        if not seen_answer:
            seen_answer = entry.get("event") == EVENT_ANSWERED
        elif entry.get("event") == "reject":
            return entry.get("actor_user_id")
    return None


def epoch_start(rows: Iterable[Dict[str, Any]]) -> str:
    """When this licence number's current answer epoch began: its latest check (verify or reinstate) or reopen on any
    row, as a pc.iso string ("" before the first). The answer is once per epoch, so a renewal declined after a check,
    or a claim declined after a reopen, gets its own."""
    latest = ""
    for row in rows:
        for entry in row.get("history") or []:
            if entry.get("event") in EPOCH_EVENTS and (entry.get("at") or "") > latest:
                latest = entry["at"]
    return latest


def answer_used(rows: Iterable[Dict[str, Any]]) -> bool:
    """Whether this licence number's one answer is used in its current epoch: read from the rows' own histories, so
    it is true exactly when an answer was recorded since the latest check or reopen."""
    rows = list(rows)
    since = epoch_start(rows)
    return any(entry.get("event") == EVENT_ANSWERED and (entry.get("at") or "") > since
               for row in rows for entry in row.get("history") or [])


def number_lock_id(provider_user_id: Optional[str], jurisdiction: Optional[str], key: Optional[str]) -> str:
    """The id of a licence number's row in ANSWERS: what every answer and reopen of that number writes inside its
    transaction, so that of two sent together one commits and the other is run again against what it left."""
    return f"{provider_user_id}:{jurisdiction}:{key}"


def sibling_on_record(row: Dict[str, Any], rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None) -> bool:
    """Whether another row of this licence number is waiting, verified, suspended or revoked: the states that refuse a
    new claim (DUPLICATE_BLOCKING, ADVERSE_BLOCKING). A declined row beside one is neither answered nor reopened:
    that other row is the record (rows main stored before a declined number stopped being claimable again)."""
    blocking = set(DUPLICATE_BLOCKING) | set(ADVERSE_BLOCKING)
    return any(other.get("id") != row.get("id") and effective_status(other, now) in blocking for other in rows)


def renewal_fields(row_id: Optional[str], rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None
                   ) -> Dict[str, Any]:
    """What a claim going (back) to review carries when another row of its licence number has expired: the rows it
    renews, and their restrictions, which carry forward unless the reviewer explicitly clears them. Nothing when none
    has expired. One calculation for a new claim, an answer and a reopen."""
    expired = [r for r in rows if r.get("id") != row_id and effective_status(r, now) == "expired"]
    if not expired:
        return {}
    return {"renewal_of": sorted(r["id"] for r in expired),
            "prior_restrictions": sorted({x for r in expired for x in (r.get("restrictions") or [])})}


def decline_state(row: Dict[str, Any], rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None
                  ) -> Optional[str]:
    """What a declined claim allows its provider, given every row of its licence number: one answer, nothing more
    once it is used (final), or "answered" while that answer waits. None for a claim that is neither declined nor
    answered and waiting, and for a declined row beside another record of the number."""
    rows = list(rows)
    if row.get("status") == REJECTED:
        if sibling_on_record(row, rows, now):
            return None
        return DECLINE_FINAL if answer_used(rows) else DECLINE_ANSWERABLE
    return DECLINE_ANSWERED if waits_on_answer(row) else None


def decline_states(rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None) -> Dict[str, Optional[str]]:
    """``decline_state`` by id, for all the rows of one or more providers (every row of each licence number)."""
    groups: Dict[Any, List[Dict[str, Any]]] = {}
    rows = list(rows)
    for row in rows:
        groups.setdefault((row.get("provider_user_id"), row.get("jurisdiction"), row.get("license_key")), []).append(row)
    return {row.get("id"): decline_state(
        row, groups[(row.get("provider_user_id"), row.get("jurisdiction"), row.get("license_key"))], now)
        for row in rows}


# Founder Q24-2, 15 Nov 2026 ("Q24-2 3"): a waiting check is overdue after 3 working days (core/working_days).
OVERDUE_WORKING_DAYS = 3


def waiting_instant(row: Dict[str, Any]) -> Optional[datetime]:
    """When a claim went (back) to waiting, or None when the stored value can't be read: a bad value never breaks the
    queue or the daily notice (as ``effective_status`` guards its own read)."""
    value = row.get("waiting_since") or row.get("created_at")
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return parse_instant(value)
    except (ValueError, TypeError):
        return None


def queue_age(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """How long a pending claim has waited for review: since ``waiting_since`` (set when it goes back to waiting) or its
    ``created_at``, in working days. Nothing for a claim that isn't waiting."""
    from core import working_days
    if row.get("status") != PENDING_REVIEW:
        return {"waiting_since": None, "working_days_waiting": None, "overdue": False}
    since = row.get("waiting_since") or row.get("created_at")
    start, current = waiting_instant(row), now or now_utc()
    return {"waiting_since": iso(start) if start else since,
            "working_days_waiting": working_days.working_days_between(start, current) if start else None,
            "overdue": bool(start) and working_days.is_overdue(start, current, OVERDUE_WORKING_DAYS)}


def owner_view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """The provider's own view: everything except reviewer identities."""
    verification = row.get("verification") or None
    out = {k: v for k, v in row.items() if k != "_id"}
    out["effective_status"] = effective_status(row, now)
    out["verification"] = ({k: verification.get(k) for k in (
        "reviewed_at", "source", "authority_status_seen", "identity_match")} if verification else None)
    out["verification_history"] = [{k: v.get(k) for k in ("reviewed_at", "source", "authority_status_seen",
                                                          "identity_match", "expires_at")}
                                   for v in row.get("verification_history") or []]
    # A reopen's reason is the super admin's own note and stays with the reviewers.
    out["history"] = [{k: (None if k == "reason" and h.get("event") == EVENT_REOPENED else h.get(k))
                       for k in ("at", "event", "from", "to", "reason")}
                      for h in row.get("history") or []]
    return out


def reviewer_view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "_id"}
    out["effective_status"] = effective_status(row, now)
    out["account_deleted"] = account_deleted(row)   # a kept record of a deleted account: read, never decided
    return out


# ---- a deleted account's records (board #1708; the lead's ruling and the Founder's PV-1, both 24 Nov 2026) ----
# A licence check is a record of a check: FD-2026-09-20-01 AT-10 ("Identity, source, status/restrictions, verifier,
# and timestamp are retained and reviewable") and the register's seven-year legal class. When the provider's account
# is deleted each row is kept, minimised to KEPT_AFTER_DELETION, and stamped; core/retention removes it seven years
# after the stamp (LEGAL_RECORD_COLLECTIONS, on RETENTION_FROM). A living account's rows carry no stamp, so the
# retention job never selects them.
DELETED_AT = "provider_deleted_at"
RETENTION_FROM = "retention_from"
# core.provider_booking_requests.COLLECTION (that module imports this one, so the name is repeated here). Each
# booking request keeps a copy of the provider's summary as it read when the owner asked, and shows it to them.
BOOKING_REQUESTS = "provider_booking_requests"
EVENT_ACCOUNT_DELETED = "account_deleted"
ACCOUNT_DELETED_REASON = "The provider's account was deleted."
ACCOUNT_DELETED_REFUSAL = "This provider's account was deleted, so this record is kept and can't be decided or reopened."
ACCOUNT_DELETED_ANSWER_REFUSAL = "This account was deleted, so this decline can't be answered."   # to the provider
# The Founder, PV-1 (saved 2026-11-24T05:27:43Z): "PV-1 keep it for 7 years after deletion, then remove it"; the
# option's text: "Kept: the licence number, the issuing body, the decision, who decided and when, and the status
# history. Everything else on the record is removed. Only platform credential reviewers can read it, and the privacy
# policy says so". The lead's ruling on it, 24 Nov 2026: the kept record is cut to that sentence. AT-10 and the
# directive's Credential row describe a credential while the account lives, and still apply there.
# - The sentence: ``license_number``, ``issuer``, ``status``, and ``history`` with each event's time, actor, from, to
#   and reason (KEPT_IN_HISTORY).
# - Three reasoned additions: ``kind`` (which credential it was); ``jurisdiction`` and ``license_key`` (a licence
#   number is only unique within a jurisdiction, and together they are what another account's claim is matched on).
# - What makes it a record: its id, the tombstoned account's id, the revision, the timestamps and the two stamps.
# Removed with everything else: restrictions, expiry, the verification evidence, what the provider typed (the
# credential's label and their own words in the history). This is an allowlist: a field added later is not kept.
KEPT_AFTER_DELETION = frozenset({
    "id", "provider_user_id", "kind", "issuer", "jurisdiction", "license_number", "license_key", "status", "history",
    "revision", "created_at", "updated_at", DELETED_AT, RETENTION_FROM})
KEPT_IN_HISTORY = ("at", "event", "actor_user_id", "from", "to", "reason")


def account_deleted(row: Dict[str, Any]) -> bool:
    return bool(row.get(DELETED_AT))


async def deleted_provider_ids(db, provider_user_ids: Iterable[Optional[str]]) -> set:
    """Which of these providers' accounts are deleted (as ``provider_account_deleted``, for many at once)."""
    ids = sorted({i for i in provider_user_ids if i})
    if not ids:
        return set()
    rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "account_status": 1}).to_list(len(ids))
    return {r["id"] for r in rows if str(r.get("account_status") or "").strip().lower() == "deleted"}


async def provider_account_deleted(db, provider_user_id: Optional[str]) -> bool:
    """Whether this provider's account is deleted, read from the account itself: true before its records are closed
    too (a closing step that failed, an account a legal hold keeps the hourly pass away from, a row written while
    the account was being deleted). A record with no account row reads as a living account's."""
    if not provider_user_id:
        return False
    owner = await db.users.find_one({"id": provider_user_id}, {"_id": 0, "account_status": 1})
    return str((owner or {}).get("account_status") or "").strip().lower() == "deleted"


def removed_at_deletion(row: Dict[str, Any]) -> List[str]:
    """The fields of this row that deletion removes: everything not named in KEPT_AFTER_DELETION."""
    return sorted(k for k in row if k != "_id" and k not in KEPT_AFTER_DELETION)


# A withdrawal is the provider's own act and its reason their own words, so that reason goes; an answer's evidence
# and source are not among the kept keys at all. A reviewer's reason is the decision's and stays.
_PROVIDERS_OWN_EVENTS = ("withdrawn",)


def history_after_deletion(history: Optional[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The status history as deletion keeps it: every event, with only KEPT_IN_HISTORY, and without the reason of an
    event that is the provider's own."""
    kept = []
    for entry in history or []:
        event = {k: entry[k] for k in KEPT_IN_HISTORY if k in entry}
        if entry.get("event") in _PROVIDERS_OWN_EVENTS:
            event.pop("reason", None)
        kept.append(event)
    return kept


async def close_for_deleted_account(db, provider_user_id: str, *, at: str) -> int:
    """Close a deleted provider's credential records and return how many rows it closed. ``at`` is when the account
    was deleted (a pc.iso string): the seven years run from it, whenever this is run.

    Each row not yet closed is stamped and minimised; a claim still waiting is withdrawn, with a history entry that
    says why, so it is never decided. Each write is fenced on the revision it read: a row that changed in between (a
    decision, a reopen or an answer already under way) is read again and closed as it then stands. The number's own
    rows in ANSWERS hold nothing a check rests on and are removed, and the copy of the summary on the provider's
    booking requests is emptied. Safe to run again: a closed row is not touched twice."""
    closed = 0
    still_open = {"provider_user_id": provider_user_id, DELETED_AT: None}
    # Every answer, decision and reopen fences its write on the revision it read. Moving each open row's revision
    # first means a write that read a row before the deletion matches nothing afterwards, even if the rest of this
    # close then fails and the row stays unstamped until the hourly pass.
    await db[COLLECTION].update_many(still_open, {"$inc": {"revision": 1}})
    for _ in range(5):
        rows = await db[COLLECTION].find(still_open).to_list(None)
        if not rows:
            break
        for row in rows:
            history = history_after_deletion(row.get("history"))
            changes: Dict[str, Any] = {DELETED_AT: at, RETENTION_FROM: at, "updated_at": at}
            if row.get("status") == PENDING_REVIEW:
                changes["status"] = WITHDRAWN
                history.append({"at": at, "event": EVENT_ACCOUNT_DELETED, "actor_user_id": None,
                                "from": PENDING_REVIEW, "to": WITHDRAWN, "reason": ACCOUNT_DELETED_REASON})
            changes["history"] = history
            update: Dict[str, Any] = {"$set": changes, "$inc": {"revision": 1}}
            gone = removed_at_deletion(row)
            if gone:
                update["$unset"] = {name: "" for name in gone}
            result = await db[COLLECTION].update_one(
                {"_id": row["_id"], DELETED_AT: None, "revision": row.get("revision")}, update)
            closed += int(getattr(result, "modified_count", 0) or 0)
    else:
        if await db[COLLECTION].count_documents(still_open):
            # Rows kept changing under it: the caller records the step as unfinished and the hourly pass tries again.
            raise RuntimeError("provider credential records kept changing while the account was being closed")
    await db[ANSWERS].delete_many({"provider_user_id": provider_user_id})
    # An owner's delivered notice of such a request stays, without the label the provider typed (imported here: that
    # module imports this one). It reads the request's stored warning, so it runs before that is emptied.
    from core import provider_booking_requests
    await provider_booking_requests.forget_credential_labels(db, provider_user_id)
    # The copy of the summary on each booking request (``credentials_at_request``, and the warning made from it) is
    # what barns and owners were shown: it is emptied, and the request itself stays as the owner's history.
    await db[BOOKING_REQUESTS].update_many(
        {"provider_user_id": provider_user_id},
        {"$set": {"credentials_at_request": summary([]), "credential_warning": []}})
    return closed


def export_view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """A provider's own export of one credential: what their card shows (owner_view, no reviewer named), plus what
    they wrote in each answer, which the card's history leaves out and the row itself holds only for the latest."""
    out = owner_view(row, now)
    out["history"] = [
        {**shown, **({k: raw.get(k) for k in ("evidence", "source")} if raw.get("event") == EVENT_ANSWERED else {})}
        for shown, raw in zip(out["history"], row.get("history") or [])]
    return out


def summary(rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None) -> Dict[str, Any]:
    """What another party may see about a provider's credentials.

    One item per credential, with no overall "verified" flag (AT-12).
    Withdrawn and rejected claims are left out; an empty list means unknown,
    never unverified. Adverse states stay listed. No number, evidence or
    reviewer.
    """
    current = now or now_utc()
    items: List[Dict[str, Any]] = []
    for row in rows:
        if account_deleted(row):
            continue   # a deleted account's kept record is for platform reviewers only
        state = effective_status(row, current)
        if state in (WITHDRAWN, REJECTED, EFFECTIVE_UNKNOWN):
            continue
        item = {k: row.get(k) for k in SUMMARY_FIELDS}
        item["status"] = state
        item["self_reported_only"] = state == EFFECTIVE_PENDING
        item["restricted"] = bool(row.get("restrictions")) and row.get("status") == VERIFIED
        item["expires_at"] = row.get("expires_at") if row.get("status") in (VERIFIED, SUSPENDED) else None
        items.append(item)
    items.sort(key=lambda i: (i.get("kind") or "", i.get("jurisdiction") or "", i.get("id") or ""))
    return {"credentials": items, "on_record": bool(items),
            "adverse": any(i["status"] in ADVERSE for i in items)}


async def summary_for(db, provider_user_id: Optional[str], now: Optional[datetime] = None) -> Dict[str, Any]:
    if not provider_user_id:
        return summary([], now)
    if await provider_account_deleted(db, provider_user_id):
        return summary([], now)   # deleted, whether or not its records are closed yet (CodeRabbit on #1711)
    rows = await db[COLLECTION].find(
        {"provider_user_id": provider_user_id, "status": {"$nin": list(HIDDEN_FROM_SUMMARY)}, DELETED_AT: None},
        {"_id": 0}).sort("created_at", 1).to_list(None)
    return summary(rows, now)

