"""Application lifecycle: startup bootstrap + background loops (Phase 3G).

Relocated verbatim from ``server.py`` during the app-assembly refactor. All
behavior — auto-seed policy (Security Patch 2E), Task Engine bootstrap, index
ensures, the email_verified backfill, starter-template hook, the rolling
materializer, the notification dispatcher, the owner daily-digest + weekly-recap
schedulers, and the auto-nudge loop — is preserved exactly, including every
``DISABLE_*`` flag, env-driven timing, and warm-up delay.

The only non-local dependency is ``send_nudges`` (derived from the reports
router that is assembled in ``server.py``); it is injected via
``register_lifecycle`` rather than imported, so this module never imports from
``server.py``.
"""
import asyncio
import logging
import os
from datetime import datetime, timezone

from core import fcm_push
from core.config import auto_seed_enabled
from core.db import client, db
from core.analytics import _track
from core import runtime_state
from core import horse_ledger_grants
from core import identity_duplicates
from core import agreement_texts
from core import guardian_terms
from core import guardian_first_joins
from core import corrections
from seed_data import run_seed
from task_engine import TaskEngine, seed_starter_templates
from auth_security import ensure_refresh_indexes
from core.lost_device import ensure_lost_device_indexes
from notifications import (
    start_dispatcher as start_notification_dispatcher,
    ensure_indexes as ensure_notification_indexes,
    ensure_notification_id_index,
)
from core.auth_tokens import ensure_auth_token_indexes
from core.privileged_session import ensure_indexes as ensure_privileged_session_indexes  # P01-D
from core import audit
from core.admin_action_claims import COLLECTION as ADMIN_ACTION_CLAIMS
from core.audit import ensure_audit_indexes
from core.provider_documents import ensure_provider_document_indexes
from core.horse_documents import ensure_horse_document_indexes
from core.media_attachments import ensure_indexes as ensure_media_attachment_indexes
from core.account_memberships import (
    ensure_account_membership_indexes,
    backfill_account_memberships_from_users,
)
from core.minor_safety import (
    ensure_guardian_minor_safeguarding_indexes,
    ensure_minor_safety_indexes,
)
from routes.billing import ensure_billing_indexes
from routes.backlog import BACKLOG_RESET_COLLECTIONS, ensure_backlog_indexes
from mailer import send as send_email, render as render_email
from owner_digest import (
    run_daily_digest_pass,
    ensure_digest_indexes,
    run_weekly_recap_pass,
)

logger = logging.getLogger(__name__)

PRIMARY_BARN_ID = "primary"

# Phase 4A: domain collections that gain a canonical `barn_id`.
# Phase 4B-7 extends this to the task-engine + `media` collections (previously
# excluded): they keep `tenant_id="default"` as the engine partition, and now
# additionally carry a canonical `barn_id` (the additive backfill below stamps
# legacy docs; the engine/storage write-paths stamp new docs). The user-keyed
# notification collections, the `barn` singleton (keyed by its own `id`), and
# all auth/session/attempt infra remain excluded.
BARN_BACKFILL_COLLECTIONS = [
    "users", "horses", "owners", "riders", "medications", "medication_logs",
    "feed_tasks", "vet_records", "farrier_history", "injuries", "wellness",
    "lessons", "training", "invoices", "messages", "service_requests",
    "incidents", "locations", "feed_templates", "inventory",
    "recurring_schedules", "staff_invites", "invites", "onboarding_progress",
    "events",
    # Phase 4B-7 — task engine + media (tenant_id="default" ≡ barn_id="primary"):
    "tasks", "task_templates", "task_completions", "task_events", "media",
    # Codex feature-backlog foundations — additive, non-destructive barn stamp.
    *BACKLOG_RESET_COLLECTIONS,
    # The audit trail. core/audit.py stamps every entry it writes (PRIMARY
    # when there is no acting user), but the seed/bootstrap scripts under
    # scripts/ insert audit rows directly without a barn -- the 8 Sep
    # production audit found 89 of them. Stamping those PRIMARY matches
    # what core/audit.py would have written for a user-less entry.
    "audit_log",
]

# Collections whose EXPLICIT null must be preserved. On `users`, a horse
# owner with no barn is how the app recognizes a standalone individual
# owner: core/account_context.py's normalize_memberships_for_user swaps that
# user's facility membership for a standalone-owner one only while
# `user.get("barn_id")` is falsy, and scripts/seed_bn12_uat_accounts.py
# writes that null on purpose (test_build_next_12a_uat_account_seed pins
# it). In-app signup always stamps PRIMARY, so a null on a user row is never
# an accident -- stamping it would silently turn a standalone owner into a
# primary-barn member. Only an ABSENT field is stamped here.
_PRESERVE_EXPLICIT_NULL_COLLECTIONS = frozenset({"users"})


async def _ensure_index_on_keys(collection, keys) -> None:
    """A plain index on exactly these keys, created only if no index on them exists under any name. MongoDB refuses a
    second index on the same key pattern under a different name (IndexOptionsConflict), whichever name asks, and the
    block this runs in stops a production start when a create fails. An index made by hand or by Atlas serves the
    read just as well, so it is left as it is."""
    wanted = [(field, int(direction)) for field, direction in keys]
    for info in await collection.list_indexes().to_list(200):
        try:
            have = [(field, int(direction)) for field, direction in dict(info.get("key") or {}).items()]
        except (TypeError, ValueError):   # a text, hashed or geo index: its direction is not a number
            continue
        if have == wanted:
            return
    await collection.create_index(wanted)


async def _ensure_partial_unique_stripe_subscription_index(db) -> None:
    """Unique on ``subscriptions.stripe_subscription_id`` only when the field
    is a string. Replaces the earlier sparse unique index (same name) in
    place: Mongo refuses to change an existing index's options, so a legacy
    sparse index is dropped first, then the partial one is created.
    Idempotent on every later boot."""
    name = "stripe_subscription_id_1"
    partial = {"stripe_subscription_id": {"$type": "string"}}
    existing = None
    try:
        for info in await db.subscriptions.list_indexes().to_list(100):
            if info.get("name") == name:
                existing = info
                break
    except Exception:
        existing = None
    if existing is not None and existing.get("partialFilterExpression") != partial:
        await db.subscriptions.drop_index(name)
        existing = None
    if existing is None:
        await db.subscriptions.create_index(
            "stripe_subscription_id", unique=True, partialFilterExpression=partial,
        )


async def _backfill_barn_id(db) -> int:
    """Idempotent, additive backfill of barn_id=primary on legacy documents.

    Touches documents whose barn_id is ABSENT or EXPLICITLY NULL, and nothing
    else, so it is safe to re-run on every boot (no destructive updates).
    Returns the total number of docs modified.

    Why null too: ``barn_filter()`` is an exact match, so a document with
    ``barn_id: null`` is invisible to every tenant-scoped read exactly like
    a missing field is -- but a ``{"$exists": False}`` filter (what this
    used to run) skips it, because the key exists. Such a document could
    never self-heal. In MongoDB a ``{"barn_id": None}`` filter matches both
    "field absent" and "field present and null", which is precisely the set
    that needs stamping.

    The one exception is `users` (see _PRESERVE_EXPLICIT_NULL_COLLECTIONS):
    there an explicit null is the standalone-individual-owner marker and is
    left alone; only an absent field is stamped, as before.
    """
    total = 0
    for coll in BARN_BACKFILL_COLLECTIONS:
        if coll in _PRESERVE_EXPLICIT_NULL_COLLECTIONS:
            query = {"barn_id": {"$exists": False}}
        else:
            query = {"barn_id": None}
        res = await db[coll].update_many(
            query,
            {"$set": {"barn_id": PRIMARY_BARN_ID}},
        )
        total += res.modified_count
    return total


# FF-31-R002 PR A: how long shutdown gives message transactions still running (and the declines they started),
# counted from the start of shutdown; those still running then are cancelled before the database client closes.
MESSAGE_DRAIN_SECONDS = 10


async def ensure_notification_ids(db) -> None:
    """The unique index on notifications.id, reported as the "notification_ids" startup block."""
    try:
        await ensure_notification_id_index(db)
    except Exception:
        logger.exception("Could not build the unique index on notifications.id; rows may already share an id")
        runtime_state.mark_index_block("notification_ids", False)
        return
    runtime_state.mark_index_block("notification_ids", True)


async def ensure_barn_ids(db) -> None:
    """The unique index on barns.id, reported as the "barn_ids" startup block (core/tenancy.ensure_barn_id_index).
    Rows that already share an id fail it: logged, reported as a failed block (so /api/health/ready answers 503), and
    nothing else stops; scripts/barn_id_duplicate_inventory.py lists them, read-only."""
    from core import tenancy
    try:
        await tenancy.ensure_barn_id_index(db)
    except Exception as error:
        # Rows sharing an id (code 11000), or an index on barns.id under another name or with other options (85, 86):
        # the inventory lists both (the second independent review of this change).
        logger.exception("Could not build the unique index on barns.id (code %s): rows may already share an id, or "
                         "another index on barns.id conflicts with it; scripts/barn_id_duplicate_inventory.py lists "
                         "both", getattr(error, "code", None))
        runtime_state.mark_index_block("barn_ids", False)
        return
    runtime_state.mark_index_block("barn_ids", True)


async def ensure_comp_collections(db) -> None:
    """PR D (the lead, 7693571225 on #1981): every collection a comp's or a free period's transaction writes exists
    before the first one runs. Skipped when the billing block before it ("stripe_id_uniqueness", which writes two of
    the same collections) failed: the database was not reached, and a second wait for it would only lengthen a start
    that cannot reach it either. A failure here is logged, and each transaction makes them first in any case
    (core.comped_plans.ensure_collections)."""
    if "stripe_id_uniqueness" in runtime_state.failed_index_blocks():
        return
    try:
        from core import comped_plans
        await comped_plans.ensure_collections(db)
    except Exception:
        logger.exception("comp transaction collections could not be ensured at startup; each transaction tries")


async def _docusign_signed_copy_retry_pass(db) -> None:
    """One hourly pass of the docusign_signed_copy_retry job: the signed-copy retry (FF-30-R006), then the guardian
    copies' sweep, each in its own try, so a failure of either is logged and marks the job, never stopping the other or
    the loop (FF-30-R009: the sweep also runs here, not only after a DocuSign webhook, so a void left unfinished, or a
    signature or open copy checked while who is withheld couldn't be read, never waits on another envelope's event; the
    independent reviews of #2117)."""
    try:
        from core import docusign_signed_copies
        counts = await docusign_signed_copies.retry_due(db)
        if counts.get("selected"):
            logger.info("DocuSign signed copy retry: %s", counts)
        if docusign_signed_copies.pass_failed(counts):  # a result or a follow-up that did not land
            runtime_state.mark_job_failure("docusign_signed_copy_retry")
    except Exception:
        logger.exception("DocuSign signed copy retry failed")
        runtime_state.mark_job_failure("docusign_signed_copy_retry")
    try:
        from core import guardian_envelopes
        from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
        failed: list = []
        swept = await guardian_envelopes.sweep_pending_voids(db, collection=DOCUMENT_REQUESTS_COLLECTION, failed=failed)
        if swept:
            logger.info("Guardian copy sweep: %s settled again", swept)
        if failed:   # a copy whose settle failed is a failure of this run (the independent review of round 6, finding 8)
            runtime_state.mark_job_failure("docusign_signed_copy_retry")
    except Exception:
        logger.exception("Guardian copy sweep failed")
        runtime_state.mark_job_failure("docusign_signed_copy_retry")


def register_lifecycle(app, *, send_nudges, operations_router=None):
    """Attach startup/shutdown handlers (with background loops) to ``app``.

    ``send_nudges`` is the reports router's nudge sender, injected from the
    app-assembly layer so this module avoids importing ``server.py``.
    """

    group_retry = None
    calendar_expiry = None
    safeguarding_retry = None

    @app.on_event("startup")
    async def on_startup():
        nonlocal group_retry, safeguarding_retry, calendar_expiry
        # Phase 10B: mark process start for the readiness probe (no DB, no secrets).
        runtime_state.mark_started()
        # Optional local reset if empty, disabled by default and never allowed in
        # production so launch databases never receive starter content implicitly.
        if auto_seed_enabled() and await db.users.count_documents({}) == 0:
            try:
                await run_seed(db)
                logger.info("Initialized launch-safe starter workspace.")
            except Exception as e:
                logger.exception("Seed failed: %s", e)

        # ---------- Task Engine bootstrap ----------
        # Each independent index/integrity block below reports its own
        # outcome to runtime_state by name; /api/health/ready turns any
        # recorded failure into a 503 so the deploy gate sees it.
        task_engine_indexed = False
        try:
            engine = TaskEngine(db, _track)
            await engine.ensure_indexes()
            await ensure_refresh_indexes(db)
            await ensure_lost_device_indexes(db)   # FF-39-R009, beside the sign-in indexes it reads
            await ensure_notification_indexes(db)
            await ensure_auth_token_indexes(db)
            await ensure_privileged_session_indexes(db)
            # Phase 5A: additive indexes for the immutable audit_log collection.
            await ensure_audit_indexes(db)
            await ensure_provider_document_indexes(db)
            await ensure_horse_document_indexes(db)
            await ensure_media_attachment_indexes(db)
            # Codex backlog foundations: module records, location sharing, upload
            # intents, export manifests, and integration readiness collections.
            await ensure_backlog_indexes(db)
            # Phase 10B: task-engine index block done — surfaced on /api/health/ready.
            runtime_state.mark_index_block("task_engine", True)
            task_engine_indexed = True
            # Safe migration (Phase 2C): backfill email_verified=True for any pre-existing
            # users missing the field so verification rollout never locks them out.
            backfill = await db.users.update_many(
                {"email_verified": {"$exists": False}},
                {"$set": {"email_verified": True}},
            )
            if backfill.modified_count:
                logger.info("Backfilled email_verified=True for %d existing users.", backfill.modified_count)
            # Build-Next-3A: future multi-role/multi-barn account membership
            # foundation. Isolated so an additive membership-index/backfill
            # issue cannot skip locked startup work such as barn backfill or
            # task materialization. Current `users.barn_id` / `users.role`
            # continue to drive auth and route scoping until later gated phases
            # migrate each surface.
            try:
                await ensure_account_membership_indexes(db)
                membership_res = await backfill_account_memberships_from_users(db)
                runtime_state.mark_index_block("account_memberships", True)
                if membership_res.get("upserted") or membership_res.get("modified") or membership_res.get("adopted"):
                    logger.info(
                        "Build-Next-3A: account_memberships mirror backfill scanned=%d upserted=%d modified=%d skipped=%d adopted=%d.",
                        membership_res.get("scanned", 0),
                        membership_res.get("upserted", 0),
                        membership_res.get("modified", 0),
                        membership_res.get("skipped", 0),
                        membership_res.get("adopted", 0),
                    )
                if membership_res.get("twins"):
                    # F-35-5: a seed-era mirror row beside the keyed one. The
                    # startup log is the witness; the repair is an operator write.
                    logger.warning(
                        "account_memberships: %d account(s) hold a keyless mirror row beside the keyed one (F-35-5); operator repair needed.",
                        membership_res.get("twins", 0),
                    )
            except Exception:
                logger.exception("Build-Next-3A account_memberships mirror foundation failed")
                runtime_state.mark_index_block("account_memberships", False)
            # FW-01: Identity readiness and the Care W1 authority, each behind
            # its own switch (off by default). Neither activates W1 by itself.
            # With both unset this block imports and does nothing.
            fw01_switches = {"IDENTITY_PRINCIPAL_READINESS": os.environ.get("IDENTITY_PRINCIPAL_READINESS"),
                             "CARE_W1_AUTHORITY": os.environ.get("CARE_W1_AUTHORITY")}
            if any(value is not None for value in fw01_switches.values()):
                try:
                    for switch, value in fw01_switches.items():
                        if value != "1":
                            logger.warning("%s is %s, so it stays off.", switch,
                                           "unset" if value is None else "set but not to 1")
                    from core.account_memberships import bind_principal_readiness
                    unbound = await bind_principal_readiness(db)
                    if unbound not in (None, "switch_off"):
                        logger.warning("Identity principal readiness stays unbound: %s", unbound)
                    if fw01_switches["CARE_W1_AUTHORITY"] is not None:
                        from core.care_authority_policies import bind_care_w1_policies
                        if bind_care_w1_policies():
                            logger.info("Care W1 A1/R1 authority registered (principal readiness %s).",
                                        "bound" if unbound is None else "unbound")
                except Exception:
                    logger.exception("FW-01 identity readiness binding failed; it stays unbound")
            # Build-Next-5A: additive parent/minor safeguard indexes only.
            # No routes or product behavior are enabled here; future BN5-B/C
            # phases will write student_profiles / guardian_links after the
            # founder-approved rule matrix is locked.
            try:
                await ensure_minor_safety_indexes(db)
                await ensure_guardian_minor_safeguarding_indexes(db)
                # C48: protected reports are read per subject, reporter and student (audit reads, notice exceptions).
                await db.safeguarding_reports.create_index([("barn_id", 1), ("about_user_id", 1)])
                await db.safeguarding_reports.create_index([("barn_id", 1), ("reported_by_user_id", 1)])
                await db.safeguarding_reports.create_index([("student_profile_id", 1), ("status", 1)])
                await db.safeguarding_reports.create_index("about_user_id")         # the unscoped case-party read
                await db.safeguarding_reports.create_index("reported_by_user_id")
                await db.safeguarding_decision_effects.create_index([("attempt_at", 1), ("_id", 1)])
                runtime_state.mark_index_block("minor_safety", True)
            except Exception:
                logger.exception("Build-Next-5A minor safety index foundation failed")
                runtime_state.mark_index_block("minor_safety", False)
            # #1587 PR 4: one agreement per guardian, child and pair of versions, so a double press writes one. Its own
            # step: the store is only written with IDENTITY_FEATURES=guardian_terms on, so a failure here is logged and
            # neither skips the safeguarding indexes above nor fails a block readiness reads.
            try:
                await guardian_terms.ensure_indexes(db)
            except Exception:
                logger.exception("guardian_terms indexes failed; a double press can write a second agreement row")
            # Founder, 24 Dec 2026: one open wait per invitation (core/guardian_first_joins.py). Its own step, like the
            # one above: the store is only written with IDENTITY_FEATURES=guardian_first_joins on.
            try:
                await guardian_first_joins.ensure_indexes(db)
            except Exception:
                logger.exception("guardian_first_joins indexes failed; a double press can open a second wait")
            # FF-43-R004 PR 2: a retried correction writes one record (core/corrections.py). Its own step, like the one
            # above: nothing writes the store yet, so a failure here is logged and skips nothing else.
            try:
                await corrections.ensure_indexes(db)
            except Exception:
                logger.exception("correction_records indexes failed; a retried correction can write a second record")
            # Retained compatibility hook; production no longer creates templates automatically.
            admin_user = await db.users.find_one({"role": "admin"}, {"_id": 0, "id": 1})
            admin_id = admin_user.get("id") if admin_user else None
            seed_res = await seed_starter_templates(db, admin_id)
            if not seed_res.get("skipped"):
                logger.info("Task engine: initialized %d starter templates.", seed_res.get("templates_created", 0))
            # Phase 4B-7: backfill barn_id BEFORE any materialization so the new
            # barn-scoped occurrence-dedup check sees legacy (barn_id-less) tasks
            # and never creates duplicate occurrences for the same template slot.
            try:
                barn_filled = await _backfill_barn_id(db)
                if barn_filled:
                    logger.info("Phase 4A/4B-7: backfilled barn_id=primary on %d documents.", barn_filled)
                runtime_state.mark_index_block("barn_id_backfill", True)
            except Exception:
                logger.exception("barn_id backfill failed")
                runtime_state.mark_index_block("barn_id_backfill", False)
            # Initial materialization for the 14-day horizon (post-backfill)
            created = await engine.materialize_all()
            if created:
                logger.info("Task engine: materialized %d initial occurrences.", created)
        except Exception:
            logger.exception("Task engine startup failed")
            # Only an index failure counts against readiness here. A later
            # step in this block (seed templates, materialization) failing
            # after the indexes were already ensured is logged but does not
            # misreport the index block as failed.
            if not task_engine_indexed:
                runtime_state.mark_index_block("task_engine", False)

        # notifications.id is unique (FF-30-R009 follow-up, lead 7736942171). A block of its own: rows already
        # sharing an id fail this build, which is reported as a failed block and stops no other index or the app.
        await ensure_notification_ids(db)

        # barns.id is unique (approved on #1670, 7807512970). A block of its own, as notifications.id's: rows already
        # sharing an id fail this build, reported as a failed block, and stop no other index or the app.
        await ensure_barn_ids(db)

        # Phase 9B-2 — partial unique index preventing duplicate recurring
        # invoices. Isolated from the Task Engine bootstrap above (matching
        # the Phase 15.B / HorseOps-1A shape below) so a failure here can't
        # be masked by, or mask, an unrelated task-engine index failure --
        # this is the concurrent-race backstop for routes/recurring_charges.py's
        # existing find-then-insert dedup guard, and losing it silently would
        # let a race produce a real duplicate invoice with no defense at all.
        try:
            await ensure_billing_indexes(db)
            runtime_state.mark_index_block("billing_dedup", True)
        except Exception:
            logger.exception("Phase 9B-2 recurring-invoice index creation failed (non-fatal in dev)")
            runtime_state.mark_index_block("billing_dedup", False)
            if (os.environ.get("APP_ENV") or "development").lower() == "production":
                raise

        # Phase 15.A — Stripe subscription catalog provisioning.
        # Idempotent. In PRODUCTION this validates configured Price IDs and
        # MUST abort startup on a miss (Codex fail-fast lock). In dev it
        # upserts local catalog rows from the founder-approved live Price map,
        # and is fail-open. Local `plans` / `subscription_plans` rows are
        # always upserted (Free + Enterprise too).
        try:
            from core.billing_provisioning import ensure_stripe_catalog
            await ensure_stripe_catalog(db)
        except Exception:
            logger.exception("Stripe catalog provisioning failed (15.A)")
            # 15.A lock: PRODUCTION must fail-fast. Dev tolerates the error.
            if (os.environ.get("APP_ENV") or "development").lower() == "production":
                raise

        # Phase 15.B — unique indexes on Stripe-ID-keyed collections. Required
        # for the status-gated idempotency model in routes/subscriptions_webhook_handlers.
        try:
            await db.billing_events.create_index("stripe_event_id", unique=True)
            # FD-2026-09-11-03 slice 2: the RevenueCat receiver claims its events
            # by RevenueCat's event id (routes/store_subscriptions_webhook.py).
            await db.store_billing_events.create_index("event_id", unique=True)
            await db.subscription_invoices.create_index("stripe_invoice_id", unique=True)
            await db.payments.create_index("stripe_payment_intent_id", unique=True)
            # core.paywall_gate._ever_paid reads an account's payments by barn_id and status on /auth/me and on each
            # guarded horse write of an unconverted limited-trial account. Not unique; created only if no index on
            # those keys exists under any name (_ensure_index_on_keys), so one made by hand cannot stop a start.
            await _ensure_index_on_keys(db.payments, [("barn_id", 1), ("status", 1)])
            # core/admin_action_claims: every new admin action looks for unsettled ones on the same record. Only an
            # unsettled claim holds a string here. The filter is a comparison, not {"$type": "string"}: MongoDB uses a
            # partial index only when it can prove the query falls inside the filter, and it proves nothing from $type.
            # Its own step: a failure costs only speed.
            try:
                await db[ADMIN_ACTION_CLAIMS].create_index(
                    "unresolved", name="unresolved_partial",
                    partialFilterExpression={"unresolved": {"$gt": ""}})
            except Exception:
                logger.exception("admin action claims index creation failed; the runner stays correct, only slower")
            # An admin editor command finds its action by its receipt's id (core/admin_editor_commands). As above.
            try:
                await db[ADMIN_ACTION_CLAIMS].create_index("proof_key", name="proof_key_1")
            except Exception:
                logger.exception("admin action claims proof index creation failed; receipts stay correct, only slower")
            # FF-01-R010: one open pending purchase per buyer, package and rider, so
            # two clicks that race reuse one row and one Checkout Session.
            await db.trainer_package_purchases.create_index(
                "open_attempt_key", unique=True, name="open_attempt_key_unique",
                partialFilterExpression={"open_attempt_key": {"$type": "string"}})
            # Partial, not sparse: a sparse unique index still indexes an
            # explicit null, so two manual/free rows (which have no Stripe
            # subscription) collided on it. Only real Stripe ids are unique.
            await _ensure_partial_unique_stripe_subscription_index(db)
            # The admin alert for two paid plans on one account reads the Stripe plans in force on every load
            # (routes/subscriptions.py, TWO_PLANS_QUERY). With this it reads those rows and no others. Its own step:
            # a failure costs only speed, so it is logged by name and never stops a start or the indexes after it.
            try:
                await _ensure_index_on_keys(
                    db.subscriptions, [("status", 1), ("stripe_subscription_id", 1), ("barn_id", 1)])
            except Exception:
                logger.exception("two-plans alert index creation failed; the alert stays correct, only slower")
            # Checkout counts every plan an account has had, three times for one Checkout made
            # (routes/subscriptions.py, plans_ever_had): the rows filed under the account, or moved off it to a barn.
            # One index for each side of that read. Its own step, as above: a failure costs only speed.
            try:
                await _ensure_index_on_keys(db.subscriptions, [("barn_id", 1)])
                await _ensure_index_on_keys(db.subscriptions, [("moved_from_account_id", 1)])
            except Exception:
                logger.exception("plan-history index creation failed; Checkout stays correct, only slower")
            # FF-31-R009 (F5a-1): an owner's reads walk the horse's recorded changes of hands (core/ownership_period:
            # by horse_id) and find the last one by id. The emergency vet record's walk (core/emergency_vet_record)
            # also reads the profiles merged into a horse, by merged_into_horse_id. Each index its own step: a
            # failure costs only speed.
            for coll, keys in ((db.horse_transfer_requests, [("horse_id", 1), ("status", 1)]),
                               (db.horse_transfer_requests, [("id", 1)]),
                               (db.horse_transfers, [("horse_id", 1), ("status", 1)]),
                               (db.horse_transfers, [("id", 1)]),
                               (db.horses, [("merged_into_horse_id", 1)])):
                try:
                    await _ensure_index_on_keys(coll, keys)
                except Exception:
                    logger.exception("transfer-history index creation failed; owner reads stay correct, only slower")
            # #1597: a barn's or trainer's emergency care clause versions and their approvals
            # (core/emergency_care_clause_records.ensure_indexes).
            try:
                from core import emergency_care_clause_records as care_clause
                await care_clause.ensure_indexes(db)
            except Exception:
                logger.exception("emergency care clause index creation failed")
            # Phase 15R-C — provider-neutral subscription/entitlement rows.
            # These collections let app limits be resolved without hardcoding
            # Stripe-specific fields throughout product code. Apple receipt
            # validation will write the same account-level shapes later.
            await db.subscription_plans.create_index("plan_code", unique=True)
            await db.account_subscriptions.create_index("account_id", unique=True)
            await db.account_subscriptions.create_index([("billing_provider", 1), ("subscription_status", 1)])
            await db.subscription_addons.create_index("addon_code", unique=True)
            await db.subscription_addons.create_index("stripe_price_id", unique=True, sparse=True)
            await db.account_usage_limits.create_index("account_id", unique=True)
            runtime_state.mark_index_block("stripe_id_uniqueness", True)
        except Exception:
            logger.exception("Phase 15.B index creation failed (non-fatal in dev)")
            runtime_state.mark_index_block("stripe_id_uniqueness", False)
            if (os.environ.get("APP_ENV") or "development").lower() == "production":
                raise

        # FF-14-R002: agreement allowance uses (core/lesson_allowance): one use not returned per lesson, a backstop to
        # the trainer's coverage fence, and the balance lookup by lesson date. Made here, never on a request, and only
        # with allowance_counting on (off, startup is as on main). Its own step, outside the blocks above, so their
        # failures can't skip it: its own failure is logged and costs the backstop and speed, never a start or a
        # completion.
        try:
            from core import lesson_allowance
            await lesson_allowance.at_startup(db)
        except Exception:
            logger.exception("lesson allowance index creation failed; counting stays fenced, without its backstop")
        # PR D: the collections a comp's transaction writes. Its own step, outside the blocks above.
        await ensure_comp_collections(db)

        # Phase HorseOps-1A — indexes for the 8 new Ledger collections.
        # Index creation MAY create empty collections in Mongo as a
        # side-effect; 1-A writes ZERO documents to any of these. First
        # writes land in 1-B (profiles, equipment, providers, policy,
        # audit), 1-C (daily checks), 1-D (alerts).
        try:
            await db.horse_care_profiles.create_index("horse_id", unique=True)
            await db.horse_care_profiles.create_index("barn_id")

            await db.horse_equipment.create_index("horse_id")
            await db.horse_equipment.create_index([("barn_id", 1), ("category", 1)])

            await db.service_providers.create_index([("barn_id", 1), ("category", 1)])

            # KYC-2 — practice-level Connected Accounts (core/provider_practices.py):
            # one membership row per (practice, user); account-id lookup for
            # the account.updated webhook.
            await db.provider_practices.create_index("id", unique=True)
            # One row per Stripe payout (F-25-10): concurrent deliveries of the same
            # event from several Connect endpoints must not write it twice.
            await db.provider_payouts.create_index("id", unique=True)
            await db.provider_payouts.create_index("account_id")
            # The failed-payout alert's first read: the accounts with a failed payout (FF-33-R007 PR 2).
            await db.provider_payouts.create_index([("status", 1), ("account_id", 1)])
            await db.provider_practices.create_index("stripe_connect_account_id")
            await db.provider_practice_memberships.create_index(
                [("practice_id", 1), ("user_id", 1)], unique=True
            )
            await db.provider_practice_memberships.create_index("user_id")
            # KYC-3 — the payee stored on each provider invoice (core/provider_payee.py).
            await db.provider_invoices.create_index([("payee_kind", 1), ("payee_id", 1)])

            # FD-08 — leasee access grants (core/leasee_grants.py).
            await db.horse_access_grants.create_index("id", unique=True)
            await db.horse_access_grants.create_index([("horse_id", 1), ("status", 1)])
            await db.horse_access_grants.create_index([("grantee_user_id", 1), ("status", 1)])
            await db.horse_access_grants.create_index([("grantee_email", 1), ("status", 1)])
            # A barn reader's audit log serves a dormancy reason only for grants in their barn (core/audit_barn_view).
            await db.horse_access_grants.create_index([("barn_id", 1), ("revoke_reason", 1)])
            # FD-27 — horse-ledger access grants and custodian removal (core/horse_ledger_grants.py).
            await horse_ledger_grants.ensure_horse_ledger_grant_indexes(db)
            # FF-02-R008 — duplicate-identity review cases (core/identity_duplicates.py).
            await identity_duplicates.ensure_indexes(db)
            # FF-30-R012 — immutable agreement text versions (core/agreement_texts.py).
            await agreement_texts.ensure_indexes(db)

            await db.horse_provider_assignments.create_index("horse_id")
            await db.horse_provider_assignments.create_index(
                [("barn_id", 1), ("next_due_date", 1)]
            )

            # Phase HorseOps-1C: 1-A used a planned `check_time` field
            # name; 1-C ships with `checked_at`. Indexes are aligned
            # here so the 1-C query shape (recent logs by horse, by
            # barn+type, by task_id) is index-backed from the first
            # write.
            #
            # Idempotent migration: existing deployments still carry
            # the legacy `check_time` indexes from the 1-A plan. Drop
            # them by name before creating the new set so we don't end
            # up with stale duplicates pointing at a non-existent
            # field. `drop_index` raises OperationFailure if the
            # index doesn't exist — we swallow that path so the
            # startup remains idempotent across cold and warm boots.
            _stale_hdcl_indexes = (
                "horse_id_1_check_time_-1",
                "barn_id_1_check_type_1_check_time_-1",
            )
            for _stale in _stale_hdcl_indexes:
                try:
                    await db.horse_daily_check_logs.drop_index(_stale)
                except Exception:
                    # Already absent (cold deploy / already migrated).
                    pass
            await db.horse_daily_check_logs.create_index(
                [("horse_id", 1), ("checked_at", -1)],
                name="hdcl_horse_checked_at",
            )
            await db.horse_daily_check_logs.create_index(
                [("barn_id", 1), ("horse_id", 1), ("checked_at", -1)],
                name="hdcl_barn_horse_checked_at",
            )
            await db.horse_daily_check_logs.create_index(
                [("barn_id", 1), ("check_type", 1), ("checked_at", -1)],
                name="hdcl_barn_check_type_checked_at",
            )
            await db.horse_daily_check_logs.create_index(
                [("task_id", 1)],
                name="hdcl_task_id",
                sparse=True,
            )
            # WS-D4 replay of a held write (field_reliability.held_repeat).
            # Not unique: rows opened before the replay fix may repeat.
            await db.sync_conflicts.create_index(
                [("barn_id", 1), ("kind", 1), ("incoming_client_write_id", 1)],
                name="sc_barn_kind_incoming_cwid",
            )

            await db.horse_ledger_alerts.create_index(
                [("horse_id", 1), ("opened_at", -1)]
            )
            await db.horse_ledger_alerts.create_index(
                [("barn_id", 1), ("severity", 1), ("closed_at", 1)]
            )
            # Phase 1-D: 1-A planned `opened_at` but 1-D ships with
            # `first_seen_at` / `last_seen_at`. Add the live shape
            # without dropping the legacy index (no existing deployment
            # has alert rows yet — 1-D is the first write).
            await db.horse_ledger_alerts.create_index(
                [("horse_id", 1), ("alert_type", 1), ("status", 1)],
                name="hla_horse_type_status",
            )
            await db.horse_ledger_alerts.create_index(
                [("barn_id", 1), ("status", 1), ("last_seen_at", -1)],
                name="hla_barn_status_last_seen",
            )
            # Phase 1-D Round-1: sort by explicit severity_rank, not
            # the lexical `severity` string.
            await db.horse_ledger_alerts.create_index(
                [("horse_id", 1), ("status", 1), ("severity_rank", -1),
                 ("last_seen_at", -1)],
                name="hla_horse_status_rank_last_seen",
            )
            await db.horse_ledger_alert_events.create_index(
                [("alert_id", 1), ("ts", 1)],
                name="hlae_alert_ts",
            )
            await db.horse_ledger_alert_events.create_index(
                [("horse_id", 1), ("ts", -1)],
                name="hlae_horse_ts",
            )
            await db.horse_ledger_alert_events.create_index(
                [("barn_id", 1), ("ts", -1)],
                name="hlae_barn_ts",
            )
            # Phase HorseOps-1E — owner service requests live alongside
            # operational rows in `service_requests`, discriminated by
            # `source="owner_care_ledger"`. This index backs the owner-
            # scoped query path AND the rate-limit count query.
            await db.service_requests.create_index(
                [("source", 1), ("barn_id", 1), ("horse_id", 1),
                 ("created_at", -1)],
                name="sr_source_barn_horse_created",
            )
            await db.service_requests.create_index(
                [("source", 1), ("owner_user_id", 1), ("horse_id", 1),
                 ("created_at", -1)],
                name="sr_owner_horse_created",
            )

            await db.horse_owner_visibility_policy.create_index(
                "horse_id", unique=True,
            )
            # Phase HorseOps-1F — one barn-wide owner-visibility
            # template per facility. Applying the template still
            # writes the locked per-horse policy rows above; this
            # index just keeps the template source idempotent.
            await db.horse_owner_visibility_templates.create_index(
                "barn_id", unique=True,
                name="hovt_barn_unique",
            )

            await db.horse_ledger_audit.create_index(
                [("horse_id", 1), ("ts", -1)]
            )
            await db.horse_ledger_audit.create_index(
                [("barn_id", 1), ("ts", -1)]
            )
            await db.horse_ledger_audit.create_index(
                [("actor_user_id", 1), ("ts", -1)]
            )
            # core/trainer_elsewhere.py reads a trainer's lessons and standing holds across barns on each offer and
            # booking, so no barn_id leads these. Its own step: a failure costs only speed, so it's logged by name and
            # never stops a boot, and it adds no wait of its own when the store can't be reached.
            try:
                for trainer_field in ("trainer_id", "trainer_user_id", "substitute_trainer_id"):
                    await db.lessons.create_index([(trainer_field, 1), ("start_time", 1)], name=f"lessons_by_{trainer_field}_start")
                await db.lesson_openings.create_index([("trainer_user_id", 1), ("status", 1)], name="lesson_openings_by_trainer")
                await db.lesson_standing_commitments.create_index([("opening_id", 1), ("ends_on", 1)], name="lesson_commitments_by_opening_only")
            except Exception:
                logger.exception("trainer-elsewhere index creation failed; reads across barns stay correct, only slower")
            # #1746: the dashboard's lessons tile and the staff list of a day's lessons read one barn's starts in a
            # window of dates. Not unique; created only if no index on those keys exists under any name
            # (_ensure_index_on_keys), so one made by hand cannot stop it. Its own step: a failure costs only speed.
            try:
                await _ensure_index_on_keys(db.lessons, [("barn_id", 1), ("start_time", 1)])
            except Exception:
                logger.exception("lessons-by-barn index creation failed; the lessons tile and list stay correct, only slower")
            # core/signed_copy_footing reads each shown lesson's substitution events by lesson (EVENTS_INDEX there), so
            # the index is made here and a manager's first panel view never starts an index build (#1747, the lead,
            # 28 Nov 2026). Its own step: a failure costs only speed, so it is logged and never stops a boot.
            try:
                await _ensure_index_on_keys(db.lesson_training_events, [("record_id", 1), ("event_type", 1), ("created_at", 1)])
            except Exception as exc:  # noqa: BLE001 - its type and code only: a message can name the database
                code = getattr(exc, "code", None)
                logger.warning("substitution-events index creation failed: %s%s; the panel's reads stay correct, only slower",
                               type(exc).__name__, f" (code {code})" if code is not None else "")
            runtime_state.mark_index_block("horse_ledger", True)
        except Exception:
            logger.exception("HorseOps-1A index creation failed (non-fatal in dev)")
            runtime_state.mark_index_block("horse_ledger", False)
            if (os.environ.get("APP_ENV") or "development").lower() == "production":
                raise

        try:
            from core import event_estimate_reviews
            if event_estimate_reviews.enabled():
                await event_estimate_reviews.indexes(db)
                runtime_state.mark_index_block("estimate_review", True)
            else:
                runtime_state.mark_index_block_skipped("estimate_review")
        except Exception:
            logger.exception("Estimate review index creation failed (non-fatal in dev)")
            runtime_state.mark_index_block("estimate_review", False)
            if (os.environ.get("APP_ENV") or "development").lower() == "production":
                raise

        async def _materialize_loop():
            await asyncio.sleep(60)
            engine_loop = TaskEngine(db, _track)
            while True:
                try:
                    n = await engine_loop.materialize_all()
                    if n:
                        logger.info("Task engine: rolling materialization created %d tasks.", n)
                except Exception:
                    logger.exception("Materialization loop failed")
                    runtime_state.mark_job_failure("task_materializer")
                # G1 WS-E (ES-FEAT-DOCUMENTS-010): expiring and expired horse
                # documents are announced once each to the owner and the managers.
                try:
                    from core.horse_documents import sweep_document_expiry
                    counts = await sweep_document_expiry(db)
                    if any(counts.values()):
                        logger.info("Document expiry sweep: %s", counts)
                except Exception:
                    logger.exception("Document expiry sweep failed")
                    runtime_state.mark_job_failure("task_materializer")
                # G1 WS-E (ES-FEAT-CARE-017): care that was not done is recorded
                # and the managers told, once per task.
                try:
                    from core.care_lifecycle import sweep_missed_care
                    from task_engine import DEFAULT_TENANT_ID as _tenant
                    missed = await sweep_missed_care(db, tenant_id=_tenant)
                    if missed:
                        logger.info("Missed-care sweep stamped %d tasks.", missed)
                except Exception:
                    logger.exception("Missed-care sweep failed")
                    runtime_state.mark_job_failure("task_materializer")
                await asyncio.sleep(15 * 60)

        if os.environ.get("DISABLE_TASK_MATERIALIZER", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_materialize_loop())

        # FF-04-R013: adulthood transition cases open, notify and complete. Its
        # own job, so turning the task materializer off does not stop it; each
        # pass is a no-op unless IDENTITY_FEATURES names adulthood_transition.
        async def _adulthood_loop():
            await asyncio.sleep(5 * 60)
            while True:
                try:
                    from core.adulthood import sweep as adulthood_sweep
                    adult_counts = await adulthood_sweep(db)
                    if any(adult_counts.values()):
                        logger.info("Adulthood transition sweep: %s", adult_counts)
                except Exception:
                    logger.exception("Adulthood transition sweep failed")
                    runtime_state.mark_job_failure("adulthood_transition")
                try:
                    # Turning 18 PR 3 (#1672): links whose rider took over the billing before an acceptance hook
                    # ran, or whose read failed; a no-op unless IDENTITY_FEATURES names billing_takeover_ends_link.
                    from core.billing_takeover import sweep as takeover_sweep
                    takeover_counts = await takeover_sweep(db)
                    if any(takeover_counts.values()):
                        logger.info("Billing takeover sweep: %s", takeover_counts)
                except Exception:   # reported against the loop's own job
                    logger.exception("Billing takeover sweep failed")
                    runtime_state.mark_job_failure("adulthood_transition")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_ADULTHOOD_TRANSITION", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_adulthood_loop())

        # FF-42-R006: emergency access grants close at 60 minutes, the barn is
        # told, and overdue reviews are flagged; a no-op unless IDENTITY_FEATURES
        # names break_glass.
        async def _break_glass_loop():
            await asyncio.sleep(2 * 60)
            while True:
                try:
                    from core.break_glass import sweep as break_glass_sweep
                    glass_counts = await break_glass_sweep(db)
                    if any(glass_counts.values()):
                        logger.info("Break-glass sweep: %s", glass_counts)
                except Exception:
                    logger.exception("Break-glass sweep failed")
                    runtime_state.mark_job_failure("break_glass")
                await asyncio.sleep(5 * 60)

        if os.environ.get("DISABLE_BREAK_GLASS", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_break_glass_loop())

        # FF-14-R006: expired lesson package credits are forfeit or held as refund due,
        # per each purchase's terms (Finance's apply_expiry), only while TRAINING_FEATURES
        # names packages and credit_expiry; with packages alone it only resends owed notices.
        async def _package_credit_expiry_loop():
            await asyncio.sleep(10 * 60)
            while True:
                try:
                    from core.package_expiry_sweep import failed as package_expiry_failed, sweep as package_expiry_sweep
                    expiry_counts = await package_expiry_sweep(db)
                    if any(expiry_counts.values()):
                        logger.info("Package credit expiry sweep: %s", expiry_counts)
                    if package_expiry_failed(expiry_counts):  # a purchase that raised, or a notice still owed
                        runtime_state.mark_job_failure("package_credit_expiry")
                except Exception:
                    logger.exception("Package credit expiry sweep failed")
                    runtime_state.mark_job_failure("package_credit_expiry")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_PACKAGE_CREDIT_EXPIRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_package_credit_expiry_loop())

        # FF-36-R001: an event estimate shared for planning and left unanswered for 30 days is recorded expired and
        # whoever sent it is told in the app and by email; a no-op unless both estimate review switches are on.
        async def _estimate_expiry_loop():
            await asyncio.sleep(11 * 60)
            while True:
                try:
                    from core.event_estimate_reviews import expire_unanswered
                    estimate_counts = await expire_unanswered(db)
                    if any(estimate_counts.values()):
                        logger.info("Estimate expiry sweep: %s", estimate_counts)
                    if estimate_counts.get("error") or estimate_counts.get("notice_pending"):
                        runtime_state.mark_job_failure("estimate_expiry")
                except Exception:
                    logger.exception("Estimate expiry sweep failed")
                    runtime_state.mark_job_failure("estimate_expiry")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_ESTIMATE_EXPIRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_estimate_expiry_loop())

        # Founder Q24-2 (15 Nov 2026): a daily in-app notice to the people who decide provider credentials while any
        # wait, with how many are overdue (core/provider_credential_queue_notices); a no-op unless PROVIDER_FEATURES
        # names credentials.
        async def _provider_credential_queue_notice_loop():
            await asyncio.sleep(13 * 60)
            while True:
                try:
                    from core.provider_credential_queue_notices import run_tick as credential_queue_tick
                    outcome = await credential_queue_tick(db)
                    if outcome.get("sent"):
                        logger.info("Provider credential queue notices: %s", outcome)
                except Exception:
                    logger.exception("Provider credential queue notices failed")
                    runtime_state.mark_job_failure("provider_credential_queue_notices")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_PROVIDER_CREDENTIAL_QUEUE_NOTICES", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_provider_credential_queue_notice_loop())

        # Founder C81: a merge's record move finishes with nobody watching; a no-op unless HLC_FEATURES names it.
        async def _horse_merge_sweep_loop():
            while True:
                await asyncio.sleep(60)
                try:
                    from core import horse_merge_preview, horse_merge_run
                    if horse_merge_preview.enabled():
                        merge_counts = await horse_merge_run.sweep(db)
                        if merge_counts["failed"]:  # a run or a notice that raised; the rest went on
                            runtime_state.mark_job_failure("horse_merge_sweep")
                except Exception:
                    logger.exception("Horse merge sweep failed")
                    runtime_state.mark_job_failure("horse_merge_sweep")

        if os.environ.get("DISABLE_HORSE_MERGE_SWEEP", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_horse_merge_sweep_loop())

        # A sale to another barn whose history copy failed is finished with nobody watching (an accepted transfer
        # has no Accept to press again).
        async def _sale_arrival_sweep_loop():
            legacy_checked = False
            while True:
                await asyncio.sleep(120)
                try:
                    from core import horse_moves
                    if not legacy_checked:   # once per boot: sales from before #1219 (a count unless the setting is on)
                        legacy_checked = True     # tried once either way; a failure here never stops the sweep below
                        try:
                            legacy = await horse_moves.mark_legacy_sale_arrivals(db, mark=horse_moves.legacy_sale_carry_on())
                            if legacy["moved_during_sale"]:   # left for a person: shown on /api/health/ready, not only logged
                                runtime_state.mark_job_failure("sale_arrival_sweep")
                        except Exception:
                            logger.exception("Legacy sale carry marker failed")
                            runtime_state.mark_job_failure("sale_arrival_sweep")
                    arrival_counts = await horse_moves.sweep_sale_arrivals(db)
                    if arrival_counts["failed"] or arrival_counts["stalled"]:   # stalled: an acceptance to look at
                        runtime_state.mark_job_failure("sale_arrival_sweep")
                except Exception:
                    logger.exception("Sale arrival sweep failed")
                    runtime_state.mark_job_failure("sale_arrival_sweep")

        if os.environ.get("DISABLE_SALE_ARRIVAL_SWEEP", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_sale_arrival_sweep_loop())

        # FF-15-R010 slice 5b (lead D6): lesson notices still owed are retried, oldest first in a bounded batch,
        # with their fixed ids; a no-op unless TRAINING_FEATURES names lesson_notices.
        async def _lesson_notice_retry_loop():
            await asyncio.sleep(7 * 60)
            while True:
                try:
                    from core.lesson_notices import sweep as lesson_notice_sweep
                    notice_counts = await lesson_notice_sweep(db)
                    if notice_counts.get("sent"):
                        logger.info("Lesson notice retry sweep: %s", notice_counts)
                    if notice_counts.get("failed") or notice_counts.get("stuck"):  # a write failed, or a notice still owed after an earlier try
                        runtime_state.mark_job_failure("lesson_notice_retry")
                except Exception:
                    logger.exception("Lesson notice retry sweep failed")
                    runtime_state.mark_job_failure("lesson_notice_retry")
                await asyncio.sleep(15 * 60)

        if os.environ.get("DISABLE_LESSON_NOTICE_RETRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_lesson_notice_retry_loop())

        # CAL-10: retained credentials and owed notices outlive public imports.
        async def _calendar_link_expiry_loop():
            from core import training_features

            prepared = False
            while True:
                try:
                    if training_features.calendar_link_retention_enabled():
                        from core import calendar_link_connections
                        if not prepared:
                            await calendar_link_connections.prepare_expiry(db)
                            prepared = True
                        counts = await calendar_link_connections.sweep_expired(db)
                        if counts["errors"]:
                            logger.warning("Calendar link expiry pass reported %d errors", counts["errors"])
                            runtime_state.mark_job_failure("calendar_link_expiry")
                except Exception:
                    # A storage exception can contain private record data.
                    logger.error("Calendar link expiry sweep failed")
                    runtime_state.mark_job_failure("calendar_link_expiry")
                await asyncio.sleep(24 * 60 * 60)

        if os.environ.get("DISABLE_CALENDAR_LINK_EXPIRY", "").lower() not in ("1", "true", "yes"):
            calendar_expiry = asyncio.create_task(_calendar_link_expiry_loop())

        async def _safeguarding_decision_retry_loop():
            while True:
                await asyncio.sleep(60)
                try:
                    from core.safeguarding import sweep_decision_effects
                    counts = await sweep_decision_effects(db)
                    if counts["failed"]:
                        runtime_state.mark_job_failure("safeguarding_decision_retry")
                except Exception:
                    # Driver exceptions can contain private document values.
                    logger.error("Safeguarding decision recovery sweep failed")
                    runtime_state.mark_job_failure("safeguarding_decision_retry")

        if os.environ.get("DISABLE_SAFEGUARDING_DECISION_RETRY", "").lower() not in ("1", "true", "yes"):
            safeguarding_retry = asyncio.create_task(_safeguarding_decision_retry_loop())

        async def _group_waitlist_booking_loop():
            from core import lesson_group_vacancies
            indexed = False
            while True:
                try:
                    if operations_router is not None and lesson_group_vacancies.available():
                        if not indexed:
                            await lesson_group_vacancies.prepare_sweep(db)
                            indexed = True
                        if await lesson_group_vacancies.sweep(db, operations_router):
                            runtime_state.mark_job_failure("group_waitlist_booking")
                except Exception:
                    logger.exception("Group waitlist booking sweep failed")
                    runtime_state.mark_job_failure("group_waitlist_booking")
                await asyncio.sleep(60)

        if os.environ.get("DISABLE_GROUP_WAITLIST_RETRY", "").lower() not in ("1", "true", "yes"):
            group_retry = asyncio.create_task(_group_waitlist_booking_loop())

        # Founder 11c, PR C2: training hand-over notices still owed are retried, a bounded batch, with their fixed ids.
        async def _handover_notice_retry_loop():
            await asyncio.sleep(8 * 60)
            while True:
                try:
                    from core.handover_notices import sweep as handover_notice_sweep
                    handover_counts = await handover_notice_sweep(db)
                    if handover_counts.get("sent"):
                        logger.info("Hand-over notice retry sweep: %s", handover_counts)
                    if handover_counts.get("failed") or handover_counts.get("stuck"):  # a write failed, or still owed after an earlier try
                        runtime_state.mark_job_failure("handover_notice_retry")
                except Exception:
                    logger.exception("Hand-over notice retry sweep failed")
                    runtime_state.mark_job_failure("handover_notice_retry")
                await asyncio.sleep(15 * 60)

        if os.environ.get("DISABLE_HANDOVER_NOTICE_RETRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_handover_notice_retry_loop())

        # C73 (founder 3 Nov): each owner is told once that the barn holds standing care authority over the
        # horse's turnout time until they choose; a no-op unless the C72 turnout switches are on.
        async def _c73_owner_notice_loop():
            await asyncio.sleep(15 * 60)
            while True:
                try:
                    from core.turnout_approvals import c73_notice_sweep
                    c73_counts = await c73_notice_sweep(db)
                    if c73_counts.get("told"):
                        logger.info("C73 owner notice sweep: %s", c73_counts)
                    if c73_counts.get("failed"):  # a horse whose notice raised; the rest went on
                        runtime_state.mark_job_failure("facility_authority_notice")
                except Exception:
                    logger.exception("C73 owner notice sweep failed")
                    runtime_state.mark_job_failure("facility_authority_notice")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_C73_OWNER_NOTICE", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_c73_owner_notice_loop())

        # FF-34-R006: reminders on days 1, 4 and 10 after a failed barn-invoice payment
        # (Finance's payment_recovery); a no-op unless FINANCE_FEATURES names payment_recovery.
        async def _payment_recovery_loop():
            await asyncio.sleep(12 * 60)
            while True:
                try:
                    from core.payment_recovery import sweep as payment_recovery_sweep
                    recovery_counts = await payment_recovery_sweep(db)
                    if recovery_counts.get("sent"):
                        logger.info("Payment recovery sweep: %s", recovery_counts)
                    if recovery_counts.get("failed"):  # an invoice that raised
                        runtime_state.mark_job_failure("payment_recovery")
                except Exception:
                    logger.exception("Payment recovery sweep failed")
                    runtime_state.mark_job_failure("payment_recovery")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_PAYMENT_RECOVERY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_payment_recovery_loop())

        # FF-48-R005 (lead 9 Nov 2026, consent draft 7.3): a rider-health purge that failed during account deletion
        # is retried, at most five times per account; after that support sees "purge failed" on the account.
        async def _rider_health_purge_retry_loop():
            await asyncio.sleep(9 * 60)
            while True:
                try:
                    from core.account_lifecycle import retry_rider_health_purges
                    purge_counts = await retry_rider_health_purges(db)
                    if purge_counts.get("purged") or purge_counts.get("stopped") or purge_counts.get("resolved"):
                        logger.info("Rider health purge retry sweep: %s", purge_counts)
                    if purge_counts.get("failed"):  # a deleted account's readings are still stored
                        runtime_state.mark_job_failure("rider_health_purge_retry")
                except Exception:
                    logger.exception("Rider health purge retry sweep failed")
                    runtime_state.mark_job_failure("rider_health_purge_retry")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_RIDER_HEALTH_PURGE_RETRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_rider_health_purge_retry_loop())

        # FF-30-R006: a completed DocuSign agreement whose signed copy could not be checked and kept right after
        # completion is tried again hourly (at most 50 a pass, five tries each). No-op unless the switch is on.
        async def _docusign_signed_copy_retry_loop():
            await asyncio.sleep(13 * 60)
            while True:
                await _docusign_signed_copy_retry_pass(db)
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_DOCUSIGN_SIGNED_COPY_RETRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_docusign_signed_copy_retry_loop())

        # FF-43-R002 (the deletion preview promises it): a tack list, recurring orders, saved report settings or a Gmail
        # connection that a deletion could not remove is finished on the next hourly pass, and so is an interest in a
        # barn's opening linked to the person meanwhile, a request of theirs to a provider or a barn, their details
        # on the profile for their role, or a contact block they made or are named by, or their contact gates.
        async def _deletion_removal_retry_loop():
            await asyncio.sleep(11 * 60)
            while True:
                try:
                    from core.account_lifecycle import finish_removals_of_deleted_accounts
                    removal_counts = await finish_removals_of_deleted_accounts(db)
                    if (removal_counts.get("removed") or removal_counts.get("gmail_revoked")
                            or removal_counts.get("credentials_closed") or removal_counts.get("interests_cleared")
                            or removal_counts.get("requests_cleared") or removal_counts.get("profiles_cleared")
                            or removal_counts.get("contact_blocks_cleared")):
                        logger.info("Deletion removal retry sweep: %s", removal_counts)
                    if removal_counts.get("failed"):
                        runtime_state.mark_job_failure("deletion_removal_retry")
                except Exception:
                    logger.exception("Deletion removal retry sweep failed")
                    runtime_state.mark_job_failure("deletion_removal_retry")
                await asyncio.sleep(60 * 60)

        if os.environ.get("DISABLE_DELETION_REMOVAL_RETRY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_deletion_removal_retry_loop())

        # ---------- Notification dispatcher ----------
        async def _notification_dispatcher_supervisor(mailer_handle):
            # Belt-and-suspenders alongside start_dispatcher's own
            # ensure_indexes try/except: if start_dispatcher ever exits
            # unexpectedly for any OTHER reason (its while True loop already
            # catches exceptions from drain_once, but nothing upstream of
            # that loop is guaranteed forever), restart it rather than
            # letting the task die silently with an unretrieved exception.
            while True:
                try:
                    await start_notification_dispatcher(db, mailer_handle)
                    logger.error("Notification dispatcher exited unexpectedly; restarting.")
                    runtime_state.mark_job_failure("notifications")
                except Exception:
                    logger.exception("Notification dispatcher crashed; restarting")
                    runtime_state.mark_job_failure("notifications")
                await asyncio.sleep(15)

        if os.environ.get("DISABLE_NOTIFICATIONS", "").lower() not in ("1", "true", "yes"):
            mailer_handle = {"send": send_email, "render": render_email}
            asyncio.create_task(_notification_dispatcher_supervisor(mailer_handle))

        # ---------- Owner daily digest scheduler (Phase-C) ----------
        if os.environ.get("DISABLE_OWNER_DIGEST", "").lower() not in ("1", "true", "yes"):
            try:
                await ensure_digest_indexes(db)
                runtime_state.mark_index_block("owner_digest", True)
            except Exception:
                logger.exception("Could not create digest indexes")
                runtime_state.mark_index_block("owner_digest", False)

            async def _digest_loop():
                # Default delivery hour is 07:00 barn-local; we use UTC offset for simplicity.
                target_hour = int(os.environ.get("OWNER_DIGEST_HOUR_UTC", "7"))
                mailer = {"send": send_email, "render": render_email}
                await asyncio.sleep(30)  # let startup settle
                while True:
                    try:
                        now = datetime.now(timezone.utc)
                        if now.hour == target_hour:
                            res = await run_daily_digest_pass(db, mailer)
                            if res.get("sent"):
                                logger.info("Owner digest pass: sent=%d skipped=%d",
                                            res["sent"], res["skipped"])
                    except Exception:
                        logger.exception("Owner digest loop iteration failed")
                        runtime_state.mark_job_failure("owner_digest")
                    # Sleep until top of next hour
                    now = datetime.now(timezone.utc)
                    seconds_to_next_hour = 3600 - (now.minute * 60 + now.second)
                    await asyncio.sleep(max(60, seconds_to_next_hour))

            asyncio.create_task(_digest_loop())
        else:
            # Disabled by configuration: nothing to ensure. Report it as
            # skipped so `indexes_ensured` is not held false forever by a
            # block that will never run (see core/runtime_state.py).
            runtime_state.mark_index_block_skipped("owner_digest")

        # ---------- Owner weekly recap scheduler (lightweight, Sunday-evening) ----------
        if os.environ.get("DISABLE_OWNER_WEEKLY_RECAP", "").lower() not in ("1", "true", "yes"):
            async def _weekly_recap_loop():
                # Default: Sunday 18:00 UTC. Override via env if needed.
                target_dow = int(os.environ.get("OWNER_WEEKLY_RECAP_DOW", "6"))  # Mon=0 .. Sun=6
                target_hour = int(os.environ.get("OWNER_WEEKLY_RECAP_HOUR_UTC", "18"))
                mailer = {"send": send_email, "render": render_email}
                await asyncio.sleep(45)  # let startup settle (slight offset from daily digest)
                while True:
                    try:
                        now = datetime.now(timezone.utc)
                        if now.weekday() == target_dow and now.hour == target_hour:
                            res = await run_weekly_recap_pass(db, mailer, now=now)
                            if res.get("sent"):
                                logger.info("Owner weekly recap: sent=%d skipped=%d week=%s",
                                            res["sent"], res["skipped"], res["for_week"])
                    except Exception:
                        logger.exception("Owner weekly recap loop iteration failed")
                        runtime_state.mark_job_failure("owner_weekly_recap")
                    # Sleep until top of next hour
                    now = datetime.now(timezone.utc)
                    seconds_to_next_hour = 3600 - (now.minute * 60 + now.second)
                    await asyncio.sleep(max(60, seconds_to_next_hour))

            asyncio.create_task(_weekly_recap_loop())

        # Kick off the daily nudge scheduler (24h interval, 6h warm-up after boot).
        async def _nudge_loop():
            await asyncio.sleep(6 * 3600)  # initial delay so server is warm + first nudges aren't spam
            while True:
                try:
                    result = await send_nudges(None, "EquineSync Concierge", min_days=3, cooldown_hours=24)
                    logger.info("Daily nudge run: %s", {k: v for k, v in result.items() if k != "detail"})
                    await _track("admin.nudges_run", {"trigger": "auto_daily", "sent": result.get("sent"), "candidates": result.get("candidates")}, None)
                except Exception:
                    logger.exception("Auto nudge loop failed")
                    runtime_state.mark_job_failure("auto_nudges")
                await asyncio.sleep(24 * 3600)

        if os.environ.get("DISABLE_AUTO_NUDGES", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_nudge_loop())

        # ---------- FD-2026-09-28-38 item 4: provider care reminders ----------
        # Daily pass: seven days before and on the due date, once each, under the
        # provider's name, through the minor-safety chokepoint for email.
        async def _care_reminders_loop():
            await asyncio.sleep(20 * 60)  # let the server warm up
            while True:
                try:
                    from routes.provider_care_reminders import run_daily_pass
                    result = await run_daily_pass(db)
                    logger.info("Care reminder pass: %s", result)
                except Exception:
                    logger.exception("Care reminder loop failed")
                    runtime_state.mark_job_failure("care_reminders")
                try:   # Providers 4d: recommendations undecided for seven days, on its own so neither pass stops the other
                    from core.provider_recommendations import remind_undecided
                    logger.info("Recommendation reminder pass: %s", await remind_undecided(db))
                except Exception:
                    logger.exception("Recommendation reminder pass failed")
                    runtime_state.mark_job_failure("care_reminders")
                await asyncio.sleep(24 * 3600)

        if os.environ.get("DISABLE_CARE_REMINDERS", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_care_reminders_loop())

        # Prospective AI workflow cancellation cleanup only. Durable bounded
        # File journals survive restart; this never resumes generation or saves.
        from core.ai_workflow_cleanup import enabled as workflow_cleanup_enabled, consume as consume_workflow_cleanup
        if workflow_cleanup_enabled():
            from services.ai_draft_extractor import OpenAIDraftExtractor
            asyncio.create_task(consume_workflow_cleanup(db, OpenAIDraftExtractor()))

        # ---------- FD-2026-09-28-38 item 5: recurring provider invoices and reminders ----------
        async def _provider_invoice_automation_loop():
            await asyncio.sleep(25 * 60)
            while True:
                try:
                    from routes.service_provider_payments import run_daily_invoice_automation
                    result = await run_daily_invoice_automation(db)
                    logger.info("Provider invoice automation pass: %s", result)
                except Exception:
                    logger.exception("Provider invoice automation loop failed")
                    runtime_state.mark_job_failure("provider_invoice_automation")
                await asyncio.sleep(24 * 3600)

        if os.environ.get("DISABLE_PROVIDER_INVOICE_AUTOMATION", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_provider_invoice_automation_loop())

        # ---------- FD-2026-10-02-41: automatic monthly barn invoices (per-barn opt-in) ----------
        async def _barn_recurring_automation_loop():
            await asyncio.sleep(35 * 60)
            while True:
                try:
                    from routes.recurring_charges import run_daily_recurring_automation
                    result = await run_daily_recurring_automation(db)
                    logger.info("Barn monthly invoice automation pass: %s", result)
                except Exception:
                    logger.exception("Barn monthly invoice automation loop failed")
                    runtime_state.mark_job_failure("barn_recurring_automation")
                await asyncio.sleep(24 * 3600)

        if os.environ.get("DISABLE_BARN_RECURRING_AUTOMATION", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_barn_recurring_automation_loop())

        # Trainer schedules retain their separate, default-off domain opt-in.
        async def _trainer_invoice_automation_loop():
            await asyncio.sleep(35 * 60)
            while True:
                try:
                    from core.trainer_invoice_operations import run_scheduled as run_trainer_invoice_schedules
                    result = await run_trainer_invoice_schedules(db)
                    logger.info("Trainer invoice automation pass: %s", result)
                except Exception:
                    logger.exception("Trainer invoice automation loop failed")
                    runtime_state.mark_job_failure("trainer_invoice_automation")
                await asyncio.sleep(24 * 3600)

        if os.environ.get("ENABLE_TRAINER_INVOICE_AUTOMATION", "false").lower() in ("1", "true", "yes"):
            asyncio.create_task(_trainer_invoice_automation_loop())

        # ---------- Phase 15.D — Subscription email dispatcher ----------
        # Consumes `subscriptions.pending_emails` (populated by 15.B webhook
        # handlers via $addToSet). Runs every 15 minutes; per-row try/except
        # inside the pass keeps a single bad row from halting the loop.
        if os.environ.get("DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER", "").lower() not in ("1", "true", "yes"):
            from services.subscription_email_dispatcher import run_subscription_email_pass
            from core.free_period_notices import run_free_period_notice_pass

            async def _subscription_email_loop():
                # Slight stagger so it doesn't share boot-time with other loops.
                await asyncio.sleep(120)
                mailer = {"send": send_email, "render": render_email}
                interval_seconds = int(os.environ.get(
                    "SUBSCRIPTION_EMAIL_INTERVAL_SECONDS", "900"))  # 15 minutes
                while True:
                    try:
                        # P01-E (D-08, F-06-1): each automatic pass leaves a job row (fail-open).
                        stats = await audit.job_pass("subscription_email_pass", run_subscription_email_pass(db, mailer))
                        if any(stats.get(k) for k in ("sent", "failed", "held", "permanent_failures", "unknown_pulled")):
                            logger.info("Subscription email pass: %s", stats)
                    except Exception:
                        logger.exception("Subscription email loop iteration failed")
                        runtime_state.mark_job_failure("subscription_email_dispatcher")
                    try:
                        # PR F: the notice before a free period ends (core/free_period_notices.py), under this
                        # loop's switch and behind FINANCE_FEATURES=free_period: off, the pass is not run and leaves
                        # no job row.
                        from core import finance_features
                        if finance_features.enabled(finance_features.FREE_PERIOD):
                            notices = await audit.job_pass("free_period_notice_pass", run_free_period_notice_pass(db))
                            if any(notices.get(k) for k in ("sent", "failed", "held")):
                                logger.info("Free period notice pass: %s", notices)
                    except Exception:
                        logger.exception("Free period notice pass failed")
                        runtime_state.mark_job_failure("subscription_email_dispatcher")
                    await asyncio.sleep(max(60, interval_seconds))

            asyncio.create_task(_subscription_email_loop())

        # ---------- G1 (second slice) — Dunning engine automatic tick ----------
        # Walks every past_due/mid-dunning subscription's staged-nonpayment
        # clock forward (day 31/45/60), same run_dunning_tick pass
        # POST /admin/billing/dunning/tick calls on demand. Same shape as the
        # subscription-email loop just above (sleep-loop task, its own
        # DISABLE_* flag, per-iteration try/except so one bad row never
        # halts the loop) — the first slice's docstring claim that "this
        # codebase has no cron/worker infrastructure" was an oversight;
        # this loop uses the exact infrastructure already sitting right
        # here for the other dispatchers.
        if os.environ.get("DISABLE_DUNNING_TICK", "").lower() not in ("1", "true", "yes"):
            from core.dunning import run_dunning_tick

            async def _dunning_loop():
                # Stagger similarly to the subscription-email loop so both
                # don't share boot-time.
                await asyncio.sleep(180)
                interval_seconds = int(os.environ.get(
                    "DUNNING_TICK_INTERVAL_SECONDS", "3600"))  # hourly default
                while True:
                    try:
                        # P01-E (D-08, F-06-1): each automatic tick leaves a job row (fail-open).
                        result = await audit.job_pass("dunning_tick", run_dunning_tick(db))
                        if result["stats"].get("advanced"):
                            logger.info("Dunning tick: %s", result["stats"])
                    except Exception:
                        logger.exception("Dunning tick loop iteration failed")
                        runtime_state.mark_job_failure("dunning_tick")
                    await asyncio.sleep(max(60, interval_seconds))

            asyncio.create_task(_dunning_loop())

        # Community-help alert escalation (core/community_help.py). Escalates
        # every alert unacknowledged for 24 hours to the barn admin/manager;
        # the same run_community_help_escalation_tick pass that
        # POST /community-help/escalations/run runs on demand per barn. Its
        # own DISABLE_* flag so the loop can stay off for the staged-automation
        # window (cutover plan §4.5) while the manual pass still works.
        if os.environ.get("DISABLE_COMMUNITY_HELP_ESCALATION", "").lower() not in ("1", "true", "yes"):
            from core.community_help import run_community_help_escalation_tick

            async def _community_help_escalation_loop():
                await asyncio.sleep(240)
                interval_seconds = int(os.environ.get(
                    "COMMUNITY_HELP_ESCALATION_INTERVAL_SECONDS", "900"))  # every 15 minutes
                while True:
                    try:
                        result = await run_community_help_escalation_tick(db)
                        if result["stats"].get("escalated"):
                            logger.info("Community-help escalation tick: %s", result["stats"])
                    except Exception:
                        logger.exception("Community-help escalation loop iteration failed")
                        runtime_state.mark_job_failure("community_help_escalation")
                    await asyncio.sleep(max(60, interval_seconds))

            asyncio.create_task(_community_help_escalation_loop())

        # FF-46-R009 C.4: on each handover date the departing provider's own grants end
        # (core/provider_succession.run_handovers, also on demand at
        # POST /api/admin/provider-successions/run); a no-op unless PROVIDER_FEATURES
        # names succession.
        async def _provider_succession_handover_loop():
            await asyncio.sleep(30 * 60)
            while True:
                try:
                    from core import provider_succession
                    if provider_succession.enabled():
                        handover_counts = await provider_succession.run_handovers(db)
                        if any(handover_counts.values()):
                            logger.info("Provider succession handover pass: %s", handover_counts)
                        if handover_counts.get("error"):
                            runtime_state.mark_job_failure("provider_succession_handover")
                except Exception:
                    logger.exception("Provider succession handover loop failed")
                    runtime_state.mark_job_failure("provider_succession_handover")
                await asyncio.sleep(3600)

        if os.environ.get("DISABLE_PROVIDER_SUCCESSION_HANDOVER", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_provider_succession_handover_loop())

        # FF-46-R006 (founder, 28 Oct 2026): a sale ends a provider service plan and the provider is told
        # (core/provider_service_plans.end_sold_plans); a no-op unless PROVIDER_FEATURES names service_plans.
        async def _provider_service_plan_sweep_loop():
            await asyncio.sleep(35 * 60)
            while True:
                try:
                    from core import provider_service_plans
                    if provider_service_plans.enabled():
                        plan_counts = await provider_service_plans.end_sold_plans(db)
                        if plan_counts.get("ended"):
                            logger.info("Provider service plan sweep: %s", plan_counts)
                except Exception:
                    logger.exception("Provider service plan sweep failed")
                    runtime_state.mark_job_failure("provider_service_plan_sweep")
                await asyncio.sleep(3600)

        if os.environ.get("DISABLE_PROVIDER_SERVICE_PLAN_SWEEP", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_provider_service_plan_sweep_loop())

        # FF-46-R009 section A (founder B17, 27 Oct 2026): providers quiet for 365 days become dormant
        # (core/provider_dormancy.run_pass, also on demand at /admin/provider-dormancy/run); a no-op
        # unless PROVIDER_FEATURES names dormancy.
        async def _provider_dormancy_loop():
            await asyncio.sleep(40 * 60)
            while True:
                try:
                    from core import provider_dormancy
                    if provider_dormancy.enabled():
                        dormancy_counts = await provider_dormancy.run_pass(db)
                        if any(dormancy_counts.values()):
                            logger.info("Provider dormancy pass: %s", dormancy_counts)
                        if dormancy_counts.get("error"):
                            runtime_state.mark_job_failure("provider_dormancy")
                except Exception:
                    logger.exception("Provider dormancy loop failed")
                    runtime_state.mark_job_failure("provider_dormancy")
                await asyncio.sleep(86400)

        if os.environ.get("DISABLE_PROVIDER_DORMANCY", "").lower() not in ("1", "true", "yes"):
            asyncio.create_task(_provider_dormancy_loop())

        # Tack loan overdue notices (core/tack_loans.py, FF-25-R008): once per loan past its
        # expected return, to the item's owner side and the borrower. Default off; a no-op
        # unless FACILITY_FEATURES names tack_loans. Management can run it on demand.
        if os.environ.get("ENABLE_TACK_LOAN_OVERDUE_NOTICES", "false").lower() in ("1", "true", "yes"):
            from core.tack_loans import run_overdue_tick

            async def _tack_loan_overdue_loop():
                await asyncio.sleep(300)
                while True:
                    try:
                        result = await run_overdue_tick(db)
                        if result["stats"].get("overdue_noticed") or result["stats"].get("retried"):
                            logger.info("Tack loan overdue tick: %s", result["stats"])
                        if result["stats"].get("failed"):
                            # A notice that could not be sent shows on /api/health/ready, not only in the loan.
                            runtime_state.mark_job_failure("tack_loan_overdue")
                    except Exception:
                        logger.exception("Tack loan overdue loop iteration failed")
                        runtime_state.mark_job_failure("tack_loan_overdue")
                    await asyncio.sleep(3600)

            asyncio.create_task(_tack_loan_overdue_loop())

        # Retention and deletion job (core/retention.py, FD-2026-09-09-20).
        # One bounded pass a day over the four retention windows in
        # docs/SERVICE_PROVIDER_REGISTER.md §2, the same run_retention_job
        # pass POST /admin/retention/run runs on demand. Dry run unless
        # RETENTION_JOB_APPLY is true, so the loop can be on from cutover
        # while removal itself waits for the founder's review (§4.5).
        if os.environ.get("DISABLE_RETENTION_JOB", "").lower() not in ("1", "true", "yes"):
            from core.retention import apply_mode_enabled, ensure_retention_indexes, run_retention_job

            try:
                await ensure_retention_indexes(db)
                runtime_state.mark_index_block("retention", True)
            except Exception:
                logger.exception("Retention index creation failed (non-fatal in dev)")
                runtime_state.mark_index_block("retention", False)
                if (os.environ.get("APP_ENV") or "development").lower() == "production":
                    raise

            async def _retention_loop():
                await asyncio.sleep(300)
                interval_seconds = int(os.environ.get(
                    "RETENTION_JOB_INTERVAL_SECONDS", "86400"))  # daily default
                while True:
                    try:
                        result = await run_retention_job(db, apply=apply_mode_enabled(), trigger="loop")
                        logger.info("Retention job (%s): %s", result["mode"], result["totals"])
                    except Exception:
                        logger.exception("Retention job loop iteration failed")
                        runtime_state.mark_job_failure("retention_job")
                    await asyncio.sleep(max(3600, interval_seconds))

            asyncio.create_task(_retention_loop())
        else:
            # Disabled by configuration: nothing to ensure (same posture as
            # the owner-digest block above).
            runtime_state.mark_index_block_skipped("retention")

        # FF-05-R009: Gmail recurring checks; separate default-off opt-in, and
        # each pass is a no-op unless HLC_FEATURES names inbox_gmail.
        async def _inbox_recurrence_loop():
            await asyncio.sleep(40 * 60)
            while True:
                try:
                    from core.inbox_gmail import run_recurrence_once
                    from routes.ai_assistant import AI_DRAFT_ALLOWED_ROLES
                    result = await run_recurrence_once(db, AI_DRAFT_ALLOWED_ROLES)
                    logger.info("Inbox recurrence pass: %s", result)
                except Exception:
                    logger.exception("Inbox recurrence loop failed")
                    runtime_state.mark_job_failure("inbox_recurrence")
                await asyncio.sleep(24 * 3600)

        if os.environ.get("ENABLE_INBOX_RECURRENCE", "false").lower() in ("1", "true", "yes"):
            asyncio.create_task(_inbox_recurrence_loop())

        # Barn accounts to Attio (core/attio_barns.py); default-off opt-in. Switched off after barns were sent, it
        # still runs to take back what it owes (a closed barn, a deleted contact), and starts no new send.
        async def _attio_barn_loop():
            await asyncio.sleep(17 * 60)
            while True:
                try:
                    from core import attio_barns as barns
                    stats = await audit.job_pass("attio_barn_sync", barns.run_pass(db, started_by="schedule"))
                    if stats["failed"] or stats["include_problems"]:
                        runtime_state.mark_job_failure("attio_barn_sync")
                except Exception:
                    logger.exception("Attio barn pass failed")
                    runtime_state.mark_job_failure("attio_barn_sync")
                await asyncio.sleep(3600)

        attio_barns = False
        if os.environ.get("ENABLE_ATTIO_BARN_SYNC", "false").lower() in ("1", "true", "yes"):
            attio_barns = True
        elif (os.environ.get("ATTIO_API_KEY") or "").strip():
            try:
                attio_barns = bool(await db.attio_barns.find_one({"reached": True}, {"_id": 1}))
            except Exception:
                logger.exception("Attio barn rows could not be read; the job starts and looks again")
                attio_barns = True
            if attio_barns:
                # The job line at the end of startup reads only the switch, so it says attio_barn_sync=off.
                logger.info("attio_barn_sync is off and its job is running, only to take back what was sent before")
        if attio_barns:
            asyncio.create_task(_attio_barn_loop())

        # FF-44-R006: database watchdog behind /api/health/live, so the
        # platform restarts an instance whose database connection is stuck
        # (28 Oct 2026). Default-off opt-in; reads the database only to ping.
        async def _liveness_db_watchdog_loop():
            from core import db_watchdog
            watchdog = db_watchdog.arm(db_watchdog.threshold())
            while True:
                try:
                    await db_watchdog.watch(watchdog, lambda: db.command("ping"))
                except Exception:
                    logger.exception("Liveness database watchdog loop failed")
                    runtime_state.mark_job_failure("liveness_db_watchdog")
                    await asyncio.sleep(db_watchdog.INTERVAL)

        if os.environ.get("ENABLE_LIVENESS_DB_WATCHDOG", "false").lower() in ("1", "true", "yes"):
            asyncio.create_task(_liveness_db_watchdog_loop())

        # Phase 10B: structured startup-complete log — booleans/strings only,
        # no secrets/URLs/keys. Mirrors the /api/health/ready posture.
        def _enabled(flag: str) -> bool:
            return os.environ.get(flag, "").lower() not in ("1", "true", "yes")

        db_ok = True
        try:
            await db.command("ping")
        except Exception:
            db_ok = False
        snap = runtime_state.snapshot()
        logger.info(
            "startup complete: env=%s db_ok=%s indexes_ensured=%s index_blocks_failed=%s "
            "index_blocks_skipped=%s "
            "task_materializer=%s notifications=%s owner_digest=%s "
            "weekly_recap=%s auto_nudges=%s subscription_emails=%s "
            "dunning_tick=%s community_help_escalation=%s retention_job=%s retention_apply=%s sms_send=%s push_send=%s",
            "production" if os.environ.get("APP_ENV", "").lower() == "production" else "development",
            db_ok,
            snap["indexes_ensured"],
            ",".join(snap["index_blocks_failed"]) or "none",
            ",".join(snap["index_blocks_skipped"]) or "none",
            _enabled("DISABLE_TASK_MATERIALIZER"),
            _enabled("DISABLE_NOTIFICATIONS"),
            _enabled("DISABLE_OWNER_DIGEST"),
            _enabled("DISABLE_OWNER_WEEKLY_RECAP"),
            _enabled("DISABLE_AUTO_NUDGES"),
            _enabled("DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER"),
            _enabled("DISABLE_DUNNING_TICK"),
            _enabled("DISABLE_COMMUNITY_HELP_ESCALATION"),
            _enabled("DISABLE_RETENTION_JOB"),
            os.environ.get("RETENTION_JOB_APPLY", "").lower() in ("1", "true", "yes"),
            # Directive 36: the startup line is the witness for the SMS switch.
            os.environ.get("TWILIO_SMS_ENABLED", "false").lower() == "true",
            # A7: and for the push switch (FCM project id + service account present).
            fcm_push.fcm_configured(),
        )
        # FF-44-R002: the line above predates several loops. This one is read
        # from core/background_jobs.py, which a source test keeps in step with
        # every create_task here, so no job is missing from the witness.
        from core.background_jobs import effective_states
        logger.info("background jobs: %s", " ".join(
            f"{name}={'on' if on else 'off'}" for name, on in effective_states(os.environ).items()))

    @app.on_event("shutdown")
    async def shutdown_db_client():
        # FF-31-R002 PR A: the message transactions' drain (below) has 10 s from the start of shutdown, not from the
        # end of the other drains (the transactions keep running meanwhile), so it adds at most the 1 s it gives the
        # ones it cancels: about 21 s in all at worst, not 31 s.
        # Like the drains below, its clock never stops shutdown: without one, the drain has its 10 s from its start.
        try:
            drain_messages_by = asyncio.get_running_loop().time() + MESSAGE_DRAIN_SECONDS
        except Exception as exc:
            drain_messages_by = None
            logger.warning("shutdown: message drain timed from its own start", extra={"error_class": type(exc).__name__})
        if calendar_expiry is not None:
            calendar_expiry.cancel()
            await asyncio.gather(calendar_expiry, return_exceptions=True)

        if safeguarding_retry is not None:
            safeguarding_retry.cancel()
            await asyncio.gather(safeguarding_retry, return_exceptions=True)
        if group_retry is not None:
            group_retry.cancel()
            await asyncio.gather(group_retry, return_exceptions=True)
        # P2 (12 Nov 2026): a provider's client-request delivery runs after the answer; let the ones already
        # started finish (bounded) before the database closes, so a restart rarely drops an inbox row or invite.
        try:
            from routes import provider_client_requests as client_requests
            await asyncio.wait_for(client_requests.drain_deliveries(), timeout=10)
        except Exception as exc:   # a slow or failed delivery never blocks shutdown
            logger.warning("shutdown: client-request deliveries not drained", extra={"error_class": type(exc).__name__})
        try:   # C47 silent hold: invitation sends started after their answers (core/invite_holds), the same bound
            from core import invite_holds
            await asyncio.wait_for(invite_holds.drain(), timeout=10)
        except Exception as exc:
            logger.warning("shutdown: invitation sends not drained", extra={"error_class": type(exc).__name__})
        try:   # FF-31-R002 PR A: message transactions that outlived a cancelled request (core/provider_messaging)
            from core import provider_messaging
            # Those still running once that time is spent (at once, if the drains above used it all) are cancelled.
            left = (MESSAGE_DRAIN_SECONDS if drain_messages_by is None
                    else drain_messages_by - asyncio.get_running_loop().time())
            await provider_messaging.drain_transactions(timeout=left)
        except Exception as exc:
            logger.warning("shutdown: message transactions not drained", extra={"error_class": type(exc).__name__})
        logger.info("shutting down: closing database client")
        client.close()
