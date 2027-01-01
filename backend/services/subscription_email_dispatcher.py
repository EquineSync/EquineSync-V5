"""Phase 15.D — Subscription email dispatcher.

Consumes the `subscriptions.pending_emails` queue that Phase 15.B webhook
handlers populate via `$addToSet`. One pass scans every subscription with a
non-empty queue, sends each pending email through the existing `mailer.send`
layer, and **pulls the event key from the queue only once the email is final**
(sent, reached nobody, or held). Failures stay in the queue and get re-tried on the next pass; after
`MAX_ATTEMPTS` they're recorded as `permanent_failure` and pulled off the
queue so they stop blocking the rest.

Idempotency / audit model
-------------------------
Every send attempt writes a row to the `subscription_email_log` collection
keyed on `(subscription_id, event_key)`. Re-runs UPSERT the same row so a
re-delivery from Stripe (which re-adds the key via `$addToSet`) doesn't
inflate the attempt counter beyond the actual mailer calls. Status values:

    queued     — initial state when first observed
    sent       — a copy was handed to the provider (mailer answered status=sent), on this
                 pass or an earlier one; `sent_at` / `message_id` name the latest copy handed over
    failed     — mailer raised / returned an error; will retry (a row whose guardian copy was
                 handed over while the minor's own copy retries carries that send's
                 `sent_at` / `message_id`)
    permanent_failure — `MAX_ATTEMPTS` reached; key was pulled, no more retries
    held       — C47: a minor with no guardian who may receive it; key was pulled, no retry
    dev_logged — reached nobody: nothing was handed to the provider (no key, or a reserved test
                 address); key was pulled, no retry (FF-29-R007 PR 2)
    sandbox    — reached nobody: the provider's test mode refused the address (also when some
                 copies answered dev_logged); key was pulled, no retry (FF-29-R007 PR 2)

Rows written before FF-29-R007 PR 2 stay as written (no backfill): a dev_logged or sandbox
answer was then recorded as `sent`. Such a row has no `message_id`, but a missing id does not prove
it: a row whose guardian copy really went while the minor's own copy answered dev_logged was also
written `sent` without one.

Strict guardrails
-----------------
* Does NOT mutate `subscriptions` apart from `$pull`ing event keys on
  terminal status (sent / permanent_failure / held / dev_logged / sandbox). Stripe subscription state is
  owned by `subscriptions_webhook_handlers.py`.
* Brand name in all subject lines + template copy is **EquineSync**.
* Per-row try/except: one bad subscription cannot halt the loop.
* Never references the legacy `invoices` collection or Phase-9 mailers.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from core.dunning import REINSTATEMENT_FEE_CENTS
from core.entitlements import plan_by_code

logger = logging.getLogger("equinesync.subscription_emails")

# mailer.py contract (see backend/mailer.py::send):
#   live success      → {"status": "sent", "id": "<provider id>"}   handed to the provider
#   no RESEND_API_KEY → {"status": "dev_logged", "dev": True}       nothing handed over (a reserved
#                       test address answers the same)
#   sandbox-rejected  → {"status": "sandbox", "dev": True}          the provider's test mode refused it
#   live failure      → {"status": "error", "error": "<msg>"}
# FF-29-R007 PR 2: only "sent" reaches someone. dev_logged and sandbox reached nobody: when every copy
# not yet reached answered one of them and no copy was ever handed over, the row takes that status
# (sandbox when mixed), the key is pulled and nothing is retried; it is not a stuck email (lead, Q4: A).
SUCCESS_MAILER_STATUSES = frozenset({"sent"})
REACHED_NOBODY_STATUSES = frozenset({"dev_logged", "sandbox"})
# A row in one of these is final; the same key queued again is a new occurrence (the re-queue reset below).
TERMINAL_STATUSES = ("sent", "permanent_failure", "held", "dev_logged", "sandbox")

# Event keys we currently know how to render. 15.B webhook handlers enqueue
# the first three; core/dunning.py (G1 dunning engine) enqueues the five
# dunning_* keys as a subscription's staged nonpayment clock advances.
# Anything else is treated as an unknown key and pulled off the queue so it
# doesn't block forever.
KNOWN_EVENT_KEYS: List[str] = [
    "trial_will_end",
    "payment_succeeded",
    "payment_failed",
    "dunning_warning",
    "dunning_final_notice",
    "dunning_suspended_fee",
    "dunning_restricted",
    "dunning_restored",
]

MAX_ATTEMPTS = 5

# Subject lines — concierge-warm tone, but still recognizable as billing
# emails (per round-2 user direction).
SUBJECTS: Dict[str, str] = {
    "trial_will_end":        "EquineSync — your trial ends soon",
    "payment_succeeded":     "EquineSync — payment received, you're all set",
    "payment_failed":        "EquineSync — payment issue, please review",
    "dunning_warning":       "EquineSync — a quick note about your payment",
    "dunning_final_notice":  "EquineSync — your account will be suspended soon",
    "dunning_suspended_fee": "EquineSync — your account is suspended",
    "dunning_restricted":    "EquineSync — your account access is now restricted",
    "dunning_restored":      "EquineSync — you're all set again",
}

READ_ONLY_SUBJECT = "EquineSync — your account is read-only until payment"
READ_ONLY_TEMPLATE = "dunning_read_only"

TEMPLATES: Dict[str, str] = {
    "trial_will_end":        "subscription_trial_will_end",
    "payment_succeeded":     "subscription_payment_succeeded",
    "payment_failed":        "subscription_payment_failed",
    "dunning_warning":       "dunning_warning",
    "dunning_final_notice":  "dunning_final_notice",
    "dunning_suspended_fee": "dunning_suspended_fee",
    "dunning_restricted":    "dunning_restricted",
    "dunning_restored":      "dunning_restored",
}


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------

async def run_subscription_email_pass(
    db,
    mailer: Dict[str, Callable[..., Awaitable[Any]]],
    *,
    public_base_url: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, int]:
    """Process every subscription with a non-empty `pending_emails` queue.

    Args:
        db: motor / async pymongo database handle.
        mailer: ``{"send": send_fn, ...}`` — usually ``{"send": send_email,
            "render": render_email}`` from `mailer.py`. Tests pass an async
            mock here.
        public_base_url: optional override for the {subscription_url} link
            inserted into templates. Falls back to env
            ``PUBLIC_FRONTEND_URL`` then ``http://localhost:3000``.
        now: optional datetime override (tests).

    Returns:
        ``{"scanned": int, "sent": int, "failed": int, "permanent_failures":
        int, "unknown_pulled": int}``, plus ``held``, ``dev_logged`` and
        ``sandbox`` counts on a pass that had any (an email that reached
        nobody is never counted under ``sent``).
    """
    now = now or datetime.now(timezone.utc)
    base_url = (public_base_url or os.environ.get("PUBLIC_FRONTEND_URL")
                or "http://localhost:3000").rstrip("/")

    cursor = db.subscriptions.find(
        {"pending_emails": {"$exists": True, "$ne": []}},
        {"_id": 0},
    )
    subs = await cursor.to_list(length=10_000)

    stats = {"scanned": 0, "sent": 0, "failed": 0,
             "permanent_failures": 0, "unknown_pulled": 0}

    for sub in subs:
        stats["scanned"] += 1
        try:
            await _process_one_subscription(db, mailer, sub, base_url, now, stats)
        except Exception:
            logger.exception(
                "subscription_emails: subscription %s failed catastrophically; will retry next pass",
                sub.get("stripe_subscription_id") or sub.get("id"),
            )

    return stats


async def _process_one_subscription(
    db, mailer, sub: dict, base_url: str, now: datetime, stats: dict,
) -> None:
    sub_id = sub.get("stripe_subscription_id") or sub.get("id")
    pending = list(dict.fromkeys(sub.get("pending_emails") or []))  # dedupe, preserve order
    if not pending:
        return

    for event_key in pending:
        if event_key not in KNOWN_EVENT_KEYS:
            # Pull unknown keys so they don't block forever; record once.
            await db.subscription_email_log.update_one(
                {"subscription_id": sub_id, "event_key": event_key},
                {"$set": {"status": "permanent_failure",
                          "last_error": "unknown_event_key",
                          "updated_at": now.isoformat()},
                 "$setOnInsert": {"created_at": now.isoformat(), "attempt": 0}},
                upsert=True,
            )
            await db.subscriptions.update_one(
                {"stripe_subscription_id": sub_id},
                {"$pull": {"pending_emails": event_key}},
            )
            stats["unknown_pulled"] += 1
            continue

        await _send_one_event(db, mailer, sub, event_key, base_url, now, stats)


async def _send_one_event(
    db, mailer, sub: dict, event_key: str, base_url: str,
    now: datetime, stats: dict,
) -> None:
    sub_id = sub.get("stripe_subscription_id") or sub.get("id")
    log_filter = {"subscription_id": sub_id, "event_key": event_key}

    # ------------------------------------------------------------------
    # Re-queue safety (round-2 review).
    # The log row is keyed only by (subscription_id, event_key). 15.B uses
    # $addToSet, so a future re-occurrence of the same event (e.g. a later
    # renewal `payment_succeeded`, or a fresh `payment_failed` long after a
    # prior permanent failure) re-puts the same key on the queue. Without
    # this reset, the pre-flight $inc would carry the old terminal counter
    # forward and the next send would be silently pulled. When we see a
    # queued key whose previous log row is already terminal, blank-slate
    # the counter so the new occurrence gets a full retry budget.
    # FF-29-R007 PR 2: it also starts with no old `sent_at` / `message_id`, so on
    # this row they only ever name a copy of this occurrence handed over.
    # ------------------------------------------------------------------
    prev = await db.subscription_email_log.find_one(log_filter, {"_id": 0})
    if prev and prev.get("status") in TERMINAL_STATUSES:
        await db.subscription_email_log.update_one(
            log_filter,
            {"$set": {"attempt": 0, "status": "queued", "emailed_to": [],
                      "last_error": None, "previous_terminal_status": prev["status"],
                      "previous_terminal_at": prev.get("updated_at"),
                      "updated_at": now.isoformat()},
             "$unset": {"sent_at": "", "message_id": ""}},
        )

    # Pre-flight attempt-counter bump (UPSERT). We read the post-update doc
    # to know the current attempt number.
    log_row = await db.subscription_email_log.find_one_and_update(
        log_filter,
        {"$inc": {"attempt": 1},
         "$set": {"status": "queued", "updated_at": now.isoformat()},
         "$setOnInsert": {"created_at": now.isoformat()}},
        upsert=True,
        return_document=True,
    )
    attempt = (log_row or {}).get("attempt", 1)
    if attempt > MAX_ATTEMPTS:
        # Belt-and-braces: if a previous pass already marked permanent and
        # somehow the key is still on the queue, pull it now.
        await db.subscriptions.update_one(
            {"stripe_subscription_id": sub_id},
            {"$pull": {"pending_emails": event_key}},
        )
        return

    recipient = await _resolve_recipient(db, sub)
    if not recipient:
        await _mark_attempt(db, log_filter, "failed",
                            error="no_recipient_email", now=now)
        stats["failed"] += 1
        if attempt >= MAX_ATTEMPTS:
            await _promote_to_permanent(db, log_filter, sub_id, event_key, now)
            stats["permanent_failures"] += 1
        return

    variables = await _build_variables(db, sub, event_key, base_url)
    subject = SUBJECTS[event_key]
    template = TEMPLATES[event_key]
    if event_key == "dunning_restricted":
        from core.dunning import read_only_enabled
        if read_only_enabled():
            # FF-35-R006 (founder, C46): with read-only replacing the day-60 block, the same day-60 email
            # says the account is read-only and its history stays readable and exportable.
            subject, template = READ_ONLY_SUBJECT, READ_ONLY_TEMPLATE

    try:
        # C47 design row 17: a minor account holder's billing mail copies their guardians, or is held with none.
        from core.minor_communication import notice_addresses, send_notice
        routed = await notice_addresses(db, user_id=sub.get("owner_user_id"), address=recipient, template="subscription_lifecycle",
                                        source={"kind": "subscription_email", "id": f"{sub_id}:{event_key}"})
        if not routed["deliveries"]:
            await _mark_attempt(db, log_filter, "held", error=routed["held"], now=now)
            await db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$pull": {"pending_emails": event_key}})
            stats["held"] = stats.get("held", 0) + 1
            return

        answers: List[Any] = []   # every mailer answer on this pass, in the order sent

        async def to_address(address):
            try:
                answer = await mailer["send"](
                    to=address,
                    subject=subject,
                    template=template,
                    variables=variables,
                    base="_base_auth",
                )
            except Exception as exc:
                answers.append({"status": "error", "error": str(exc)})
                raise   # send_notice records it as this copy's failure, as before
            answers.append(answer)
            return answer
        # mailer.send contract documented at top of file: only "sent" reaches someone, so a guardian copy that
        # reached nobody stops the minor's own copy as a failed one does (send_notice: nothing reaches a minor alone).
        outcome = await send_notice(routed, to_address, already=(log_row or {}).get("emailed_to") or (),
                                    accepted=_handed_over)
        if routed["deliveries"][1:] and outcome["reached"]:   # a retry reaches only who this attempt did not (user ids)
            await db.subscription_email_log.update_one(log_filter, {"$addToSet": {"emailed_to": {"$each": outcome["reached"]}}})
        handed = [a for a in answers if _handed_over(a)]
        latest = handed[-1] if handed else None
        unreached = [a for a in answers if not _handed_over(a)]
        retry = [a for a in unreached if _mailer_status(a) not in REACHED_NOBODY_STATUSES]
        if not retry:
            # Final. Every copy not yet reached was reached now, or reached nobody (a minor's own copy stopped
            # behind a guardian copy that reached nobody goes with it). Nothing attempted means everyone was
            # reached on an earlier attempt.
            if latest is not None or not unreached or (log_row or {}).get("sent_at"):
                # A copy was handed over, on this pass or an earlier one (whose `sent_at` the row keeps).
                await _mark_attempt(db, log_filter, "sent", handed=latest, now=now)
                stats["sent"] += 1
            else:
                status, note = _reached_nobody(unreached)
                await _mark_attempt(db, log_filter, status, error=note, now=now)
                stats[status] = stats.get(status, 0) + 1
                logger.info("subscription_emails: %s/%s %s; not retried", sub_id, event_key, note)
            await db.subscriptions.update_one(
                {"stripe_subscription_id": sub_id},
                {"$pull": {"pending_emails": event_key}},
            )
            return
        # Unknown / error status — count as failure.
        first = retry[0]
        err_msg = (first.get("error") if isinstance(first, dict) else None) or f"mailer_status={_mailer_status(first)!r}"
        await _mark_attempt(db, log_filter, "failed",
                            error=str(err_msg)[:500], handed=latest, now=now)
        stats["failed"] += 1
    except Exception as ex:
        logger.exception("subscription_emails: send failed for %s/%s", sub_id, event_key)
        await _mark_attempt(db, log_filter, "failed",
                            error=str(ex)[:500], now=now)
        stats["failed"] += 1

    if attempt >= MAX_ATTEMPTS:
        await _promote_to_permanent(db, log_filter, sub_id, event_key, now)
        stats["permanent_failures"] += 1


def _mailer_status(answer: Any) -> Optional[str]:
    return answer.get("status") if isinstance(answer, dict) else None


def _handed_over(answer: Any) -> bool:
    """Whether a mailer answer says the copy was handed to the provider: the only answer that reaches someone."""
    return _mailer_status(answer) in SUCCESS_MAILER_STATUSES


def _reached_nobody(answers: List[Any]) -> Tuple[str, str]:
    """The final status of an email whose every unreached copy answered dev_logged or sandbox, and the words the log
    row keeps (``last_error``). Mixed answers are ``sandbox``: a real provider refused one. The provider's own words
    are not kept: a sandbox refusal names the address."""
    seen = {_mailer_status(a) for a in answers}
    if seen == {"dev_logged"}:
        return "dev_logged", "reached nobody: dev_logged"
    if seen == {"sandbox"}:
        return "sandbox", "reached nobody: sandbox"
    return "sandbox", "reached nobody: sandbox and dev_logged answers, recorded as sandbox"


async def _mark_attempt(db, log_filter, status, *, error=None,
                        handed: Optional[Dict[str, Any]] = None, now: datetime) -> None:
    """``handed`` is the latest copy handed to the provider on this pass, if any: ``sent_at`` and ``message_id`` then
    name it, on a row that reads ``sent`` or, while a minor's own copy still retries, ``failed`` (lead, Q8 and Q9).
    With none, a ``sent`` row keeps the ``sent_at`` / ``message_id`` of the copy an earlier pass handed over."""
    update: Dict[str, Any] = {"status": status, "updated_at": now.isoformat()}
    unset: Dict[str, str] = {}
    if status == "sent":
        update["last_error"] = None
    elif error is not None:
        update["last_error"] = error
    if handed is not None:
        update["sent_at"] = now.isoformat()
        if handed.get("id"):
            update["message_id"] = handed["id"]
        else:
            unset["message_id"] = ""   # never an earlier copy's id beside this copy's time
    await db.subscription_email_log.update_one(
        log_filter, {"$set": update, **({"$unset": unset} if unset else {})})


async def _promote_to_permanent(db, log_filter, sub_id, event_key,
                                now: datetime) -> None:
    await db.subscription_email_log.update_one(
        log_filter,
        {"$set": {"status": "permanent_failure",
                  "updated_at": now.isoformat()}},
    )
    await db.subscriptions.update_one(
        {"stripe_subscription_id": sub_id},
        {"$pull": {"pending_emails": event_key}},
    )


# ---------------------------------------------------------------------------
# Recipient + variable resolution
# ---------------------------------------------------------------------------

async def _resolve_recipient(db, sub: dict) -> Optional[str]:
    """Return the owner_user_id's email (single recipient, per 15.D plan)."""
    owner_user_id = sub.get("owner_user_id")
    if not owner_user_id:
        return None
    user = await db.users.find_one({"id": owner_user_id}, {"_id": 0, "email": 1})
    email = (user or {}).get("email")
    return email if email else None


def _friendly_date(iso_or_dt: Any) -> str:
    if not iso_or_dt:
        return ""
    if isinstance(iso_or_dt, datetime):
        dt = iso_or_dt
    else:
        try:
            dt = datetime.fromisoformat(str(iso_or_dt).replace("Z", "+00:00"))
        except Exception:
            return str(iso_or_dt)
    return dt.strftime("%B %-d, %Y")


def _money(cents: Optional[int]) -> str:
    if cents is None:
        return ""
    dollars = cents / 100
    has_fraction = round(dollars) != dollars
    return f"${dollars:,.2f}" if has_fraction else f"${int(round(dollars)):,}"


def _plan_name(plan_code: Any) -> str:
    """The plan's name as the screens show it: its name in the catalog (core/billing_provisioning.PLAN_CATALOG, which
    start-up writes to the plans collection), never its stored code ("starter_barn"). The templates say
    "EquineSync {plan_name} plan" (the trial reminder: "EquineSync {plan_name} trial"), so a row with no code, or a code
    the catalog does not know, names no plan and the sentence reads "EquineSync plan" ("EquineSync trial")."""
    if not isinstance(plan_code, str) or not plan_code.strip():
        return ""
    try:
        return plan_by_code(plan_code).get("name") or ""
    except ValueError:
        return ""


async def _build_variables(db, sub: dict, event_key: str,
                           base_url: str) -> Dict[str, Any]:
    sub_id = sub.get("stripe_subscription_id") or sub.get("id")
    owner_user_id = sub.get("owner_user_id")
    user = (await db.users.find_one({"id": owner_user_id}, {"_id": 0})) if owner_user_id else None
    full_name = (user or {}).get("full_name") or "there"

    plan_name = _plan_name(sub.get("plan_tier_code"))
    billing_cycle = sub.get("billing_cycle") or "monthly"

    variables: Dict[str, Any] = {
        "full_name": full_name,
        "plan_name": plan_name,
        "billing_cycle": billing_cycle,
        "subscription_url": f"{base_url}/billing/subscription",
    }

    if event_key == "trial_will_end":
        trial_end = sub.get("trial_end")
        variables["trial_end_friendly"] = _friendly_date(trial_end) or "soon"
        # Days-left is best-effort; if trial_end is missing, fall back to "soon".
        days_left = 3
        try:
            if trial_end:
                te = datetime.fromisoformat(str(trial_end).replace("Z", "+00:00"))
                delta = (te - datetime.now(timezone.utc)).total_seconds() / 86400
                days_left = max(0, int(round(delta)))
        except Exception:
            pass
        variables["days_left"] = days_left
        variables["days_left_plural"] = "" if days_left == 1 else "s"

    elif event_key in ("payment_succeeded", "payment_failed"):
        # Pull the most recent subscription_invoice for this subscription.
        # Schema source of truth: backend/routes/subscriptions_webhook_handlers
        # _upsert_subscription_invoice — `subscription_id` holds the Stripe
        # subscription id, monetary value lives on `amount_cents`, and the
        # paid/failed timestamps live on `paid_at` / `payment_failed_at`.
        invoice = None
        try:
            invoice = await db.subscription_invoices.find_one(
                {"subscription_id": sub_id},
                {"_id": 0},
                sort=[("created_at", -1)],
            )
        except Exception:
            invoice = None
        amt = (invoice or {}).get("amount_cents")
        variables["amount_friendly"] = _money(amt) or "—"
        variables["invoice_ref"] = (invoice or {}).get("stripe_invoice_id") or "—"
        ts_field = "paid_at" if event_key == "payment_succeeded" else "payment_failed_at"
        variables["paid_at_friendly"] = _friendly_date((invoice or {}).get(ts_field))
        variables["next_renewal_friendly"] = _friendly_date(sub.get("current_period_end"))

    elif event_key.startswith("dunning_"):
        # core/dunning.py owns dunning_started_at / dunning_stage; this
        # dispatcher only reads them to fill in the template copy.
        started_at = sub.get("dunning_started_at")
        days_past_due = 0
        try:
            if started_at:
                started_dt = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
                days_past_due = max(0, (datetime.now(timezone.utc) - started_dt).days)
        except Exception:
            pass
        variables["days_past_due"] = days_past_due
        variables["reinstatement_fee"] = f"{REINSTATEMENT_FEE_CENTS / 100:.0f}"
        invoices = await db.subscription_invoices.find(
            {"subscription_id": sub_id}, {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=1)
        variables["invoice_ref"] = (invoices[0].get("stripe_invoice_id") if invoices else None) or "—"

    return variables
