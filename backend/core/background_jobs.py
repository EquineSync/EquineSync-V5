"""FF-44-R002 / FF-44-R004 — the background jobs `core/lifespan.py` starts.

One declaration per scheduled job: what it does, who answers for it, the one
switch that turns it on or off, and what it can change outside the database.
`core/lifespan.py` keeps its own inline switch checks; a source test pins
that every switch here appears there next to the job it starts, and that
every `asyncio.create_task(...)` there is declared here, so the two cannot
drift.

`effective_states(env)` answers "would this job start with this
environment?" without importing the application, so the restore preflight
(`backend/scripts/restore_preflight.py`) can check a restored target's
environment before anything boots against restored data. It reads switch
names and boolean values only and never returns another value.

One job can run with its switch off: `attio_barn_sync`, to take back what it
sent, when ATTIO_API_KEY is set and the database says a barn was sent. An
environment cannot show that, so it reads off here, startup logs a line of
its own, and the preflight refuses on the key (PROVIDER_CREDENTIALS).

Accountable roles are the existing ones in docs/STAGING_REHEARSAL_RUNBOOK.md
section 1. No named person is assigned here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Mapping, Optional, Tuple

TRUE_VALUES = ("1", "true", "yes")

# Effect classes. A restored or isolated copy must start with every job that
# has any effect other than DATA_WRITE turned off; DATA_WRITE jobs are off too
# unless the run manifest admits them.
OUTBOUND_MESSAGE = "outbound_message"   # email, SMS or push to a person
PAYMENT = "payment"                     # invoices, charges, dunning, provider money
DATA_WRITE = "data_write"               # creates or changes application records
DATA_DELETE = "data_delete"             # removes records (retention apply)
PROVIDER_CALL = "provider_call"         # calls an external provider API
PLATFORM_RESTART = "platform_restart"   # can make the hosting platform restart the instance


@dataclass(frozen=True)
class JobSpec:
    name: str
    loop: str                   # the coroutine lifespan.py hands to create_task
    switch: str                 # environment variable that controls it
    on_when_unset: bool         # True: a DISABLE_* switch; False: an ENABLE_* opt-in
    purpose: str
    accountable: str            # existing accountable role, not a person
    effects: Tuple[str, ...]
    cadence: str
    timezone: str = "UTC"
    failure_signal: str = "logger.exception in the loop; the loop continues"


JOBS: Tuple[JobSpec, ...] = (
    JobSpec("task_materializer", "_materialize_loop", "DISABLE_TASK_MATERIALIZER", True,
            "Rolling task materialization, document-expiry notices and missed-care stamps.",
            "Care domain owner", (DATA_WRITE, OUTBOUND_MESSAGE), "every 15 minutes after a 60 s warm-up"),
    JobSpec("notifications", "_notification_dispatcher_supervisor", "DISABLE_NOTIFICATIONS", True,
            "Drains queued notifications to email/SMS/push adapters.",
            "Communications owner", (OUTBOUND_MESSAGE, PROVIDER_CALL), "continuous drain, restarted after 15 s on exit",
            failure_signal="logger.exception or logger.error; the supervisor restarts the dispatcher"),
    JobSpec("owner_digest", "_digest_loop", "DISABLE_OWNER_DIGEST", True,
            "Daily owner digest email.", "Communications owner", (OUTBOUND_MESSAGE,),
            "daily at OWNER_DIGEST_HOUR_UTC (default 07)"),
    JobSpec("owner_weekly_recap", "_weekly_recap_loop", "DISABLE_OWNER_WEEKLY_RECAP", True,
            "Weekly owner recap email.", "Communications owner", (OUTBOUND_MESSAGE,),
            "weekly on OWNER_WEEKLY_RECAP_DOW at OWNER_WEEKLY_RECAP_HOUR_UTC (default Sun 18)"),
    JobSpec("auto_nudges", "_nudge_loop", "DISABLE_AUTO_NUDGES", True,
            "Daily concierge nudges to inactive members.", "Communications owner", (OUTBOUND_MESSAGE, DATA_WRITE),
            "daily after a 6 h warm-up"),
    JobSpec("care_reminders", "_care_reminders_loop", "DISABLE_CARE_REMINDERS", True,
            "Provider care reminders seven days before and on the due date, and one reminder per deciding side for a "
            "provider recommendation undecided for seven days.", "Provider owner",
            (OUTBOUND_MESSAGE, DATA_WRITE), "daily after a 20 min warm-up"),
    JobSpec("ai_workflow_cleanup", "consume_workflow_cleanup", "DISABLE_AI_WORKFLOW_CLEANUP", True,
            "Bounded cancellation cleanup of AI workflow journals; never resumes generation.",
            "AI owner", (DATA_WRITE, PROVIDER_CALL), "continuous consumer",
            failure_signal="per-task outcome on its cleanup journal rows; logger.warning on a failed pass"),
    JobSpec("provider_invoice_automation", "_provider_invoice_automation_loop", "DISABLE_PROVIDER_INVOICE_AUTOMATION", True,
            "Recurring provider invoices and reminders.", "Finance owner", (PAYMENT, OUTBOUND_MESSAGE, DATA_WRITE),
            "daily after a 25 min warm-up"),
    JobSpec("barn_recurring_automation", "_barn_recurring_automation_loop", "DISABLE_BARN_RECURRING_AUTOMATION", True,
            "Automatic monthly barn invoices for barns that opted in.", "Finance owner",
            (PAYMENT, OUTBOUND_MESSAGE, DATA_WRITE), "daily after a 35 min warm-up"),
    JobSpec("trainer_invoice_automation", "_trainer_invoice_automation_loop", "ENABLE_TRAINER_INVOICE_AUTOMATION", False,
            "Trainer invoice schedules; separate default-off opt-in.", "Finance owner",
            (PAYMENT, OUTBOUND_MESSAGE, DATA_WRITE), "daily after a 35 min warm-up"),
    JobSpec("subscription_email_dispatcher", "_subscription_email_loop", "DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER", True,
            "Sends subscription emails queued by billing webhooks, and the notice before a free period ends.",
            "Finance owner", (OUTBOUND_MESSAGE, DATA_WRITE),
            "every SUBSCRIPTION_EMAIL_INTERVAL_SECONDS (default 900)",
            failure_signal="audit.job_pass row per pass; logger.exception on a failed iteration"),
    JobSpec("dunning_tick", "_dunning_loop", "DISABLE_DUNNING_TICK", True,
            "Dunning state transitions and notices for overdue subscriptions.", "Finance owner",
            (PAYMENT, OUTBOUND_MESSAGE, DATA_WRITE), "every DUNNING_TICK_INTERVAL_SECONDS (default 3600)"),
    JobSpec("community_help_escalation", "_community_help_escalation_loop", "DISABLE_COMMUNITY_HELP_ESCALATION", True,
            "Escalates unanswered community help requests.", "Communications owner", (OUTBOUND_MESSAGE, DATA_WRITE),
            "every COMMUNITY_HELP_ESCALATION_INTERVAL_SECONDS (default 900)"),
    JobSpec("adulthood_transition", "_adulthood_loop", "DISABLE_ADULTHOOD_TRANSITION", True,
            "Adulthood transition cases: notices at 30/15/3 days and completion at the age of majority; "
            "no-op unless IDENTITY_FEATURES names adulthood_transition.",
            "Identity owner", (DATA_WRITE,), "hourly after a 5 min warm-up"),
    JobSpec("break_glass", "_break_glass_loop", "DISABLE_BREAK_GLASS", True,
            "Closes emergency access grants at 60 minutes, tells the barn, flags overdue reviews; "
            "no-op unless IDENTITY_FEATURES names break_glass.",
            "Identity owner", (DATA_WRITE,), "every 5 minutes after a 2 min warm-up"),
    JobSpec("package_credit_expiry", "_package_credit_expiry_loop", "DISABLE_PACKAGE_CREDIT_EXPIRY", True,
            "Hands lesson package purchases whose credits have expired to Finance's apply_expiry (forfeit, or "
            "held as refund due for the trainer to confirm) only while TRAINING_FEATURES names packages and "
            "credit_expiry; with packages alone it only resends notices still owed; no-op without packages.",
            "Training owner", (DATA_WRITE, OUTBOUND_MESSAGE), "hourly after a 10 min warm-up"),
    JobSpec("estimate_expiry", "_estimate_expiry_loop", "DISABLE_ESTIMATE_EXPIRY", True,
            "Records an event estimate shared for planning and left unanswered for 30 days as expired, and writes "
            "one in-app notice to each family member who sent it and emails them once; no-op unless TRAINING_FEATURES "
            "names events and FINANCE_FEATURES names estimate_review.", "Training owner", (DATA_WRITE, OUTBOUND_MESSAGE),
            "hourly after an 11 min warm-up"),
    JobSpec("calendar_link_expiry", "_calendar_link_expiry_loop", "DISABLE_CALENDAR_LINK_EXPIRY", True,
            "Removes calendar links unused for 12 months and queues an in-app notice for the supplier. "
            "Requires CALENDAR_LINK_RETENTION_ENABLED and continues after public imports are disabled.",
            "Training owner", (DATA_DELETE, DATA_WRITE, OUTBOUND_MESSAGE), "on startup and every 24 hours",
            failure_signal="failed rows or a failed pass counted on readiness; held notices do not count as errors"),
    JobSpec("group_waitlist_booking", "_group_waitlist_booking_loop", "DISABLE_GROUP_WAITLIST_RETRY", True,
            "Retries pending places on group waitlists and records each booked family's in-app notice. "
            "Requires lessons, group_lessons and lesson_notices.", "Training owner",
            (DATA_WRITE, OUTBOUND_MESSAGE), "every minute"),
    JobSpec("lesson_notice_retry", "_lesson_notice_retry_loop", "DISABLE_LESSON_NOTICE_RETRY", True,
            "Delivers in-app lesson notices still owed (a write that failed, or a safeguarding read that could not be "
            "made), oldest first in a bounded batch, with their fixed ids; no-op unless TRAINING_FEATURES names "
            "lesson_notices.", "Training owner", (DATA_WRITE,), "every 15 minutes after a 7 min warm-up"),
    JobSpec("safeguarding_decision_retry", "_safeguarding_decision_retry_loop", "DISABLE_SAFEGUARDING_DECISION_RETRY", True,
            "Recovers audits and assessment notice rechecks owed by committed safeguarding decisions.",
            "Facilities owner", (DATA_WRITE,), "every minute",
            failure_signal="readiness failure count by job name; a fixed error message if the pass raises"),
    JobSpec("handover_notice_retry", "_handover_notice_retry_loop", "DISABLE_HANDOVER_NOTICE_RETRY", True,
            "Delivers in-app training hand-over notices still owed (a write that failed, or a request that ended before "
            "delivery), oldest first in a bounded batch, with their fixed ids; finds nothing while no hand-over owes one "
            "(TRAINING_FEATURES=enrollment_handover off).", "Training owner", (DATA_WRITE,),
            "every 15 minutes after an 8 min warm-up"),
    JobSpec("horse_merge_sweep", "_horse_merge_sweep_loop", "DISABLE_HORSE_MERGE_SWEEP", True,
            "Finishes moving a merged horse's records once its claim has run out, so a move completes with nobody "
            "watching (founder C81); no-op unless HLC_FEATURES names merge_moves_records.",
            "Care domain owner", (DATA_WRITE, OUTBOUND_MESSAGE), "every minute"),
    JobSpec("sale_arrival_sweep", "_sale_arrival_sweep_loop", "DISABLE_SALE_ARRIVAL_SWEEP", True,
            "Finishes carrying a sold horse's health history and equipment to its new barn when the acceptance's "
            "own copy failed, and closes an arrival whose horse has since gone elsewhere. Once per boot it counts sales "
            "to another barn from before #1219, and marks them for carrying only when HLC_LEGACY_SALE_CARRY is on.",
            "Care domain owner", (DATA_WRITE,), "every 2 minutes"),
    JobSpec("facility_authority_notice", "_c73_owner_notice_loop", "DISABLE_C73_OWNER_NOTICE", True,
            "Tells each horse's owner side once that the barn holds standing care authority over turnout time "
            "until they choose (C73); no-op unless FACILITY_FEATURES names turnout_plans and trainer_authority.",
            "Facilities owner", (DATA_WRITE, OUTBOUND_MESSAGE), "hourly after a 15 min warm-up"),
    JobSpec("payment_recovery", "_payment_recovery_loop", "DISABLE_PAYMENT_RECOVERY", True,
            "Reminds the payer on days 1, 4 and 10 after a failed or returned barn-invoice payment while it is "
            "still owed; no-op unless FINANCE_FEATURES names payment_recovery.",
            "Finance owner", (DATA_WRITE, OUTBOUND_MESSAGE), "hourly after a 12 min warm-up"),
    JobSpec("rider_health_purge_retry", "_rider_health_purge_retry_loop", "DISABLE_RIDER_HEALTH_PURGE_RETRY", True,
            "Finishes deleting a deleted account's rider-health sessions and readings when the deletion's own purge "
            "failed; at most five tries per account, then the account is marked so support sees the purge failed "
            "(FF-48-R005, consent draft 7.3).", "AI owner", (DATA_DELETE, DATA_WRITE), "hourly after a 9 min warm-up"),
    JobSpec("docusign_signed_copy_retry", "_docusign_signed_copy_retry_loop", "DISABLE_DOCUSIGN_SIGNED_COPY_RETRY",
            True,
            "Two passes. First, checks a completed DocuSign agreement against DocuSign and keeps its signed copy and "
            "certificate when the first check after completion could not finish; at most 50 a pass, five tries each, "
            "then staff are flagged (FF-30-R006); that pass is a no-op unless COMMS_FEATURES names "
            "docusign_signed_copies and signature_webhook_gate. Second, whatever those switches, the guardian copies' "
            "sweep (FF-30-R009): it finishes a void left unfinished, and checks again a signature or an open copy "
            "checked while who is withheld couldn't be read, so none waits on another webhook; a no-op with none "
            "waiting. DISABLE_DOCUSIGN_SIGNED_COPY_RETRY switches off both, the hourly guardian "
            "sweep included (the sweep after each DocuSign webhook still runs).", "Communications owner",
            (DATA_WRITE, PROVIDER_CALL),
            "hourly after a 13 min warm-up"),
    JobSpec("deletion_removal_retry", "_deletion_removal_retry_loop", "DISABLE_DELETION_REMOVAL_RETRY", True,
            "Finishes removing a deleted account's tack list, recurring orders and saved report settings, and "
            "revoking its Gmail connection, when the deletion's own step failed (FF-43-R002: the deletion preview "
            "promises it). It also closes a deleted provider's licence checks the deletion could not (board #1708), "
            "and clears a deleted person from an interest in a barn's opening linked to them meanwhile, from the "
            "requests they made to a provider or a barn, withdrawing one still waiting, and their details, with a "
            "child's, from the profile they filled in for their role.",
            "Identity owner", (DATA_DELETE, DATA_WRITE, PROVIDER_CALL), "hourly after an 11 min warm-up"),
    JobSpec("provider_credential_queue_notices", "_provider_credential_queue_notice_loop",
            "DISABLE_PROVIDER_CREDENTIAL_QUEUE_NOTICES", True,
            "One in-app notice a day to each platform or super admin while provider credentials wait for review, "
            "with how many are overdue after 3 working days (founder Q24-2); no-op unless PROVIDER_FEATURES names "
            "credentials.",
            "Provider owner", (DATA_WRITE, OUTBOUND_MESSAGE), "hourly after a 13 min warm-up",
            timezone="America/New_York"),
    JobSpec("provider_succession_handover", "_provider_succession_handover_loop",
            "DISABLE_PROVIDER_SUCCESSION_HANDOVER", True,
            "Ends each departing provider's own grants once their handover date has come (FF-46-R009 C.4); "
            "no-op unless PROVIDER_FEATURES names succession.", "Provider owner", (DATA_WRITE, OUTBOUND_MESSAGE),
            "hourly after a 30 min warm-up"),
    JobSpec("provider_service_plan_sweep", "_provider_service_plan_sweep_loop",
            "DISABLE_PROVIDER_SERVICE_PLAN_SWEEP", True,
            "Ends each service plan whose horse was sold and tells the provider (FF-46-R006, founder 28 Oct); "
            "no-op unless PROVIDER_FEATURES names service_plans.", "Provider owner", (DATA_WRITE, OUTBOUND_MESSAGE),
            "hourly after a 35 min warm-up"),
    JobSpec("provider_dormancy", "_provider_dormancy_loop", "DISABLE_PROVIDER_DORMANCY", True,
            "Marks providers quiet for 365 days dormant: withdraws their listing, closes openings they made and "
            "tells owners, revoking nothing (FF-46-R009 A); no-op unless PROVIDER_FEATURES names dormancy.",
            "Provider owner", (DATA_WRITE, OUTBOUND_MESSAGE), "daily after a 40 min warm-up"),
    JobSpec("tack_loan_overdue", "_tack_loan_overdue_loop", "ENABLE_TACK_LOAN_OVERDUE_NOTICES", False,
            "Overdue tack loan notices, once per loan (in-app; email per notification settings); "
            "no-op unless FACILITY_FEATURES names tack_loans.", "Facilities owner", (OUTBOUND_MESSAGE, DATA_WRITE),
            "hourly after a 5 min warm-up"),
    JobSpec("retention_job", "_retention_loop", "DISABLE_RETENTION_JOB", True,
            "Data retention pass; removes records only when RETENTION_JOB_APPLY is true.",
            "Operational backup/restore custodian", (DATA_WRITE,), "every RETENTION_JOB_INTERVAL_SECONDS (default 86400)"),
    JobSpec("inbox_recurrence", "_inbox_recurrence_loop", "ENABLE_INBOX_RECURRENCE", False,
            "Opted-in Gmail recurring checks: rechecks each connection, then lists new matching messages as "
            "candidates (metadata only, never imports); no-op unless HLC_FEATURES names inbox_gmail.",
            "Onboarding and imports owner", (DATA_WRITE, PROVIDER_CALL), "daily after a 40 min warm-up"),
    JobSpec("attio_barn_sync", "_attio_barn_loop", "ENABLE_ATTIO_BARN_SYNC", False,
            "Sends customer barns' account facts one way to Attio, the CRM, and takes them back when a barn closes or "
            "its contact's account is deleted. With the switch off and ATTIO_API_KEY set it still runs if a barn was "
            "ever sent, only to take back; remove the key to stop it.",
            "Finance owner", (DATA_WRITE, PROVIDER_CALL), "hourly after a 17 min warm-up",
            failure_signal="audit.job_pass row per pass with counts; readiness failure count by job name"),
    JobSpec("liveness_db_watchdog", "_liveness_db_watchdog_loop", "ENABLE_LIVENESS_DB_WATCHDOG", False,
            "Pings the database; /api/health/live fails once it has been unreachable for "
            "LIVENESS_DB_STUCK_SECONDS (default 300) so the platform restarts the instance (FF-44-R006).",
            "Operational incident commander", (PLATFORM_RESTART,), "every 15 s, started at the end of startup"),
)

# Switches that are not jobs but change what a job or request can do outside
# the database. Each is off unless set to a true value.
EFFECT_SWITCHES: Tuple[Tuple[str, str], ...] = (
    ("RETENTION_JOB_APPLY", DATA_DELETE),
    ("TWILIO_SMS_ENABLED", OUTBOUND_MESSAGE),
    ("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", OUTBOUND_MESSAGE),
)

# Credentials whose mere presence lets startup or a request reach a provider,
# whatever the job switches say. Startup itself can call Stripe:
# lifespan.py's catalog check (billing_provisioning.ensure_stripe_catalog)
# may create Products and Prices outside production when a key is set.
PROVIDER_CREDENTIALS: Tuple[Tuple[str, str], ...] = (
    ("STRIPE_API_KEY", PAYMENT),
    ("RESEND_API_KEY", OUTBOUND_MESSAGE),
    ("TWILIO_AUTH_TOKEN", OUTBOUND_MESSAGE),
    ("TWILIO_API_KEY_SECRET", OUTBOUND_MESSAGE),
    ("FCM_SERVICE_ACCOUNT_FILE", OUTBOUND_MESSAGE),
    ("OPENAI_API_KEY", PROVIDER_CALL),
    ("ANTHROPIC_API_KEY", PROVIDER_CALL),   # the in-app AI assistant (core/assistant/provider), with AI_FEATURES
    ("GOOGLE_INBOX_CLIENT_SECRET", PROVIDER_CALL),
    ("ATTIO_API_KEY", PROVIDER_CALL),
    # FF-44-R004: keys that let a request change what a provider holds. The media and AI-draft buckets: the app
    # deletes objects in both (storage.py, services/ai_draft_extractor.py), and the AI bucket falls back to the media
    # keys. DocuSign's private key, inline or by path (core/document_signing.py): it creates envelopes, which email
    # their signers. Calendar sync's client secret (core/google_calendar_sync.py): it writes to and revokes on people's
    # Google calendars.
    ("STORAGE_SECRET_ACCESS_KEY", DATA_DELETE),
    ("AI_STORAGE_SECRET_ACCESS_KEY", DATA_DELETE),
    ("DOCUSIGN_PRIVATE_KEY", OUTBOUND_MESSAGE),
    ("DOCUSIGN_PRIVATE_KEY_PATH", OUTBOUND_MESSAGE),
    ("GOOGLE_CALENDAR_SYNC_CLIENT_SECRET", PROVIDER_CALL),
)


# Read so that a job is never reported off when its switch would start it in
# lifespan.py (attio_barn_sync can also start without its switch: see above).
# lifespan.py reads DISABLE_* switches without stripping whitespace (" true"
# leaves the job on), so an off switch must match exactly; an opt-in or effect
# switch counts as on when any reader would take it as true.
def _exactly_true(value: Optional[str]) -> bool:
    return (value or "").lower() in TRUE_VALUES


def _loosely_true(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in TRUE_VALUES


def job_enabled(job: JobSpec, env: Mapping[str, str]) -> bool:
    value = env.get(job.switch)
    return not _exactly_true(value) if job.on_when_unset else _loosely_true(value)


def effective_states(env: Mapping[str, str]) -> Dict[str, bool]:
    """Job name (and effect switch name) -> would its switch turn it on with this env."""
    states = {job.name: job_enabled(job, env) for job in JOBS}
    states.update({name: _loosely_true(env.get(name)) for name, _ in EFFECT_SWITCHES})
    return states


def credentials_present(env: Mapping[str, str]) -> Dict[str, bool]:
    """Credential name -> set to a non-empty value. Presence only."""
    return {name: bool((env.get(name) or "").strip()) for name, _ in PROVIDER_CREDENTIALS}


def disabled_environment() -> Dict[str, str]:
    """The switch values that start every job and effect switch off."""
    values = {job.switch: ("true" if job.on_when_unset else "false") for job in JOBS}
    values.update({name: "false" for name, _ in EFFECT_SWITCHES})
    return values
