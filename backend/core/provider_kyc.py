"""core/provider_kyc.py — payout eligibility for individual Connected Accounts (KYC-1).

Founder decision, 8 Sep 2026 (expanded launch scope, item 3): individual
provider Connected Accounts are launch-required, with a payout-eligibility
status, onboarding visibility, an admin review/override path, and step-up
verification handling. This module is the KYC-1 slice of
docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md: the seven-state
``payout_eligibility`` object on the user row, its derivation from Stripe's
``account.updated`` payload, the redaction of Stripe requirements to field
names, step-up notification queueing under the staged-automation policy,
and the admin hold that can only narrow, never widen.

Where it plugs in:

* the three onboarding/webhook routers (service-provider payments, trainer
  packages) call ``apply_account_update`` from their ``account.updated``
  branch instead of writing the four-value status alone;
* their status endpoints return ``eligibility_view``;
* their checkout paths call ``checkout_block_reason`` so an ``admin_hold``
  refuses payment with 409 whatever Stripe says, while money movement is
  never paused by EquineSync ahead of Stripe (checkout continues while
  Stripe has payouts enabled);
* routes/admin_billing_actions.py hosts the roster, detail, review, and
  override routes (platform billing authority), each writing the
  ``billing_actions`` ledger and the audit trail.

The four-value ``stripe_connect_status`` is still written (derived from the
same Stripe fields, exactly as ``connect_status_from_account`` always did)
so nothing that reads it breaks.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException

import email_look
from core import audit
from core.provider_payments import (
    CONNECT_STATUS_ACTIVE,
    CONNECT_STATUS_NOT_STARTED,
    connect_status_from_account,
)

logger = logging.getLogger(__name__)

# --- the seven states --------------------------------------------------------

NOT_STARTED = "not_started"
ONBOARDING = "onboarding"
PENDING_VERIFICATION = "pending_verification"
ELIGIBLE = "eligible"
RESTRICTED = "restricted"
ADMIN_HOLD = "admin_hold"
DISABLED = "disabled"

STATUSES = (NOT_STARTED, ONBOARDING, PENDING_VERIFICATION, ELIGIBLE, RESTRICTED, ADMIN_HOLD, DISABLED)

# Admin override verbs. Deliberately no "clear", "approve", or "eligible":
# an override can hold or lift a hold, never mark an account eligible when
# Stripe says it is not.
OVERRIDE_HOLD = "hold"
OVERRIDE_LIFT = "lift"
OVERRIDE_ACTIONS = (OVERRIDE_HOLD, OVERRIDE_LIFT)

REVIEW_OUTCOMES = ("cleared", "needs_follow_up", "escalate")

# Reminder offsets before a Stripe deadline, in days (architecture §3.4).
REMINDER_OFFSETS_DAYS = (7, 1)

HISTORY_LIMIT = 30
NEXT_ACTION_BY_STATUS = {
    NOT_STARTED: "start_onboarding",
    ONBOARDING: "finish_onboarding",
    PENDING_VERIFICATION: "complete_verification",
    ELIGIBLE: "none",
    RESTRICTED: "complete_verification",
    ADMIN_HOLD: "contact_support",
    DISABLED: "contact_support",
}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def external_notifications_enabled() -> bool:
    """Staged automation (cutover plan §4.5): externally visible provider
    notifications are off at cutover. In-app inbox rows are always written;
    email leaves the building only when this is true."""
    return os.environ.get("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", "").lower() in ("1", "true", "yes")


# --- redaction -------------------------------------------------------------------

def _names(values: Any) -> List[str]:
    """Stripe requirement lists are field names ("individual.dob.day"); keep
    them, drop anything that is not a plain string, dedupe, sort."""
    out = []
    for v in values or []:
        if isinstance(v, str) and v and v not in out:
            out.append(v)
    return sorted(out)


def redact_requirements(account_obj: Dict[str, Any]) -> Dict[str, Any]:
    """Everything the eligibility object keeps from Stripe's ``requirements``:
    field NAMES and error CODES only. Never a value, never Stripe's free-text
    ``reason`` for an error, never a person's data."""
    req = account_obj.get("requirements") or {}
    if not isinstance(req, dict):
        req = {}
    errors = []
    for err in req.get("errors") or []:
        if not isinstance(err, dict):
            continue
        entry = {"requirement": err.get("requirement") if isinstance(err.get("requirement"), str) else None,
                 "code": err.get("code") if isinstance(err.get("code"), str) else None}
        if entry["requirement"] or entry["code"]:
            errors.append(entry)
    deadline = req.get("current_deadline")
    if isinstance(deadline, (int, float)) and deadline > 0:
        deadline_iso: Optional[str] = iso(datetime.fromtimestamp(int(deadline), tz=timezone.utc))
    elif isinstance(deadline, str) and deadline:
        parsed = parse_iso(deadline)
        deadline_iso = iso(parsed) if parsed else None
    else:
        deadline_iso = None
    disabled_reason = req.get("disabled_reason")
    return {
        "currently_due": _names(req.get("currently_due")),
        "past_due": _names(req.get("past_due")),
        "eventually_due": _names(req.get("eventually_due")),
        "pending_verification": _names(req.get("pending_verification")),
        "errors": errors,
        "disabled_reason": disabled_reason if isinstance(disabled_reason, str) and disabled_reason else None,
        "current_deadline": deadline_iso,
    }


# --- derivation -------------------------------------------------------------------

def derive_status(account_obj: Optional[Dict[str, Any]]) -> str:
    """The Stripe-derived state (never ``admin_hold``, which is ours).

    Order matters and follows §3.3 of the architecture doc:
      1. no account            -> not_started
      2. rejected by Stripe    -> disabled
      3. onboarding unfinished -> onboarding
      4. Stripe paused it      -> restricted (disabled_reason set, or past_due)
      5. still verifying       -> pending_verification (currently_due, or
                                  charges/payouts not both enabled yet)
      6. otherwise             -> eligible
    """
    if not account_obj or not account_obj.get("id"):
        return NOT_STARTED
    req = redact_requirements(account_obj)
    reason = (req["disabled_reason"] or "").lower()
    if reason.startswith("rejected") or account_obj.get("deleted") is True:
        return DISABLED
    if not account_obj.get("details_submitted"):
        return ONBOARDING
    if reason or req["past_due"]:
        return RESTRICTED
    both_enabled = bool(account_obj.get("charges_enabled")) and bool(account_obj.get("payouts_enabled"))
    if req["currently_due"] or not both_enabled:
        return PENDING_VERIFICATION
    return ELIGIBLE


def reasons_for(req: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    if req.get("disabled_reason"):
        reasons.append(f"disabled_reason:{req['disabled_reason']}")
    for name in req.get("past_due") or []:
        reasons.append(f"past_due:{name}")
    for name in req.get("currently_due") or []:
        reasons.append(f"currently_due:{name}")
    return reasons


def build_eligibility(account_obj: Optional[Dict[str, Any]], *, existing: Optional[Dict[str, Any]] = None,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
    """Build the ``payout_eligibility`` object from a Stripe Account object,
    carrying forward an admin hold and history from ``existing``."""
    current = now or now_utc()
    existing = existing or {}
    req = redact_requirements(account_obj or {})
    stripe_status = derive_status(account_obj)
    hold = existing.get("admin_hold") if isinstance(existing.get("admin_hold"), dict) else None
    hold_active = _hold_active(hold, current)
    status = ADMIN_HOLD if hold_active else stripe_status
    return {
        "status": status,
        "stripe_status": stripe_status,
        "reasons": reasons_for(req),
        "currently_due": req["currently_due"],
        "past_due": req["past_due"],
        "eventually_due": req["eventually_due"],
        "pending_verification": req["pending_verification"],
        "errors": req["errors"],
        "disabled_reason": req["disabled_reason"],
        "current_deadline": req["current_deadline"],
        "charges_enabled": bool((account_obj or {}).get("charges_enabled")),
        "payouts_enabled": bool((account_obj or {}).get("payouts_enabled")),
        "details_submitted": bool((account_obj or {}).get("details_submitted")),
        "stripe_snapshot_at": iso(current),
        "admin_hold": hold,
        "last_admin_action_id": existing.get("last_admin_action_id"),
        "reminders_sent": list(existing.get("reminders_sent") or []),
        "history": list(existing.get("history") or []),
    }


def _hold_active(hold: Optional[Dict[str, Any]], now: datetime) -> bool:
    if not hold or not hold.get("active"):
        return False
    expires = parse_iso(hold.get("expires_at"))
    if expires and expires <= now:
        return False
    return True


def effective_status(elig: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> str:
    """The status right now, with an expired hold treated as lifted."""
    if not elig:
        return NOT_STARTED
    if _hold_active(elig.get("admin_hold"), now or now_utc()):
        return ADMIN_HOLD
    return elig.get("stripe_status") or elig.get("status") or NOT_STARTED


def checkout_block_reason(user_row: Optional[Dict[str, Any]], *, now: Optional[datetime] = None) -> Optional[str]:
    """Why a payment to this payee must be refused, or None.

    Money movement is never paused by EquineSync ahead of Stripe: while the
    four-value status is ``active`` (charges and payouts enabled) checkout
    continues even mid step-up. Only an admin hold blocks on our side.
    """
    row = user_row or {}
    if not row.get("stripe_connect_account_id") or row.get("stripe_connect_status") != CONNECT_STATUS_ACTIVE:
        return "This provider has not completed payment onboarding yet."
    if effective_status(row.get("payout_eligibility"), now) == ADMIN_HOLD:
        # The payer reads this. A hold refuses new payments; it does not stop the payee's payouts.
        return "This provider can't take new payments while EquineSync reviews the account."
    return None


# --- views -----------------------------------------------------------------------

def eligibility_view(user_row: Optional[Dict[str, Any]], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Provider-facing projection: status, what is outstanding, the next
    action, and which Account Link type the onboarding route will mint."""
    row = user_row or {}
    elig = row.get("payout_eligibility") or {}
    if not row.get("stripe_connect_account_id"):
        status = NOT_STARTED
    else:
        status = effective_status(elig, now) if elig else ONBOARDING
    hold = elig.get("admin_hold") if status == ADMIN_HOLD else None
    view = {
        "status": status,
        "stripe_status": elig.get("stripe_status") or (NOT_STARTED if status == NOT_STARTED else status),
        "reasons": list(elig.get("reasons") or []),
        "currently_due": list(elig.get("currently_due") or []),
        "past_due": list(elig.get("past_due") or []),
        "current_deadline": elig.get("current_deadline"),
        "charges_enabled": bool(elig.get("charges_enabled")),
        "payouts_enabled": bool(elig.get("payouts_enabled")),
        "details_submitted": bool(elig.get("details_submitted")),
        "next_action": NEXT_ACTION_BY_STATUS.get(status, "none"),
        "onboarding_link_type": onboarding_link_type(row),
        "onboarding_link_available": status not in (ADMIN_HOLD, DISABLED),
        "admin_hold": ({"active": True, "reason": hold.get("reason"), "expires_at": hold.get("expires_at")}
                       if hold else None),
        "stripe_snapshot_at": elig.get("stripe_snapshot_at"),
    }
    from core import finance_features
    if finance_features.enabled(finance_features.PAYEE_CONTINUITY):   # FF-33-R004 PR 2: the status in words
        view["words"] = status_words(status, elig)
    return view


# FF-33-R004 PR 2 (Q9 on #1670): the status in the payee's words, on every payout panel's read while
# FINANCE_FEATURES=payee_continuity is on. Stripe's next step comes only from what Stripe says (how many details it asks
# for and by when, whether it is still checking or reviewing); otherwise the Complete Verification page lists them.
# Checkout still needs charges and payouts both enabled (checkout_block_reason): where either is off, the words say so.
STATUS_LABELS = {
    NOT_STARTED: "Not Set Up",
    ONBOARDING: "Setup Unfinished",
    PENDING_VERIFICATION: "Pending",
    ELIGIBLE: "Verified",
    RESTRICTED: "Restricted",
    ADMIN_HOLD: "On Hold",
    DISABLED: "Closed by Stripe",
}
_STATUS_SUMMARIES = {
    NOT_STARTED: "Set up payouts with Stripe to take payments.",
    ONBOARDING: "Finish setting up with Stripe to take payments.",
    ELIGIBLE: "Stripe has verified this account.",
    ADMIN_HOLD: "Payments to this account are on hold by EquineSync; contact support.",
    DISABLED: "Stripe has closed this account to payments. Contact support.",
}
_UNDER_REVIEW = "under_review"            # Stripe's disabled_reason while it reviews the account


def _details_due(elig: Dict[str, Any]) -> str:
    """``1 more detail by Jan 5, 2027``: how many details Stripe asks for, and its deadline when it gave one."""
    count = len(set(elig.get("past_due") or []) | set(elig.get("currently_due") or []))
    text = f"{count} more detail{'' if count == 1 else 's'}"
    deadline = parse_iso(elig.get("current_deadline"))
    return f"{text} by {deadline:%b} {deadline.day}, {deadline.year}" if deadline else text


def status_words(status: str, elig: Optional[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    """The payee's words for this status: a label, one sentence with Stripe's next step, and, where the account can be
    paid at all, one about taking payments. Never a Stripe field name or Stripe's own text."""
    elig = elig or {}
    due = bool(elig.get("past_due") or elig.get("currently_due"))
    if status == PENDING_VERIFICATION:
        summary = (f"Stripe needs {_details_due(elig)}. Use Complete Verification to send them." if due
                   else "Stripe is checking the details you sent. Nothing is needed from you now.")
    elif status == RESTRICTED:
        if due:
            summary = (f"Stripe has restricted this account and needs {_details_due(elig)}. "
                       "Use Complete Verification to send them.")
        elif elig.get("disabled_reason") == _UNDER_REVIEW:
            summary = "Stripe has restricted this account while it reviews it. Nothing is needed from you now."
        else:
            summary = "Stripe has restricted this account. Use Complete Verification to see what Stripe needs."
    else:
        summary = _STATUS_SUMMARIES.get(status) or _STATUS_SUMMARIES[NOT_STARTED]
    payments = None
    if status in (PENDING_VERIFICATION, RESTRICTED, ELIGIBLE):
        if not elig.get("payouts_enabled"):
            payments = "Payouts are off, so new payments can't be taken until Stripe turns them back on."
        elif not elig.get("charges_enabled"):
            payments = ("Stripe has turned off payments to this account, so new payments can't be taken until it "
                        "turns them back on.")
        elif status != ELIGIBLE:
            payments = "You can still take payments meanwhile."
    return {"label": STATUS_LABELS.get(status, STATUS_LABELS[NOT_STARTED]), "summary": summary, "payments": payments}


def onboarding_link_type(user_row: Optional[Dict[str, Any]]) -> str:
    """``account_onboarding`` until Stripe has the details; ``account_update``
    for step-up verification afterwards (§3.4)."""
    elig = (user_row or {}).get("payout_eligibility") or {}
    return "account_update" if elig.get("details_submitted") else "account_onboarding"


async def save_new_account(collection, row_id: str, account_id: str,
                           fields: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Save an account just made at Stripe on a row that has none.

    Two onboarding requests at once each make one. The first saved is kept: a
    later one changes nothing on the row, and its request makes the link for the
    account the row names. The write names the row by ``_id``, so if two rows share
    an ``id`` the account cannot land on the one that is not read. Returns that
    row's account and eligibility, and the id of the account left unused at Stripe,
    if this was the later one.

    ``fields`` replaces the whole ``payout_eligibility``. That loses no payout hold
    only because the override route refuses a hold while the row has no account. If
    holds are ever allowed before that, this write must keep ``admin_hold``."""
    found = await collection.find_one({"id": row_id}, {"_id": 1})
    if found is not None:
        await collection.update_one({"_id": found.get("_id"), "id": row_id, "stripe_connect_account_id": {"$in": [None, ""]}},
                                    {"$set": {**fields, "stripe_connect_account_id": account_id}})
    row = await collection.find_one({"id": row_id}, {"_id": 0, "stripe_connect_account_id": 1, "payout_eligibility": 1}) or {}
    kept = row.get("stripe_connect_account_id")
    if kept == account_id:
        return row, None
    # Logged here because the audit row is written only once a link is made.
    logger.warning("connect onboarding left Stripe account %s unused", account_id)
    if not kept:
        raise HTTPException(409, "Payout onboarding could not be started. Try again.")
    return row, account_id


def admin_view(user_row: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    elig = user_row.get("payout_eligibility") or {}
    status = effective_status(elig, now) if user_row.get("stripe_connect_account_id") else NOT_STARTED
    return {
        "kind": "individual",
        "id": user_row.get("id"),
        "user_id": user_row.get("id"),
        "role": user_row.get("role"),
        "full_name": user_row.get("full_name"),
        "email": user_row.get("email"),
        "business_type": user_row.get("stripe_connect_business_type"),
        "stripe_connect_status": user_row.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
        "has_account": bool(user_row.get("stripe_connect_account_id")),
        "status": status,
        "stripe_status": elig.get("stripe_status"),
        "reasons": list(elig.get("reasons") or []),
        "current_deadline": elig.get("current_deadline"),
        "admin_hold": elig.get("admin_hold"),
        "stripe_snapshot_at": elig.get("stripe_snapshot_at"),
        "last_admin_action_id": elig.get("last_admin_action_id"),
    }


# --- inbox + email -----------------------------------------------------------------

async def notify_inbox(db, user_id: str, *, event_type: str, title: str, summary: str, resource_id: str,
                       now: datetime, category: str = "provider_kyc", stable_notice: bool = False,
                       stable_admission=None):
    """Legacy calls retain their shape/return. Stable mode requires a separately
    admitted current authority transaction; its acknowledgement is not commit.
    No production caller opts in until the complete Provider integration binds.
    """
    ts = iso(now)
    if stable_notice or stable_admission is not None:
        from core.provider_client_decision_commands import write_stable_inbox
        return await write_stable_inbox(db, admission=stable_admission, projection={
            "user_id": user_id, "event_id": resource_id, "event_type": event_type,
            "category": category, "title": title, "summary": summary,
            "task_id": None, "subject_horse_ids": [], "occurred_at": ts, "created_at": ts,
        })
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()),
        "user_id": user_id,
        "event_id": resource_id,
        "event_type": event_type,
        "category": category,
        "title": title,
        "summary": summary,
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": ts,
        "read_at": None,
        "created_at": ts,
    })


# FF-40-R007: what the email adapter answered, never more. "sent" means the
# provider accepted the send (its message id is kept); delivery to the inbox
# is not tracked here. Nothing else is recorded as sent: a dev-mode log line,
# a sandbox-refused recipient, a refusal and an unknown outcome each keep
# their own state, so an inbox row or a log entry is never read as delivery.
_MAILER_STATES = {
    "sent": "sent",
    "dev_logged": "not_dispatched_no_provider",
    "sandbox": "rejected_sandbox_recipient",
    "error": "rejected_by_provider",
    "unknown": "outcome_unknown",
}


def _requirement_cycle(elig: Dict[str, Any]) -> str:
    """A short stable id for one requirement cycle: what Stripe asks for and by
    when. A cleared-then-new cycle gets a different id, so one cycle's notice
    is never taken for another's."""
    due = sorted(set(elig.get("past_due") or []) | set(elig.get("currently_due") or []))
    material = json.dumps({"due": due, "deadline": elig.get("current_deadline")}, sort_keys=True)
    return hashlib.sha256(material.encode()).hexdigest()[:16]


async def _email(db, user_row: Dict[str, Any], *, event_type: str, subject: str, body: str, now: datetime,
                 action_id: Optional[str] = None) -> str:
    """Send through mailer.send when the staged-automation flag allows;
    otherwise record that it was withheld. Returns the adapter's state.

    ``action_id`` names the original action (the Stripe account and event
    this notice is about) so a withheld or unknown notice can be matched to
    it later without guessing."""
    log = {"id": str(uuid.uuid4()), "user_id": user_row.get("id"), "event_type": event_type,
           "action_id": action_id, "created_at": iso(now)}
    if not external_notifications_enabled():
        log["status"] = "withheld_staged_automation"
        await db.provider_kyc_notification_log.insert_one(log)
        return log["status"]
    to = user_row.get("email")
    if not to:
        log["status"] = "no_recipient"
        await db.provider_kyc_notification_log.insert_one(log)
        return log["status"]
    try:
        from mailer import send as send_email
        # C47 design row 17: a minor's notice copies their guardians, or is held with none.
        from core.minor_communication import notice_addresses, send_notice
        routed = await notice_addresses(db, user_id=user_row.get("id"), address=to, template="provider_kyc_notice",
                                        source={"kind": "provider_kyc", "id": action_id or event_type})
        if not routed["deliveries"]:
            log.update({"status": "held", "reason": routed["held"]})
            await db.provider_kyc_notification_log.insert_one(log)
            return log["status"]

        async def to_address(address):
            # preserve_ambiguity: a timeout after the provider may have accepted
            # is reported as unknown, not as a refusal that invites a resend.
            return await send_email(to=address, subject=subject, text=body,
                                    html=email_look.message(f"<p>{body}</p><p>— EquineSync</p>"), preserve_ambiguity=True)
        outcome = await send_notice(routed, to_address, accepted=lambda r: (r or {}).get("status") == "sent")
        result = outcome["result"]
        log["status"] = "failed" if (result or {}).get("raised") else _MAILER_STATES.get((result or {}).get("status"), "outcome_unknown")
        if log["status"] == "sent" and (result or {}).get("id"):
            log["provider_message_id"] = result["id"]
        if routed["deliveries"][1:]:   # more than one address: what the single status above does not say
            log.update({"copies_sent": len(outcome["reached"]), "own_copy_blocked": outcome["blocked"]})
    except Exception:
        logger.exception("provider kyc email failed for user=%s", user_row.get("id"))
        log["status"] = "failed"
    await db.provider_kyc_notification_log.insert_one(log)
    return log["status"]


def _describe_outstanding(elig: Dict[str, Any]) -> str:
    due = list(elig.get("past_due") or []) + list(elig.get("currently_due") or [])
    text = ", ".join(due[:6]) if due else "additional verification"
    if elig.get("current_deadline"):
        text += f" by {elig['current_deadline'][:10]}"
    return text


# --- the webhook entry point ------------------------------------------------------------

# Rows that carry a Connected Account: individuals (users) and, under KYC-2,
# practices. Each target names its collection, the metadata key Stripe
# carries back to us, and the audit/ledger id field.
_INDIVIDUAL_TARGET = {"collection": "users", "id_field": "user_id", "metadata_key": "equinesync_user_id",
                      "kind": "individual", "where": "Provider > Payments"}
_PRACTICE_TARGET = {"collection": "provider_practices", "id_field": "practice_id",
                    "metadata_key": "equinesync_practice_id", "kind": "practice",
                    "where": "Provider > Payments > Practice"}
# F-27-2 (Directive 27, 1 Oct 2026): barns carry an Express account too
# (`POST /billing/connect/onboarding-link`); until this target existed the
# barn webhook wrote only the legacy four-value status and no barn ever had
# a payout_eligibility object.
_BARN_TARGET = {"collection": "barns", "id_field": "barn_id", "metadata_key": "equinesync_barn_id",
                "kind": "barn", "where": "Billing > Payouts"}
TARGETS = (_INDIVIDUAL_TARGET, _PRACTICE_TARGET, _BARN_TARGET)
_BARN_RECIPIENT_ROLES = ("admin", "barn_owner", "barn_manager")


async def practice_recipients(db, practice: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Who is told about a practice account's step-up or deadline: the
    Authorized Representative on file (§3.4); if none, every active member
    who may manage the account (owner / authorized_representative). Only
    people whose own account is current are told (FF-26-R007)."""
    from core.account_memberships import principal_is_current
    rep = practice.get("authorized_representative") or {}
    if rep.get("user_id"):
        user = await db.users.find_one({"id": rep["user_id"]}, {"_id": 0})
        if principal_is_current(user):
            return [user]
    memberships = await db.provider_practice_memberships.find(
        {"practice_id": practice.get("id"), "status": "active",
         "role": {"$in": ["owner", "authorized_representative"]}}, {"_id": 0},
    ).to_list(100)
    out: List[Dict[str, Any]] = []
    for m in memberships:
        user = await db.users.find_one({"id": m.get("user_id")}, {"_id": 0})
        if principal_is_current(user) and user.get("id") not in {u.get("id") for u in out}:
            out.append(user)
    return out


async def barn_recipients(db, barn: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Who is told about a barn account's step-up or deadline: the barn's
    active admins, owners and managers (the roles that may run onboarding),
    home barn or by membership."""
    from core.barn_members import member_ids
    ids = await member_ids(db, barn.get("id"), _BARN_RECIPIENT_ROLES)
    rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0}).to_list(len(ids)) if ids else []
    return list({row["id"]: row for row in rows}.values())


async def recipients_for(db, target: Dict[str, Any], row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Who is told about this account: the individual, the practice's
    representative or owners, or the barn's admins, owners and managers."""
    if target is _INDIVIDUAL_TARGET:
        return [row]
    if target is _BARN_TARGET:
        return await barn_recipients(db, row)
    return await practice_recipients(db, row)


async def resolve_account_target(db, account_obj: Dict[str, Any]):
    """Find the row that owns a Stripe Account: by stored account id first,
    then by the metadata we stamped at creation, for a row that has no account
    yet. A row that names another account is not this one's: two onboarding
    requests at once leave an unused account at Stripe, and its updates change
    nothing here. Individuals are checked before practices. Returns (target,
    row, recipients) or None."""
    account_id = account_obj.get("id")
    metadata = account_obj.get("metadata") or {}
    for target in TARGETS:
        coll = db[target["collection"]]
        row = await coll.find_one({"stripe_connect_account_id": account_id}, {"_id": 0})
        if not row:
            meta_id = (metadata.get(target["metadata_key"]) or "").strip()
            if meta_id:
                row = await coll.find_one({"id": meta_id}, {"_id": 0})
                if row and row.get("stripe_connect_account_id"):
                    row = None
        if row:
            recipients = await recipients_for(db, target, row)
            return target, row, recipients
    return None


def _audit_barn_id(target: Dict[str, Any], row: Dict[str, Any]) -> Optional[str]:
    return row.get("id") if target is _BARN_TARGET else row.get("barn_id")


class StaleSnapshot(Exception):
    """A newer write reached the row while this snapshot was being read; nothing was written."""


_ANY = object()
# How many times an update is built in all, when admin actions keep landing while it is being worked out.
ACCOUNT_UPDATE_TRIES = 3


async def apply_account_update(db, account_obj: Dict[str, Any], *, now: Optional[datetime] = None,
                               request=None, source: str = "stripe.account.updated",
                               expected_updated_at: Any = _ANY,
                               expected_admin_action_id: Any = _ANY) -> Optional[Dict[str, Any]]:
    """Write the eligibility object (and the legacy four-value status) for
    the row that owns this Connected Account — a user (KYC-1) or a practice
    (KYC-2). Returns the stored object, or None when nothing carries the
    account.

    Step-up (§3.4): when requirements become currently due, or a deadline
    appears, and the previous snapshot had neither, the provider (or the
    practice's Authorized Representative) is told in-app at once and by
    email when the staged-automation flag allows, and the audit trail
    records ``provider.kyc.step_up_required``. A move into ``restricted``
    or ``disabled`` is audited too. Idempotent: the same Stripe snapshot
    twice changes nothing and notifies nobody. ``source`` names what supplied
    the snapshot in the history (an operator's resync passes ``stripe.resync``).
    The write replaces the whole object, so it happens only while the row still
    carries the ``payout_eligibility.last_admin_action_id`` it was built from: a
    hold, lift or review placed since the read is never erased. It must also still
    name the same account, or none if it had none. If either moved, the row is
    read again and the update rebuilt over it, ``ACCOUNT_UPDATE_TRIES`` times in
    all, and then ``StaleSnapshot`` is raised (the webhooks answer 500, so Stripe
    sends the event again). Two Stripe updates racing each other do not refuse
    one another.
    A caller that names ``expected_updated_at`` or ``expected_admin_action_id``
    gets one try: the write happens only while the row still carries what was
    named (and, when no admin action was named, the one just read); otherwise
    ``StaleSnapshot`` is raised at once.
    Either way it is raised before anyone is notified or anything audited.
    """
    current = now or now_utc()
    account_id = account_obj.get("id")
    if not account_id:
        return None
    expected = expected_updated_at is not _ANY or expected_admin_action_id is not _ANY
    for _ in range(1 if expected else ACCOUNT_UPDATE_TRIES):
        resolved = await resolve_account_target(db, account_obj)
        if not resolved:
            return None
        target, row, recipients = resolved

        existing = row.get("payout_eligibility") or {}
        elig = build_eligibility(account_obj, existing=existing, now=current)
        legacy = connect_status_from_account(account_obj)

        previous_stripe_status = existing.get("stripe_status")
        previously_due = bool(existing.get("currently_due") or existing.get("past_due") or existing.get("current_deadline"))
        now_due = bool(elig["currently_due"] or elig["past_due"] or elig["current_deadline"])
        step_up = elig["details_submitted"] and now_due and not previously_due
        status_changed = previous_stripe_status != elig["stripe_status"]

        if status_changed:
            elig["history"] = (elig["history"] + [{
                "at": iso(current), "from": previous_stripe_status, "to": elig["stripe_status"],
                "source": source, "reasons": elig["reasons"],
            }])[-HISTORY_LIMIT:]
        if now_due and not previously_due:
            # A fresh requirement cycle: earlier reminders no longer apply.
            elig["reminders_sent"] = []

        match = {"id": row["id"], "stripe_connect_account_id": row.get("stripe_connect_account_id"),
                 "payout_eligibility.last_admin_action_id": (
            existing.get("last_admin_action_id") if expected_admin_action_id is _ANY else expected_admin_action_id)}
        if expected_updated_at is not _ANY:
            match["stripe_connect_updated_at"] = expected_updated_at
        written = await db[target["collection"]].update_one(
            match,
            {"$set": {
                "payout_eligibility": elig,
                "stripe_connect_status": legacy,
                "stripe_connect_updated_at": iso(current),
            }},
        )
        if written.matched_count == 1:
            break
    else:
        raise StaleSnapshot()
    ident = {target["id_field"]: row["id"]}
    if target is not _INDIVIDUAL_TARGET:
        ident["kind"] = target["kind"]
        ident["recipient_user_ids"] = [u.get("id") for u in recipients]

    if step_up:
        outstanding = _describe_outstanding(elig)
        subject_name = row.get("name") if target in (_PRACTICE_TARGET, _BARN_TARGET) else None
        prefix = f"{subject_name}: " if subject_name else ""
        deliveries = []
        for recipient in recipients:
            await notify_inbox(
                db, recipient["id"], event_type="provider.kyc.step_up_required",
                title="Payment verification needed",
                summary=(f"{prefix}Stripe needs {outstanding} to keep payouts active. "
                         f"Open {target['where']} to continue."),
                resource_id=account_id, now=current,
            )
            deliveries.append(await _email(
                db, recipient, event_type="provider.kyc.step_up_required",
                subject="EquineSync — payment verification needed",
                body=(f"{prefix}Stripe needs {outstanding} to keep EquineSync payouts active. "
                      f"Sign in and open {target['where']} to complete verification."),
                now=current, action_id=f"{account_id}:step_up:{_requirement_cycle(elig)}",
            ))
        await audit.record(
            action="provider.kyc.step_up_required", actor_role="system", barn_id=_audit_barn_id(target, row),
            request=request, resource_type="stripe_connect_account", resource_id=account_id,
            metadata={**ident, "status": elig["status"], "reasons": elig["reasons"],
                      "current_deadline": elig["current_deadline"],
                      "email": deliveries[0] if len(deliveries) == 1 else deliveries},
        )
    if status_changed and elig["stripe_status"] in (RESTRICTED, DISABLED):
        await audit.record(
            action=f"provider.kyc.{elig['stripe_status']}", actor_role="system", barn_id=_audit_barn_id(target, row),
            request=request, resource_type="stripe_connect_account", resource_id=account_id,
            metadata={**ident, "from": previous_stripe_status, "reasons": elig["reasons"],
                      "disabled_reason": elig["disabled_reason"]},
        )
    return elig


def initial_eligibility(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Stored the moment an Express account is created: onboarding, nothing
    known yet."""
    return build_eligibility({"id": "pending", "details_submitted": False}, now=now)


# --- admin actions -----------------------------------------------------------------------

def place_hold(elig: Dict[str, Any], *, reason: str, actor_id: str, action_id: str,
               expires_at: Optional[str], now: datetime) -> Dict[str, Any]:
    out = dict(elig)
    out["admin_hold"] = {"active": True, "reason": reason, "placed_by": actor_id, "placed_at": iso(now),
                         "expires_at": expires_at, "action_id": action_id}
    out["status"] = ADMIN_HOLD
    out["last_admin_action_id"] = action_id
    out["history"] = (list(elig.get("history") or []) + [{
        "at": iso(now), "from": elig.get("status"), "to": ADMIN_HOLD, "source": "admin.override.hold",
        "reasons": [reason], "action_id": action_id,
    }])[-HISTORY_LIMIT:]
    return out


def lift_hold(elig: Dict[str, Any], *, reason: str, actor_id: str, action_id: str, now: datetime) -> Dict[str, Any]:
    """Lifting restores the Stripe-derived status, whatever it is. It never
    makes an account eligible on its own."""
    out = dict(elig)
    prior = dict(elig.get("admin_hold") or {})
    prior.update({"active": False, "lifted_by": actor_id, "lifted_at": iso(now), "lift_reason": reason,
                  "lift_action_id": action_id})
    out["admin_hold"] = prior
    out["status"] = elig.get("stripe_status") or NOT_STARTED
    out["last_admin_action_id"] = action_id
    out["history"] = (list(elig.get("history") or []) + [{
        "at": iso(now), "from": ADMIN_HOLD, "to": out["status"], "source": "admin.override.lift",
        "reasons": [reason], "action_id": action_id,
    }])[-HISTORY_LIMIT:]
    return out


def override_change(updated: Dict[str, Any]) -> Dict[str, Any]:
    """What ``place_hold`` or ``lift_hold`` changed, and nothing else it copied: Stripe's
    fields may move between an override's read and its write, and stay as they are."""
    return {k: updated[k] for k in ("admin_hold", "status", "last_admin_action_id")} | {"entry": updated["history"][-1]}


def override_update(change: Dict[str, Any]) -> Dict[str, Any]:
    """The MongoDB update that writes an ``override_change`` onto an existing eligibility object."""
    return {"$set": {f"payout_eligibility.{k}": change[k] for k in ("admin_hold", "status", "last_admin_action_id")},
            "$push": {"payout_eligibility.history": {"$each": [change["entry"]], "$slice": -HISTORY_LIMIT}}}


# --- reminders ------------------------------------------------------------------------------

async def run_provider_kyc_reminder_tick(db, *, now: Optional[datetime] = None,
                                         offsets_days: Iterable[int] = REMINDER_OFFSETS_DAYS) -> Dict[str, Any]:
    """Remind providers of an approaching Stripe deadline at each offset,
    once per offset per requirement cycle. In-app always; email only when
    the staged-automation flag allows. Individuals and practices alike (a
    practice's reminder goes to its Authorized Representative). Shared by
    the manual admin endpoint and any future loop, so neither can drift."""
    current = now or now_utc()
    stats = {"scanned": 0, "reminded": 0}
    sent: List[Dict[str, Any]] = []
    for target in TARGETS:
        rows = await db[target["collection"]].find(
            {"payout_eligibility.current_deadline": {"$ne": None}}, {"_id": 0},
        ).to_list(10_000)
        for row in rows:
            elig = row.get("payout_eligibility") or {}
            deadline = parse_iso(elig.get("current_deadline"))
            if not deadline or effective_status(elig, current) not in (PENDING_VERIFICATION, RESTRICTED):
                continue
            stats["scanned"] += 1
            # F-27-2 follow-up (1 Oct 2026): barns reminded like practices, not
            # routed through practice membership where a barn has none.
            recipients = await recipients_for(db, target, row)
            prefix = f"{row.get('name')}: " if target in (_PRACTICE_TARGET, _BARN_TARGET) and row.get("name") else ""
            already = set(elig.get("reminders_sent") or [])
            remaining = deadline - current
            for days in sorted(offsets_days, reverse=True):
                key = f"{days}d"
                if key in already or remaining.total_seconds() > days * 86400 or remaining.total_seconds() <= 0:
                    continue
                outstanding = _describe_outstanding(elig)
                plural = "s" if days != 1 else ""
                deliveries = []
                for recipient in recipients:
                    await notify_inbox(
                        db, recipient["id"], event_type="provider.kyc.deadline_reminder",
                        title=f"Payment verification due in {days} day{plural}",
                        summary=f"{prefix}Stripe still needs {outstanding}. Open {target['where']} to finish.",
                        resource_id=row.get("stripe_connect_account_id") or row["id"], now=current,
                    )
                    deliveries.append(await _email(
                        db, recipient, event_type="provider.kyc.deadline_reminder",
                        subject=f"EquineSync — payment verification due in {days} day{plural}",
                        body=f"{prefix}Stripe still needs {outstanding}. Sign in and open {target['where']} to finish.",
                        now=current, action_id=(f"{row.get('stripe_connect_account_id') or row['id']}"
                                                f":deadline:{key}:{_requirement_cycle(elig)}"),
                    ))
                already.add(key)
                await db[target["collection"]].update_one(
                    {"id": row["id"]}, {"$set": {"payout_eligibility.reminders_sent": sorted(already)}})
                delivery = deliveries[0] if len(deliveries) == 1 else deliveries
                await audit.record(
                    action="provider.kyc.deadline_reminder", actor_role="system", barn_id=row.get("barn_id"),
                    resource_type="stripe_connect_account", resource_id=row.get("stripe_connect_account_id"),
                    metadata={target["id_field"]: row["id"], "offset_days": days,
                              "current_deadline": elig.get("current_deadline"), "email": delivery},
                )
                stats["reminded"] += 1
                sent.append({target["id_field"]: row["id"], "offset_days": days, "email": delivery})
    return {"stats": stats, "sent": sent, "external_notifications_enabled": external_notifications_enabled()}
