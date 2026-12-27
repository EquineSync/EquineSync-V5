"""EquineSync API — application assembly (Phase 3G).

This module is intentionally thin: it loads the environment, validates the
security-critical configuration, constructs the FastAPI app, wires every
domain router under ``/api``, attaches middleware, and registers the
application lifecycle (startup bootstrap + background loops).

All shared infrastructure now lives in ``core/*``:
  - ``core.db``        Mongo client + ``db`` handle
  - ``core.auth``      JWT helpers, ``get_current_user`` (Security Patch 2E gate)
  - ``core.helpers``   generic time/id + Mongo listing utilities
  - ``core.analytics`` ``_track`` event recorder
  - ``core.urls``      ``_base_url`` link resolution
  - ``core.constants`` ``ROLES`` / ``ROLE_LABELS``
  - ``core.lifespan``  startup/shutdown + materializer/dispatcher/digest/nudge loops

No module imports from ``server.py``; the ASGI entrypoint remains ``server:app``.
"""
from fastapi import FastAPI, APIRouter
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
import logging
import os
from pathlib import Path

# Load .env BEFORE importing any submodule that reads env vars at import time
# (core.config reads JWT_SECRET; core.db reads MONGO_URL/DB_NAME; auth_security
# reads JWT_EXP_HOURS).
ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# Centralized config validation — fail fast on missing/insecure security vars
# (Phase 2A). Must run after load_dotenv and before importing modules below
# that read env at import time.
from core.config import validate_config, get_cors_origins
validate_config()

from core.monitoring import init_sentry
init_sentry()

# Shared infrastructure (imported only after .env load + config validation).
from core.db import db
from core.auth import get_current_user, create_token, hash_pwd, require_setup_role
from core.helpers import (
    new_id, clean, list_collection, _user_safe, _client_meta,
)
from core.analytics import _track
from core.urls import _base_url
from core.constants import ROLES, ROLE_LABELS
from core.lifespan import register_lifecycle
from core.logging_config import configure_logging
from core.middleware import RequestContextMiddleware
from core import response_numbers
from core import refusal_detail
from core import request_numbers
from core.client_ip import ClientIpMiddleware
from core.request_body_limit import RequestBodyLimitMiddleware

from auth_security import (
    JWT_EXP_HOURS,
    SecurityHeadersMiddleware,
    issue_refresh_token,
)
from mailer import send as send_email
from task_engine import (
    build_router as build_task_engine_router,
    DEFAULT_TENANT_ID as TASK_TENANT_ID,
)
from notifications import (
    build_router as build_notifications_router,
    build_sms_webhook_router,
)
from routes.notification_reads import build_router as build_notification_reads_router
from routes.broadcast_audiences import build_router as build_broadcast_audiences_router
from routes.manager_pulse import build_router as build_manager_pulse_router
from routes.messages_views import build_router as build_messages_views_router
from routes.broadcasts import build_router as build_broadcasts_router
from routes.message_summary import build_router as build_message_summary_router
from routes.public_leads import build_router as build_public_leads_router
from routes.auth import build_router as build_auth_router
from routes.dashboard import build_router as build_dashboard_router
from routes.pulse import build_router as build_pulse_router
from routes.reports import build_router as build_reports_router
from routes.invites import build_router as build_invites_router
from routes.onboarding import build_router as build_onboarding_router, ONBOARDING_STEPS
from routes.care import build_router as build_care_router
from routes.horses import build_router as build_horses_router
from routes.horse_photos import build_router as build_horse_photos_router
from routes.leasee_grants import build_router as build_leasee_grants_router
from routes.planned_rides import build_router as build_planned_rides_router
from routes.show_approvals import build_router as build_show_approvals_router
from routes.horse_ledger_grants import build_router as build_horse_ledger_grants_router
from routes.owner_record_links import build_router as build_owner_record_links_router
from routes.operations import build_router as build_operations_router
from routes.sync_conflicts import build_router as build_sync_conflicts_router
from routes.care_lifecycle import build_router as build_care_lifecycle_router
from routes.billing import build_router as build_billing_router
from routes.membership import build_router as build_membership_router
from routes.admin_review import build_router as build_admin_review_router
from routes.community_help import build_router as build_community_help_router
from routes.horse_feed import build_router as build_horse_feed_router
from routes.subscriptions import build_router as build_subscriptions_router
from routes.subscription_emails import build_router as build_subscription_emails_router
from routes.store_subscriptions_webhook import build_router as build_store_subscriptions_webhook_router
from routes.invoice_email_webhook import build_router as build_invoice_email_webhook_router
from routes.notification_email_webhook import build_router as build_notification_email_webhook_router
from routes.admin_billing import build_router as build_admin_billing_router
from routes.admin_billing_actions import build_router as build_admin_billing_actions_router
from routes.retention import build_router as build_retention_router
from routes.recurring_charges import build_router as build_recurring_charges_router
from routes.system import build_router as build_system_router
from routes.analytics import build_router as build_analytics_router
from routes.digests import build_router as build_digests_router
from routes.barns import build_router as build_barns_router
from routes.audit import build_router as build_audit_router
from routes.account import build_router as build_account_router
from routes.owner_updates import build_router as build_owner_updates_router
from routes.report_exports import build_router as build_report_exports_router
from routes.owner import build_router as build_owner_router
from routes.backlog import build_router as build_backlog_router
from routes.horse_ledger import build_router as build_horse_ledger_router
from routes.horse_transfers import build_router as build_horse_transfers_router
from routes.horse_life_facts import build_router as build_horse_life_facts_router
from routes.account_context import build_router as build_account_context_router
from routes.student_guardians import build_router as build_student_guardians_router
from routes.adulthood import build_me_router as build_adulthood_me_router, build_router as build_adulthood_router
from routes.guardian_terms import build_router as build_guardian_terms_router
from routes.minor_contact_restrictions import build_router as build_minor_contact_restrictions_router
from routes.document_signatures import build_router as build_document_signatures_router
from routes.document_signatures import build_webhook_router as build_docusign_webhook_router
from routes.paperwork_review import build_router as build_paperwork_review_router
from routes.agreement_texts import build_router as build_agreement_texts_router
from routes.docusign_sending import build_router as build_docusign_sending_router
from routes.agreement_amendments import build_router as build_agreement_amendments_router
from routes.docusign_sending import build_platform_router as build_docusign_platform_router
from routes.rider_profile import build_router as build_rider_profile_router
from routes.own_lessons import build_router as build_own_lessons_router
from routes.guardian_intake import build_router as build_guardian_intake_router
from routes.owner_intake import build_router as build_owner_intake_router
from routes.barn_owner_intake import build_router as build_barn_owner_intake_router
from routes.trainer_intake import build_router as build_trainer_intake_router
from routes.trainer_operating_center import build_router as build_trainer_operating_center_router
from routes.service_provider_center import build_router as build_service_provider_center_router
from routes.provider_documents import build_router as build_provider_documents_router
from routes.provider_messaging import build_router as build_provider_messaging_router
from routes.provider_client_requests import build_router as build_provider_client_requests_router
from routes.service_openings import build_router as build_service_openings_router
from routes.provider_care_reminders import build_router as build_provider_care_reminders_router
from routes.horse_documents import build_router as build_horse_documents_router
from routes.delegations import build_router as build_delegations_router
from routes.barn_grants import build_router as build_barn_grants_router
from routes.barn_joining import build_router as build_barn_joining_router
from routes.horse_moves import build_router as build_horse_moves_router
from routes.horse_stays import build_router as build_horse_stays_router
from routes.training_events import build_router as build_training_events_router
from routes.training_event_logistics import build_router as build_training_event_logistics_router
from routes.training_event_duties import build_router as build_training_event_duties_router
from routes.facility_maintenance import build_router as build_facility_maintenance_router
from routes.turnout_plans import build_router as build_turnout_plans_router
from routes.tack_setups import build_router as build_tack_setups_router
from routes.tack_loans import build_router as build_tack_loans_router
from routes.payroll_rules import build_router as build_payroll_rules_router
from routes.staff_reviews import build_router as build_staff_reviews_router
from routes.trainer_authority import build_router as build_trainer_authority_router
from routes.minor_messaging_policy import build_router as build_minor_messaging_policy_router
from routes.staff_offboarding import build_router as build_staff_offboarding_router
from routes.equipment_ownership import build_router as build_equipment_ownership_router
from routes.owner_tack import build_router as build_owner_tack_router
from routes.tack_recommendations import build_router as build_tack_recommendations_router
from routes.horse_equipment_links import build_router as build_horse_equipment_links_router
from routes.consumable_recommendations import build_router as build_consumable_recommendations_router
from routes.inventory_operations import build_router as build_inventory_operations_router
from routes.restock_requests import build_router as build_restock_requests_router
from routes.arena_resources import build_router as build_arena_resources_router
from routes.facility_locations import build_router as build_facility_locations_router
from routes.safeguarding import build_router as build_safeguarding_router
from routes.emergency_care_clause import build_router as build_emergency_care_clause_router
from routes.service_provider_payments import build_router as build_service_provider_payments_router
from routes.provider_practices import build_router as build_provider_practices_router
from routes.provider_service_menu import build_router as build_provider_service_menu_router
from routes.dispute_cases import build_router as build_dispute_cases_router
from routes.provider_directory import build_router as build_provider_directory_router
from routes.provider_booking_requests import build_router as build_provider_booking_requests_router
from routes.provider_visit_requests import build_router as build_provider_visit_requests_router
from routes.provider_service_plans import build_router as build_provider_service_plans_router
from routes.provider_referrals import build_router as build_provider_referrals_router
from routes.provider_succession import build_router as build_provider_succession_router
from routes.provider_dormancy import build_router as build_provider_dormancy_router
from routes.provider_service_closure import build_router as build_provider_service_closure_router
from routes.pilot_close_scorecard import build_router as build_pilot_close_scorecard_router
from routes.testimonial_consents import build_router as build_testimonial_consents_router
from routes.provider_visit_prep import build_router as build_provider_visit_prep_router
from routes.temporary_requests import build_router as build_temporary_requests_router
from routes.provider_credentials import build_router as build_provider_credentials_router
from routes.identity_duplicates import build_router as build_identity_duplicates_router
from routes.break_glass import build_router as build_break_glass_router
from routes.birthdate_corrections import build_router as build_birthdate_corrections_router
from routes.provider_visits import build_router as build_provider_visits_router
from routes.provider_recommendations import build_router as build_provider_recommendations_router
from routes.provider_access_requests import build_router as build_provider_access_requests_router
from routes.trainer_billing_packages import build_router as build_trainer_billing_packages_router
from routes.barn_invoice_payments import build_router as build_barn_invoice_payments_router
from routes.manager_intake import build_router as build_manager_intake_router
from routes.staff_intake import build_router as build_staff_intake_router
from routes.support import build_router as build_support_router
from routes.ai_assistant import build_router as build_ai_assistant_router
from routes import assistant_chat as _assistant_chat  # imports nothing from core/assistant until a question
from routes.input_recovery import build_router as build_input_recovery_router
from routes.recovery_custody_operations import build_router as build_recovery_custody_operations_router

# Phase Admin-4b: tenancy enforcement for soft-disabled facilities.
# Builds the FastAPI dependency that blocks barn-scoped users whose
# facility has been disabled via the Admin Portal. Attached at
# `include_router(..., dependencies=[Depends(...)])` scope on every
# product/tenant-data router below. See PHASE_ADMIN_4B_README.md for
# the full applied/excluded inventory.
from fastapi import Depends as _Depends
from core.auth import security as _security
from core.tenancy import (
    make_require_active_facility,
    make_require_active_facility_optional_auth,
)
require_active_facility = make_require_active_facility(db, get_current_user)
PRODUCT_FACILITY_DEPS = [_Depends(require_active_facility)]

# Codex round-1 fix (Admin-4b): the Phase 15 subscriptions router (and
# the membership router) mix authenticated tenant routes with anonymous
# Stripe webhooks and public marketing endpoints. Attaching the strict
# dependency would 401 the webhook. The optional-auth variant passes
# anonymous requests through and only enforces the facility gate when
# a valid token is presented AND its user is barn-scoped.
require_active_facility_optional_auth = make_require_active_facility_optional_auth(
    db, _security,
)
PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH = [_Depends(require_active_facility_optional_auth)]

# Lead, 12 Nov 2026 (payment before access): the routers below were mounted without the facility gate, so an owner
# who has not paid still read their product data through them. This dependency is the payment gate alone
# (core/paywall_gate.py; core/tenancy.make_require_paid_owner_optional_auth): it refuses only the accounts that gate
# covers, passes anonymous requests (webhooks) through, and PAYWALL_GATE_DISABLED=1 opens everything.
from core.tenancy import make_require_paid_owner_optional_auth  # noqa: E402
PAYWALL_DEPS = [_Depends(make_require_paid_owner_optional_auth(db, _security))]

# Phase 10A: centralized structured logging + request-correlation filters
# (JSON in prod, plain in dev; configures the root logger).
configure_logging()
response_numbers.install()
request_numbers.install()
logger = logging.getLogger(__name__)

# FF-40-R005: the generated schema and docs describe the first-party app's
# internal endpoints; they are not a published developer API. They stay on
# by default (live tests read /openapi.json); API_SCHEMA_PUBLIC=false removes
# /openapi.json, /docs and /redoc for an environment.
_schema_public = os.environ.get("API_SCHEMA_PUBLIC", "true").strip().lower() not in ("0", "false", "no", "off")
app = FastAPI(title="EquineSync API",
              **({} if _schema_public else {"openapi_url": None, "docs_url": None, "redoc_url": None}))
refusal_detail.install(app)
api_router = APIRouter(prefix="/api")

# ---------------- Router assembly ----------------
# Unified Task Engine
api_router.include_router(
    build_task_engine_router(
        db,
        get_current_user,
        _track,
        require_active_facility=require_active_facility,
    ),
    dependencies=PAYWALL_DEPS,   # the horse timeline and tasks are product data (lead, 12 Nov 2026)
)

# Auth (routes/auth.py)
api_router.include_router(build_auth_router(db))
# FF-45-R004: the website demo-request form posts leads to Attio; public,
# rate-limited, dormant behind EXPERIENCE_FEATURES=lead_form.
api_router.include_router(build_public_leads_router(db))

# Build-Next-3B — read-only account context contract.
# Intentionally not attached to the product facility dependency list: this endpoint is a
# planning/selection surface that must remain readable before later phases move
# product route guards to membership-aware context selection.
api_router.include_router(build_account_context_router(
    db=db,
    get_current_user=get_current_user,
))

# RF9 — trainer operating-center read model. Facility-gated product data; unlike
# trainer intake, this reads active lesson/training/horse/rider context.
api_router.include_router(build_trainer_operating_center_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# RF10 — explicit-grant service-provider operating center.
api_router.include_router(build_service_provider_center_router(
    db=db,
    get_current_user=get_current_user,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# Service Provider Premium document uploads (core/provider_documents.py):
# provider upload intents, confirmation, and reads on granted horses, plus
# the facility's per-horse view. The capability gate refuses every plan
# until document_uploads joins VERIFIED_CAPABILITIES after the Gate D
# storage proof (docs/SERVICE_PROVIDER_PREMIUM_READINESS.md).
api_router.include_router(build_provider_documents_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Provider-initiated client access requests (FD-2026-09-28-38 item 3, Phase A;
# core/provider_client_requests.py): gated by the ``client_invites`` capability
# on the provider side; the owner side approves or declines.
api_router.include_router(build_provider_client_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R003 / FF-46-R004 — service-specific openings, interest queues and
# accountable offers (core/service_openings.py), behind
# PROVIDER_FEATURES=service_openings (every route but capabilities is 404 while it is off).
api_router.include_router(build_service_openings_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Care reminders under the provider's name (FD-2026-09-28-38 item 4;
# core/provider_care_reminders.py): schedules per granted horse, a daily pass
# reminds the owner seven days before and on the day, owner may mute.
api_router.include_router(build_provider_care_reminders_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Service Provider Premium messaging (core/provider_messaging.py; G1 A8,
# FD-2026-09-09-17): grant- and ID-scoped, gated by the ``messaging`` capability.
api_router.include_router(build_provider_messaging_router(
    db=db,
    get_current_user=get_current_user,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# Owner horse documents (core/horse_documents.py; D-V11, FD-2026-09-20-12, G1 A9):
# Coggins/EIA, CVIs and vaccination certificates, the owner's documents,
# uploaded by the owner or a granted provider, outside the Premium gate.
api_router.include_router(build_horse_documents_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# G1 WS-E safeguarding: protected reports and emergency vet authorization (routes/safeguarding.py).
api_router.include_router(build_safeguarding_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# #1597: a barn's or trainer's emergency veterinary care clause and its clients' approvals (routes/emergency_care_clause.py).
api_router.include_router(build_emergency_care_clause_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# G1 WS-E identity: delegation (routes/delegations.py).
api_router.include_router(build_delegations_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FD-2026-10-02-43: standing privileges (invoice authority, lesson cover).
api_router.include_router(build_barn_grants_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FD-2026-10-02-44: a public signup creates its own barn or asks to join one.
api_router.include_router(build_barn_joining_router(
    db=db,
    get_current_user=get_current_user,
))

# FD-2026-10-05-49: a horse moves to a new facility or a new trainer.
api_router.include_router(build_horse_moves_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PAYWALL_DEPS)

# FF-06-R008-B: the owner side asks for a clinical correction, behind HLC_FEATURES=clinical_corrections.
from routes.clinical_correction_requests import build_router as build_clinical_correction_requests_router  # noqa: E402
api_router.include_router(build_clinical_correction_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-13: training programs and horse enrollment, behind TRAINING_FEATURES=programs.
from routes.training_programs import build_router as build_training_programs_router  # noqa: E402
api_router.include_router(build_training_programs_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-17-R011: actual results, review and publication, behind TRAINING_FEATURES=events,results.
from routes.training_event_results import build_router as build_training_event_results_router  # noqa: E402
api_router.include_router(build_training_event_results_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-16: rider practice checklists, self-reports and trainer responses, behind TRAINING_FEATURES=practice.
from routes.practice_assignments import build_router as build_practice_router  # noqa: E402
api_router.include_router(build_practice_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-15-R001: trainer-published lesson openings and standing commitments, behind TRAINING_FEATURES=lessons.
from routes.lesson_openings import build_router as build_lesson_openings_router  # noqa: E402
# FF-15-R010: an approved lesson request books through the operations router's own lesson checks and insert;
# that router is built here and included below at "Operations".
operations_router = build_operations_router(
    db=db,
    get_current_user=get_current_user,
    list_collection=list_collection,
    clean=clean,
    new_id=new_id,
)
api_router.include_router(build_lesson_openings_router(
    db=db,
    get_current_user=get_current_user,
    operations_router=operations_router,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-16-R008: the rider assessment rubric and barn rubric settings, behind TRAINING_FEATURES=assessments.
from routes.rider_rubric import build_router as build_rider_rubric_router  # noqa: E402
api_router.include_router(build_rider_rubric_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Trainer-chosen visibility of training plan notes to horse owners (founder, 26 Oct 2026).
from routes.training_plan_notes import build_router as build_training_plan_notes_router  # noqa: E402
api_router.include_router(build_training_plan_notes_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-17-R007: group and personal event itineraries, behind TRAINING_FEATURES=events.
from routes.training_event_itinerary import build_router as build_training_event_itinerary_router  # noqa: E402
api_router.include_router(build_training_event_itinerary_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-48-R005: rider health consent ledger and observations, behind
# AI_FEATURES=rider_health. Personal data: no facility dependency, no staff read.
from routes.rider_health import build_router as build_rider_health_router  # noqa: E402
api_router.include_router(build_rider_health_router(
    db=db,
    get_current_user=get_current_user,
))

# Siri voice actions: read-back helpers (core/voice_features.py).
from routes.voice import build_router as build_voice_router  # noqa: E402
api_router.include_router(build_voice_router(db=db, get_current_user=get_current_user),
                          dependencies=PRODUCT_FACILITY_DEPS)
# FF-48-R004: Apple Watch glance and acknowledgement through the iPhone; 404 unless AI_FEATURES names "watch".
from routes.watch import build_router as build_watch_router  # noqa: E402
api_router.include_router(build_watch_router(db=db, get_current_user=get_current_user),
                          dependencies=PRODUCT_FACILITY_DEPS)

# FF-12: arrival and departure checklists, behind HLC_FEATURES=arrivals.
api_router.include_router(build_horse_stays_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

from routes.google_calendar_sync import build_router as build_google_calendar_sync_router  # noqa: E402
api_router.include_router(build_google_calendar_sync_router(
    db=db, get_current_user=get_current_user, require_active_facility=require_active_facility,
))

# FF-05-R009: optional Gmail inbox import, behind HLC_FEATURES=inbox_gmail.
from routes.inbox_gmail import build_router as build_inbox_gmail_router  # noqa: E402
api_router.include_router(build_inbox_gmail_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

from routes.event_estimate_reviews import build_router as build_event_estimate_reviews_router
api_router.include_router(build_event_estimate_reviews_router(db=db, get_current_user=get_current_user),
                          dependencies=PRODUCT_FACILITY_DEPS)

# FF-17-R006: event cost estimates and an optional private adult budget.
from routes.training_event_costs import build_router as build_training_event_costs_router  # noqa: E402
api_router.include_router(build_training_event_costs_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-17: training events, templates and entries, behind TRAINING_FEATURES=events.
api_router.include_router(build_training_events_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
api_router.include_router(build_training_event_logistics_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-17-R009: event duties and the return checklist.
api_router.include_router(build_training_event_duties_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-20: facility maintenance reports, work list and visits, behind FACILITY_FEATURES=maintenance.
api_router.include_router(build_facility_maintenance_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-18-R004: turnout plan designees, behind FACILITY_FEATURES=turnout_plans.
api_router.include_router(build_turnout_plans_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-25-R001/R003: horse tack setups and sharing with riders, behind FACILITY_FEATURES=tack_setups.
api_router.include_router(build_tack_setups_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-25-R004/R005: tack and equipment loans and returns, behind FACILITY_FEATURES=tack_loans.
api_router.include_router(build_tack_loans_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-22-R003: per-barn pay rules and regular/overtime hours, behind FACILITY_FEATURES=payroll_rules.
api_router.include_router(build_payroll_rules_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-22-R010: staff job-performance reviews, behind FACILITY_FEATURES=staff_reviews.
api_router.include_router(build_staff_reviews_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# C72 slice a: a horse owner's grants to a trainer, behind FACILITY_FEATURES=trainer_authority.
api_router.include_router(build_trainer_authority_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# Founder C47: who runs a training program, and riders' missing ages. 404 unless COMMS_FEATURES opens them.
api_router.include_router(build_minor_messaging_policy_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-22-R008: read-only offboarding preview, behind FACILITY_FEATURES=offboarding.
api_router.include_router(build_staff_offboarding_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# B7: who owns an equipment item, on the item's record, behind FACILITY_FEATURES=equipment_owner.
api_router.include_router(build_equipment_ownership_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# B7 phase 1 (founder, 28 Oct): a person's own tack, kept with them, behind FACILITY_FEATURES=owner_tack.
api_router.include_router(build_owner_tack_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# B7 phase 2 (founder, 28 Oct): trainers see clients' tack and recommend tack, behind FACILITY_FEATURES=tack_recommendations.
api_router.include_router(build_tack_recommendations_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# B7 phase 3 (founder, 28 Oct): a horse's equipment rows may link to the owner's tack, behind FACILITY_FEATURES=horse_equipment_links.
api_router.include_router(build_horse_equipment_links_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# B7 phase 4 (founder, 28 Oct): recurring-consumable recommendations and the owner's Recurring orders,
# behind FACILITY_FEATURES=consumable_recommendations.
api_router.include_router(build_consumable_recommendations_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-24-R002/R003/R004/R005/R007: lots, purchase orders and receiving, usage and forecast, each behind its token.
api_router.include_router(build_inventory_operations_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-24-R008: restock requests and purchasing progress, behind FACILITY_FEATURES=restock_requests.
api_router.include_router(build_restock_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-19: arena resources, facility time and recurrence previews, behind FACILITY_FEATURES=arena_resources.
api_router.include_router(build_arena_resources_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-18: facility locations, lifecycle and stall assignment checks, behind FACILITY_FEATURES=locations.
api_router.include_router(build_facility_locations_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Build-Next-13C — rider first-login profile/intake shell.
# Authenticated and rider-role scoped, but intentionally not attached to the
# facility product dependency: marketplace rider accounts may exist before
# joining an active facility.
api_router.include_router(build_rider_profile_router(
    db=db,
    get_current_user=get_current_user,
))

# Build-Next-13D — guardian + minor rider intake shell.
# Authenticated and parent-role scoped, but intentionally not attached to the
# facility product dependency: guardian accounts may complete first-login
# intake before the minor rider is connected to an active facility.
api_router.include_router(build_guardian_intake_router(
    db=db,
    get_current_user=get_current_user,
))

# Build-Next-13E — owner first-login intake shell.
# Authenticated and horse_owner-role scoped, but intentionally not attached to
# the facility product dependency: individual owner accounts may exist before
# joining an active facility or creating their first horse setup.
api_router.include_router(build_owner_intake_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PAYWALL_DEPS)

# Build-Next-13F — barn owner first-login intake shell.
# Authenticated and barn_owner-role scoped, but intentionally not attached to
# the facility product dependency: facility founders may capture setup intent
# before creating or joining an active facility.
api_router.include_router(build_barn_owner_intake_router(
    db=db,
    get_current_user=get_current_user,
))

# Build-Next-13G — trainer first-login intake shell.
# Authenticated and trainer-role scoped, but intentionally not attached to the
# facility product dependency: marketplace trainer accounts may capture setup
# intent before assignments, lessons, or active facility membership are ready.
api_router.include_router(build_trainer_intake_router(
    db=db,
    get_current_user=get_current_user,
))

# Build-Next-13H — barn manager first-login intake shell.
# Authenticated and barn_manager-role scoped, but intentionally not attached to
# the facility product dependency: manager accounts may capture setup intent
# before task ownership, staff coordination, or active facility context is ready.
api_router.include_router(build_manager_intake_router(
    db=db,
    get_current_user=get_current_user,
))

# Build-Next-13I — staff first-login intake shell.
# Authenticated and groom/working_student-role scoped, but intentionally not
# attached to the facility product dependency: staff accounts may capture setup
# intent before task assignment, HorseOps writes, or active facility context.
api_router.include_router(build_staff_intake_router(
    db=db,
    get_current_user=get_current_user,
))

# Notifications
api_router.include_router(build_sms_webhook_router(db))
api_router.include_router(
    build_notifications_router(db, get_current_user, include_sms_webhooks=False),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-29-R001: the bell marks only the notifications it displayed.
api_router.include_router(
    build_notification_reads_router(db, get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-28-R004/R005: broadcast audience review, dormant (COMMS_FEATURES=broadcasts).
api_router.include_router(
    build_broadcast_audiences_router(db, get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)
api_router.include_router(
    build_broadcasts_router(db, get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-29-R005 PR 1: barn management's pulse of current exceptions, dormant (COMMS_FEATURES=manager_pulse).
api_router.include_router(
    build_manager_pulse_router(db, get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-28-R001 PR 1: which Messages views the side menu offers, dormant (COMMS_FEATURES=messages_navigation).
api_router.include_router(
    build_messages_views_router(get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-01-R003 (R003-3): the operating center's messages to you not yet acknowledged.
api_router.include_router(
    build_message_summary_router(db, get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)

# Dashboard (routes/dashboard.py)
api_router.include_router(
    build_dashboard_router(db, get_current_user, TASK_TENANT_ID),
    dependencies=PAYWALL_DEPS,
)

# Build-Next-15A - read-only Today Pulse data contract for role-home pages.
# Not attached to product facility dependencies because it must serve platform
# admins and standalone individual-owner contexts as well as facility contexts.
api_router.include_router(
    build_pulse_router(db, get_current_user, TASK_TENANT_ID),
    dependencies=PAYWALL_DEPS,
)

# Reports (routes/reports.py) — exposes send_nudges for the startup auto-nudge loop
_reports_router = build_reports_router(
    db=db,
    get_current_user=get_current_user,
    onboarding_steps=ONBOARDING_STEPS,
    mailer_send=send_email,
    track=lambda *a, **kw: _track(*a, **kw),
    base_url_from_request=lambda req: _base_url(req),
    require_setup_role=require_setup_role,
)
_send_nudges = _reports_router._reports_helpers["send_nudges"]
api_router.include_router(_reports_router, dependencies=PRODUCT_FACILITY_DEPS)

# Invites (routes/invites.py)
def _build_invites_router(*, include_public=True, include_protected=True):
    # routes/auth.py owns the auth model; server.py exports no auth helper
    # (Phase 3G). The invites router still verifies an existing user's
    # password with the shared core.auth implementation.
    from core.auth import verify_pwd
    return build_invites_router(
        db=db,
        get_current_user=get_current_user,
        require_setup_role=require_setup_role,
        roles=ROLES,
        role_labels=ROLE_LABELS,
        onboarding_steps=ONBOARDING_STEPS,
        mailer_send=send_email,
        track=_track,
        base_url_from_request=_base_url,
        create_token=create_token,
        hash_pwd=hash_pwd,
        verify_pwd=verify_pwd,
        user_safe=_user_safe,
        client_meta=_client_meta,
        issue_refresh_token=issue_refresh_token,
        jwt_exp_hours=JWT_EXP_HOURS,
        new_id=new_id,
        include_public=include_public,
        include_protected=include_protected,
    )


api_router.include_router(
    _build_invites_router(include_public=False),
    dependencies=PRODUCT_FACILITY_DEPS,
)
api_router.include_router(
    _build_invites_router(include_protected=False),
)

# Onboarding (routes/onboarding.py)
api_router.include_router(build_onboarding_router(
    db=db,
    get_current_user=get_current_user,
    require_setup_role=require_setup_role,
    roles=ROLES,
    list_collection=list_collection,
    clean=clean,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# Build-Next-5B — guardian-first lesson-student onboarding foundation.
# Barn-scoped product surface; no messaging, waiver, payment, billing, or
# document workflows are introduced here.
api_router.include_router(build_student_guardians_router(
    db=db,
    get_current_user=get_current_user,
    mailer_send=send_email,
    base_url_from_request=_base_url,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-04-R013 — the adulthood transition (core/adulthood.py), behind
# IDENTITY_FEATURES=adulthood_transition (every route is 404 while it is off).
api_router.include_router(build_adulthood_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# The adult rider ends a guardian's continued access whatever the barn's billing state.
api_router.include_router(build_adulthood_me_router(
    db=db,
    get_current_user=get_current_user,
))
# #1587 PR 4: a guardian agrees to the Terms for a child's login, behind IDENTITY_FEATURES=guardian_terms. Not one barn's:
# the agreement is about the child's account, in every barn (routes/guardian_terms.py).
api_router.include_router(build_guardian_terms_router(
    db=db,
    get_current_user=get_current_user,
))

api_router.include_router(build_own_lessons_router(
    db=db, get_current_user=get_current_user, operations_router=operations_router,
), dependencies=PRODUCT_FACILITY_DEPS)

# Guardian stop-contact requests (FD-2026-09-20-02, routes/minor_contact_restrictions.py).
api_router.include_router(build_minor_contact_restrictions_router(
    db=db, get_current_user=get_current_user, new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# Horses — horse-profile CRUD (routes/horses.py).
# NOTE: GET /horses/{id}/timeline intentionally remains in task_engine.py
# (it is a task-event projection, not horse-profile CRUD).
api_router.include_router(build_horses_router(
    db=db,
    get_current_user=get_current_user,
    list_collection=list_collection,
    clean=clean,
    new_id=new_id,
    require_active_facility=require_active_facility,
), dependencies=PAYWALL_DEPS)

# A horse's profile photo (routes/horse_photos.py; FU-HLC-01 slice 1, dormant behind HLC_FEATURES=horse_profile_photo).
# No include-level dependencies: the router puts its switch before the facility gate, so off it is 404 to anyone.
api_router.include_router(build_horse_photos_router(
    db=db,
    get_current_user=get_current_user,
    require_active_facility=require_active_facility,
))

# Care records (routes/care.py)
api_router.include_router(build_care_router(
    db=db,
    get_current_user=get_current_user,
    list_collection=list_collection,
    clean=clean,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# Care availability for operators (routes/care_capabilities.py, FF-08/09/10/11
# -R011): read-only; which Care lanes are available and why a held one is not.
from routes.care_capabilities import build_router as build_care_capabilities_router  # noqa: E402
api_router.include_router(build_care_capabilities_router(
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FD-08 — leasee access grants on a horse (routes/leasee_grants.py): the
# owner, the assigned trainer, or a barn admin/manager grants; the owner keeps
# oversight and may revoke any grant; every write carries audit history.
api_router.include_router(build_leasee_grants_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-07-R002 slice R: a lessee's planned rides (dormant: HLC_FEATURES=planned_rides).
api_router.include_router(build_planned_rides_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-07-R002 slice S: the owner's approval to take a leased horse to a show (dormant: HLC_FEATURES=show_approvals).
api_router.include_router(build_show_approvals_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FD-27 / FD-28 — horse-ledger access grants (routes/horse_ledger_grants.py):
# owners, trainers, barn owners, and managers grant providers and, when the
# horse is listed, prospective parties; identity-only redaction; the no-hide
# rule; non-retroactive revocation; reasoned, owner-approved custodian removal.
api_router.include_router(build_horse_ledger_grants_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Founder 14b; the lead's six conditions, 9 Nov 2026 (routes/owner_record_links.py): barn management invites an owner
# record's owner, and accepting links the record to their account. Accepting needs no plan, so the facility gate is on
# the barn's own routes only, not on the router.
api_router.include_router(build_owner_record_links_router(
    db=db,
    get_current_user=get_current_user,
    require_active_facility=require_active_facility,
))

# Operations (routes/operations.py; built above, beside the lesson openings that book through it)
api_router.include_router(operations_router, dependencies=PRODUCT_FACILITY_DEPS)
# FF-28-R008 PR 2: block and unblock (core/contact_block_routes.py), dormant behind COMMS_FEATURES=contact_blocks. Its
# switch is read ahead of the facility gate, so while it's off nothing there answers but 404, signed in or not.
from core.contact_block_routes import build_router as build_contact_block_router, switched_on as contact_blocks_on
api_router.include_router(build_contact_block_router(db=db, get_current_user=get_current_user),
                          dependencies=[_Depends(contact_blocks_on), *PRODUCT_FACILITY_DEPS])
# FF-28-R009 PR 1: a person's first open of each wording of a message (core/message_opens.py), dormant behind
# COMMS_FEATURES=opened_state. Its switch is read ahead of the facility gate too.
from core.message_opens import build_router as build_message_opens_router, switched_on as message_opens_on
api_router.include_router(build_message_opens_router(db=db, get_current_user=get_current_user),
                          dependencies=[_Depends(message_opens_on), *PRODUCT_FACILITY_DEPS])
# FF-28-R001 Unread, section 2: Mark all as read (core/message_unread.py), dormant behind COMMS_FEATURES=messages_navigation
# with opened_state. Its switches are read ahead of the facility gate too.
from core.message_unread import build_router as build_mark_all_read_router, switched_on as unread_on
api_router.include_router(build_mark_all_read_router(db=db, get_current_user=get_current_user),
                          dependencies=[_Depends(unread_on), *PRODUCT_FACILITY_DEPS])

# FF-41-R005 specialist incident reports (routes/specialist_incidents.py):
# biosecurity, fire, weather and evacuation facts on an ordinary incident.
# These workflows keep their G9 deferral: off unless
# CARE_SPECIALIST_INCIDENTS_ENABLED is true for this environment.
from core import specialist_incidents as _specialist_incidents  # noqa: E402
if _specialist_incidents.enabled():
    from routes.specialist_incidents import build_router as build_specialist_incidents_router  # noqa: E402
    api_router.include_router(build_specialist_incidents_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# WS-D4 field reliability (FD-2026-09-20-06): staff review of queued writes
# held on arrival as duplicates (routes/sync_conflicts.py).
api_router.include_router(build_sync_conflicts_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# G1 WS-E care: missed care and stall rest (routes/care_lifecycle.py).
api_router.include_router(build_care_lifecycle_router(
    db=db,
    get_current_user=get_current_user,
    tenant_id=TASK_TENANT_ID,
), dependencies=PRODUCT_FACILITY_DEPS)

# Billing — invoices (routes/billing.py) — Phase 9 read path.
# Disabled-facility members cannot read tenant invoices; the underlying
# invoice/recurring_charge docs are NOT mutated by enforcement.
billing_router = build_billing_router(
    db=db,
    get_current_user=get_current_user,
    list_collection=list_collection,
    clean=clean,
    new_id=new_id,
)
api_router.include_router(billing_router, dependencies=PRODUCT_FACILITY_DEPS)

# Marketplace membership — Stripe Checkout (routes/membership.py)
# Mixed-auth router (anonymous Stripe webhook + public `/membership/tiers`
# + authenticated tenant checkout). Use the optional-auth variant so
# anonymous routes pass through; authenticated calls from a disabled
# facility are still gated.
api_router.include_router(build_membership_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH)

# Admin marketplace review queue (routes/admin_review.py)
api_router.include_router(build_admin_review_router(
    db=db,
    get_current_user=get_current_user,
))

# Community help (routes/community_help.py) — founder decisions 4–5 Sep and
# 8 Sep 2026: opt-in routine-husbandry help with staff review, plus the
# alert/acknowledge/24h-escalation policy. Tenant data, so facility-gated.
api_router.include_router(build_community_help_router(
    db=db,
    get_current_user=get_current_user,
    analytics_track=_track,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-09-R006 staff Need help and direct contacts (routes/care_help.py): off
# unless CARE_NEED_HELP_ENABLED is true here, and then off per barn until a
# barn manager turns it on and names its recipients.
from core import care_help as _care_help  # noqa: E402
if _care_help.enabled():
    from routes.care_help import build_router as build_care_help_router  # noqa: E402
    api_router.include_router(build_care_help_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-21-R007 one table for care reminders, help requests and escalations
# (routes/care_notice_configuration.py): read-only, built from today's triggers.
from routes.care_notice_configuration import build_router as build_care_notice_configuration_router  # noqa: E402
api_router.include_router(build_care_notice_configuration_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# A horse on the barn's feed schedule (routes/horse_feed.py, F-35-6): the
# wizard's meals become daily feed tasks for the horses switched onto them.
api_router.include_router(build_horse_feed_router(
    db=db,
    get_current_user=get_current_user,
    analytics_track=_track,
), dependencies=PRODUCT_FACILITY_DEPS)

# Care W1 versioned hay assignment (core/care_w1_activation.py): mounted only
# when CARE_W1_ENABLED=1, and then held per request until startup has bound
# every W1 readiness contract (see GET /api/care/w1/readiness).
from core import care_w1_activation as _care_w1  # noqa: E402
if _care_w1.switch_on():
    api_router.include_router(_care_w1.build_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-09-R002 care preparation records (routes/care_preparations.py): a
# preparation is its own record and never counts as feeding. Off unless
# CARE_PREPARATION_ENABLED is true for this environment.
from core import care_preparations as _care_preparations  # noqa: E402
if _care_preparations.enabled():
    from routes.care_preparations import build_router as build_care_preparations_router  # noqa: E402
    api_router.include_router(build_care_preparations_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-21-R004/R005 honest task outcomes (core/care_task_outcomes.py): the
# outcome correction routes (routes/care_task_corrections.py) mount only when
# CARE_TASK_OUTCOMES_ENABLED is true for this environment.
from core import care_task_outcomes as _care_task_outcomes  # noqa: E402
if _care_task_outcomes.enabled():
    from routes.care_task_corrections import build_router as build_care_task_corrections_router  # noqa: E402
    api_router.include_router(build_care_task_corrections_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-21-R002 recurrence preview (routes/care_recurrence.py): mounts only when
# CARE_RECURRENCE_ENABLED is true for this environment.
from core import care_recurrence as _care_recurrence  # noqa: E402
if _care_recurrence.enabled():
    from routes.care_recurrence import build_router as build_care_recurrence_router  # noqa: E402
    api_router.include_router(build_care_recurrence_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-11-R003 care instructions from recommended purchases (routes/care_item_instructions.py, B7-4):
# mounts only when CARE_ITEM_INSTRUCTIONS_ENABLED is true for this environment.
from core import care_item_instructions as _care_item_instructions  # noqa: E402
if _care_item_instructions.enabled():
    from routes.care_item_instructions import build_router as build_care_item_instructions_router  # noqa: E402
    api_router.include_router(build_care_item_instructions_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-09-R001 / FF-21-R010 care views by horse, location and assignee (routes/care_views.py):
# mounts only when CARE_VIEWS_ENABLED is true for this environment.
from core import care_views as _care_views  # noqa: E402
if _care_views.enabled():
    from routes.care_views import build_router as build_care_views_router  # noqa: E402
    api_router.include_router(build_care_views_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-11-R006 observational Wellness Pulse (routes/care_wellness_pulse.py):
# mounts only when CARE_WELLNESS_PULSE_ENABLED is true for this environment.
from core import care_wellness_pulse as _care_wellness_pulse  # noqa: E402
if _care_wellness_pulse.enabled():
    from routes.care_wellness_pulse import build_router as build_care_wellness_pulse_router  # noqa: E402
    api_router.include_router(build_care_wellness_pulse_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# Help on a horse's profile (routes/care_horse_help.py, founder 8 Nov 2026 item 9): who to turn to for this horse,
# read-only; mounts only when CARE_HORSE_HELP_ENABLED is true.
from core import care_horse_help as _care_horse_help  # noqa: E402
if _care_horse_help.enabled():
    from routes.care_horse_help import build_router as build_care_horse_help_router  # noqa: E402
    api_router.include_router(build_care_horse_help_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# Owner transparency T3 staff notes (routes/care_staff_notes.py): a staff-only
# note store outside care notes; mounts only when CARE_STAFF_NOTES_ENABLED is true.
from core import care_staff_notes as _care_staff_notes  # noqa: E402
if _care_staff_notes.enabled():
    from routes.care_staff_notes import build_router as build_care_staff_notes_router  # noqa: E402
    api_router.include_router(build_care_staff_notes_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# Owner transparency T5 legacy-note review (routes/care_note_review.py): barn management releases or moves the
# notes written before CARE_NOTES_RELEASE_FROM; mounts only when CARE_NOTES_REVIEW_ENABLED is true.
from core import care_note_review as _care_note_review  # noqa: E402
if _care_note_review.enabled():
    from routes.care_note_review import build_router as build_care_note_review_router  # noqa: E402
    api_router.include_router(build_care_note_review_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-11-R002 typed owner care requests (routes/care_owner_requests.py):
# mounts only when CARE_OWNER_REQUESTS_ENABLED is true for this environment.
from core import care_owner_requests as _care_owner_requests  # noqa: E402
if _care_owner_requests.enabled():
    from routes.care_owner_requests import build_router as build_care_owner_requests_router  # noqa: E402
    api_router.include_router(build_care_owner_requests_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-10-R004..R006 grouped provider visits organised by the barn (routes/care_group_visits.py):
# mounts only when CARE_GROUP_VISITS_ENABLED is true for this environment.
from core import care_group_visits as _care_group_visits  # noqa: E402
if _care_group_visits.enabled():
    from routes.care_group_visits import build_router as build_care_group_visits_router  # noqa: E402
    api_router.include_router(build_care_group_visits_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-08-R005 review of a changed care instruction (routes/care_instruction_reviews.py):
# mounts only when CARE_INSTRUCTION_REVIEWS_ENABLED is true for this environment.
from core import care_instruction_reviews as _care_instruction_reviews  # noqa: E402
if _care_instruction_reviews.enabled():
    from routes.care_instruction_reviews import build_router as build_care_instruction_reviews_router  # noqa: E402
    api_router.include_router(build_care_instruction_reviews_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-10-R007 slice 3: the barn's horse-document review queue and accepting a document (routes/care_document_review.py):
# mounts only when CARE_DOCUMENT_REVIEW_ENABLED is true for this environment.
from core import care_document_review as _care_document_review  # noqa: E402
if _care_document_review.enabled():
    from routes.care_document_review import build_router as build_care_document_review_router  # noqa: E402
    api_router.include_router(build_care_document_review_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# FF-10-R007 slice 2: stall-rest restrictions as versions and rehab review items (routes/care_rehab_limits.py):
# mounts only when CARE_REHAB_LIMITS_ENABLED is true for this environment.
from core import care_rehab_limits as _care_rehab_limits  # noqa: E402
if _care_rehab_limits.enabled():
    from routes.care_rehab_limits import build_router as build_care_rehab_limits_router  # noqa: E402
    api_router.include_router(build_care_rehab_limits_router(
        db=db,
        get_current_user=get_current_user,
    ), dependencies=PRODUCT_FACILITY_DEPS)

# Phase 15.A — facility-level Stripe Subscriptions (routes/subscriptions.py)
# Mixed-auth router (anonymous `/webhook/stripe-subscriptions` + public
# `/billing/plans-public` + authenticated tenant routes). Optional-auth
# variant: anonymous pass-through; authenticated tenant call from a
# disabled facility → 403 "Facility unavailable" (Codex round-1 fix).
api_router.include_router(build_subscriptions_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH)

# FD-2026-09-11-03 slice 2 — the RevenueCat webhook receiver for store
# subscriptions (routes/store_subscriptions_webhook.py). Anonymous like the
# Stripe webhooks: same optional-auth variant, verified by the shared secret
# in the Authorization header.
api_router.include_router(build_store_subscriptions_webhook_router(db=db),
                          dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH)

# G1 — provider payments: Stripe Connect onboarding, provider-created
# invoices, and owner-facing checkout (routes/service_provider_payments.py).
# Mixed-auth router (anonymous `/webhook/stripe-provider-payments` +
# authenticated provider/owner routes) — same optional-auth variant and
# same reasoning as the Stripe Subscriptions router just above.
api_router.include_router(build_service_provider_payments_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH + PAYWALL_DEPS)

# G1 — trainer billing packages: Stripe Connect onboarding, package
# offerings/purchase, and the owner-facing checkout
# (routes/trainer_billing_packages.py). Same mixed-auth reasoning as
# provider payments just above.
api_router.include_router(build_trainer_billing_packages_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH + PAYWALL_DEPS)

# KYC-2 — practice-level Connected Accounts (routes/provider_practices.py):
# practices, memberships, the Authorized Representative attestation, and the
# practice's own Express account (business_type company), all behind
# PROVIDER_PRACTICE_ACCOUNTS_ENABLED (every route is 404 while it is off).
# Authenticated provider routes only: a practice account's account.updated
# events arrive on the provider-payments webhook above and are routed to the
# practice row by core/provider_kyc.py.
api_router.include_router(build_provider_practices_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-26-R004 — "Visit prep", what happens before a provider's visit
# (core/provider_visit_prep.py), behind PROVIDER_FEATURES=visit_prep. Kept
# apart from Care's preparation records and care tasks by design.
api_router.include_router(build_provider_visit_prep_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-27-R002 — professional credential claims and their manual verification
# (core/provider_credentials.py, FD-2026-09-20-01 D-V3/D-V10), behind
# PROVIDER_FEATURES=credentials (every route is 404 while it is off).
api_router.include_router(build_provider_credentials_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R002 — a provider's offered-service menu and client service requests
# (core/provider_service_menu.py; founder decision 27 Oct 2026, Part C), behind
# PROVIDER_FEATURES=service_menu (every route is 404 while it is off). A
# request never books or charges by itself.
api_router.include_router(build_provider_service_menu_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-27-R008 — dispute cases on provider invoices (core/dispute_cases.py;
# founder adoption 27 Oct 2026 of BPF-FD-016 / BPF-WF-009 / BPF-SM-008),
# behind PROVIDER_FEATURES=disputes (every route is 404 while it is off).
api_router.include_router(build_dispute_cases_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-27-R001/R003/R004/R005/R011 — the provider directory (core/provider_directory.py;
# founder decision 27 Oct 2026, "Build dormant now"), behind
# PROVIDER_FEATURES=directory, off through the pilot (every route is 404 while it is off).
api_router.include_router(build_provider_directory_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-27-R009 — booking requests from the directory, first part (core/provider_booking_requests.py): opt-in,
# request, decline, expiry and lapse; availability unknown and nothing granted or booked. Behind
# PROVIDER_FEATURES=directory_bookings together with directory (every route is 404 while either is off).
api_router.include_router(build_provider_booking_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-26-R003 — service-visit requests with preferred timing and a response deadline
# (core/provider_visit_requests.py), behind PROVIDER_FEATURES=visit_requests (404 while off).
api_router.include_router(build_provider_visit_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R006 — recurring provider service plans on core/agreement_lifecycle.py (founder A25 with
# QR-103/104/106), behind PROVIDER_FEATURES=service_plans (404 while off).
api_router.include_router(build_provider_service_plans_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-27-R006 — referral codes and the retained-payment trigger (core/provider_referrals.py;
# founder rows A26 and B19, 27 Oct 2026), behind PROVIDER_FEATURES=referrals (404 while off).
# Finance's grant stays off until FINANCE_FEATURES=referral_credit.
api_router.include_router(build_provider_referrals_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R009 — provider succession, part C: per-horse consent (core/provider_succession.py;
# founder decision 27 Oct 2026, B17), behind PROVIDER_FEATURES=succession (404 while off).
api_router.include_router(build_provider_succession_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R009 — provider dormancy, part A (core/provider_dormancy.py; founder decision
# 27 Oct 2026, B17, 365 days), behind PROVIDER_FEATURES=dormancy (404 while off).
api_router.include_router(build_provider_dormancy_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R008 — service versus financial closure (core/provider_service_closure.py; founder
# adoption 27 Oct 2026, answer 31 Oct 2026), behind PROVIDER_FEATURES=service_closure (404 while off).
api_router.include_router(build_provider_service_closure_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-45-R006 — the read-only pilot-close scorecard (core/pilot_close_scorecard.py;
# founder decisions 27 Oct 2026, A12 = B11), behind PROVIDER_FEATURES=pilot_scorecard
# (404 while it is off).
api_router.include_router(build_pilot_close_scorecard_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)
# FF-45-R005 — testimonial consent records (core/testimonial_consents.py; founder
# decisions 27 Oct 2026, A11 + B10 "Build consent in-app"), behind
# PROVIDER_FEATURES=testimonial_consents (every route is 404 while it is off). Not
# behind the facility gate: a person's consent and its revocation are theirs, not
# their barn's, so a disabled or restricted barn never blocks revoking it.
api_router.include_router(build_testimonial_consents_router(
    db=db,
    get_current_user=get_current_user,
))

# FF-02-R008 — controlled duplicate-identity review (core/identity_duplicates.py),
# behind IDENTITY_FEATURES=duplicate_review (every route is 404 while it is off).
# Platform reviewers record decisions; nothing merges or rewrites an account.
# Platform-only routes: no facility subscription gate (PRODUCT_FACILITY_DEPS) applies.
api_router.include_router(build_identity_duplicates_router(
    db=db,
    get_current_user=get_current_user,
))

# FF-42-R006 — emergency (break-glass) access grants (core/break_glass.py),
# behind IDENTITY_FEATURES=break_glass (every route is 404 while it is off).
api_router.include_router(build_break_glass_router(
    db=db,
    get_current_user=get_current_user,
))

# Correcting a recorded date of birth (core/birthdate_corrections.py, lead 9 Nov 2026): an account's own date behind
# IDENTITY_FEATURES=birthdate_required (404 while it is off); a barn's rider record, unswitched (founder 23-1).
api_router.include_router(build_birthdate_corrections_router(
    db=db,
    get_current_user=get_current_user,
))

# FF-26-R002 / FF-26-R005 — planned provider visits with flexible timing and
# per-horse results (core/provider_visits.py), behind
# PROVIDER_FEATURES=provider_visits (every route is 404 while it is off).
api_router.include_router(build_provider_visits_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Providers Phase 4a (founder 14b, 20a-20c): a provider's recommendations on a horse they serve
# (core/provider_recommendations.py), behind PROVIDER_FEATURES=provider_recommendations (404 while off).
api_router.include_router(build_provider_recommendations_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Providers 5b (founder 20d-20f, 19f): a provider asks the owner side for a later end date on their ledger access
# (core/provider_access_requests.py), behind PROVIDER_FEATURES=provider_access_requests with grant_extension.
api_router.include_router(build_provider_access_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# FF-46-R005 — guided temporary requests (core/temporary_requests.py, founder
# decision QR-077), behind PROVIDER_FEATURES=temporary_requests (every route but
# capabilities is 404 while it is off).
api_router.include_router(build_temporary_requests_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# G1 — barn invoice collection: the anonymous Stripe webhook that confirms
# an owner's Checkout payment of a barn invoice and syncs the barn's Connect
# status (routes/barn_invoice_payments.py). The authenticated half (barn
# Connect onboarding + owner checkout) lives in routes/billing.py, mounted
# above under the full facility gate; only the webhook needs the optional-
# auth variant — same reasoning as the two Connect routers just above.
api_router.include_router(build_barn_invoice_payments_router(
    db=db,
), dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH)

# Provider-authenticated raw-body endpoint; never uses a caller-supplied tenant.
# Its dedicated signing secret is required even in local/test environments.
api_router.include_router(build_invoice_email_webhook_router(db=db))
# FF-29-R011: the email service's signed delivery events for notification emails, with their own secret; 404 unless
# COMMS_FEATURES names email_delivery_evidence and dispatch_ledger.
api_router.include_router(build_notification_email_webhook_router(db=db))

# Phase 15.D — manual trigger for the subscription-email dispatcher.
api_router.include_router(build_subscription_emails_router(
    db=db,
    get_current_user=get_current_user,
))

# Phase 15.E — Platform-admin billing dashboard endpoints.
api_router.include_router(build_admin_billing_router(
    db=db,
    get_current_user=get_current_user,
))

# Platform-admin refund/void/credit authority (FD-OPS-024, platform tier) —
# routes/admin_billing_actions.py. Deliberately a separate router/file from
# routes/admin_billing.py: that one is read-only observability gated by a
# platform role and, while IDENTITY_FEATURES=platform_role_matrix is off, the
# barn-scoped `admin:access` capability too; this one moves real money and is
# gated by the platform-role system alone (see that module's docstring).
api_router.include_router(build_admin_billing_actions_router(
    db=db,
    get_current_user=get_current_user,
))

# Retention and deletion job, legal holds (FD-2026-09-09-20) —
# routes/retention.py over core/retention.py. Platform-tier authority like
# the billing actions above; the job itself runs from core/lifespan.py in
# dry run unless RETENTION_JOB_APPLY is set (cutover plan §4.5).
api_router.include_router(build_retention_router(
    db=db,
    get_current_user=get_current_user,
))

# Recurring charges — Phase 9B-1 billing templates (routes/recurring_charges.py)
api_router.include_router(build_recurring_charges_router(
    db=db,
    get_current_user=get_current_user,
    clean=clean,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# System — root + health (routes/system.py)
api_router.include_router(build_system_router(db))

# Admin Portal — platform-level role foundation (Admin-1).
from routes.admin_portal import build_router as build_admin_portal_router  # noqa: E402
api_router.include_router(build_admin_portal_router(
    db=db,
    get_current_user=get_current_user,
))

# Support intake — authenticated pilot feedback/bug reports.
api_router.include_router(build_support_router(
    db=db,
    get_current_user=get_current_user,
))

# Draft-only AI intake/extraction pipeline. This surface creates private source
# upload intents and review-required draft jobs only; it does not save official
# product records or perform mutation-capable AI actions.
api_router.include_router(build_ai_assistant_router(
    db=db,
    get_current_user=get_current_user,
    create_invoice=billing_router.create_ai_invoice_draft,
), dependencies=PRODUCT_FACILITY_DEPS)

# The in-app AI assistant's chat route (FD-2026-12-18-01, step 1b; routes/assistant_chat.py): its switch first, so
# with AI_FEATURES not naming assistant_chat it answers 404 before sign-in, then the facility guard.
api_router.include_router(_assistant_chat.build_router(db=db, get_current_user=get_current_user),
                          dependencies=[_assistant_chat.SWITCH, *PRODUCT_FACILITY_DEPS])
# Step 1d: the answers people reported, read by platform staff. The same switch; a platform route, so not the facility
# guard: its own platform-role gate and privileged session decide.
api_router.include_router(_assistant_chat.build_staff_router(db=db, get_current_user=get_current_user),
                          dependencies=[_assistant_chat.SWITCH])

# Protected unfinished inputs remain private and have no domain side effects.
api_router.include_router(build_recovery_custody_operations_router(db=db, get_current_user=get_current_user))
api_router.include_router(build_input_recovery_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Analytics (routes/analytics.py)
api_router.include_router(build_analytics_router(db, get_current_user, require_setup_role),
                          dependencies=PRODUCT_FACILITY_DEPS)

# Owner digest + weekly recap HTTP routes (routes/digests.py)
api_router.include_router(build_digests_router(db=db, get_current_user=get_current_user),
                          dependencies=PRODUCT_FACILITY_DEPS)

# Barn provisioning — Phase 4D multi-barn (routes/barns.py)
api_router.include_router(build_barns_router(
    db=db,
    get_current_user=get_current_user,
    hash_pwd=hash_pwd,
    user_safe=_user_safe,
    new_id=new_id,
    onboarding_steps=ONBOARDING_STEPS,
), dependencies=PRODUCT_FACILITY_DEPS)

# Audit log read API — Phase 5D (routes/audit.py)
api_router.include_router(build_audit_router(db=db, get_current_user=get_current_user),
                          dependencies=PRODUCT_FACILITY_DEPS)

# Self-service data export + account deletion (routes/account.py) — closes the
# PIA-identified gap, FD-OPS-038. Deliberately NOT gated behind
# PRODUCT_FACILITY_DEPS: a user must be able to export or delete their own
# data even if their barn's facility has been disabled.
api_router.include_router(build_account_router(db=db, get_current_user=get_current_user))

# Owner Updates — Phase 7A Owner Trust Layer (routes/owner_updates.py)
api_router.include_router(build_owner_updates_router(
    db=db,
    get_current_user=get_current_user,
    list_collection=list_collection,
    clean=clean,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# Owner self-service reads — Phase 7D-2 (routes/owner.py)
api_router.include_router(build_owner_router(db=db, get_current_user=get_current_user),
                          dependencies=PRODUCT_FACILITY_DEPS)

# Codex feature backlog foundations — additive modules and integration-ready
# shells alongside the Emergent founder-beta routes.
api_router.include_router(build_backlog_router(
    db=db,
    get_current_user=get_current_user,
    new_id=new_id,
), dependencies=PRODUCT_FACILITY_DEPS)

# FD-2026-09-09-14 — native Excel and PDF report files (routes/report_exports.py):
# the six customer-facing report families and the custom-builder selection
# as real .xlsx/.pdf downloads; the export manifest above stays as it is.
api_router.include_router(build_report_exports_router(
    db=db,
    get_current_user=get_current_user,
), dependencies=PRODUCT_FACILITY_DEPS)

# Build-Next-6A — document-signature provider readiness.
# Connector status only: no provider API calls, no envelopes, no signed document
# storage, and no participation gates.
api_router.include_router(
    build_document_signatures_router(get_current_user=get_current_user, include_webhook=False),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-30-R010 — the DocuSign Connect webhook. Anonymous like the Stripe webhooks
# (same optional-auth variant): DocuSign never signs in, so the signed-in gate
# above refused every call with 401 before the route ran. The route verifies
# the HMAC signature, Connect configuration and account itself.
api_router.include_router(build_docusign_webhook_router(), dependencies=PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH)

# FF-30-R012 — paperwork matches and gaps for one member: a read-only review
# aid. It decides and writes nothing.
api_router.include_router(
    build_paperwork_review_router(db=db, get_current_user=get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)

# FF-30-R012 — stored agreement template text as immutable, hashed versions
# (core/agreement_texts.py, founder row 17, 27 Oct), behind
# AI_FEATURES=agreement_explanation (every route is 404 while it is off).
api_router.include_router(
    build_agreement_texts_router(db=db, get_current_user=get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)

# FF-30-R006 — send a document request for signature through DocuSign
# (core/docusign_envelopes.py, founder rows D1-D5, 28 Oct), behind
# COMMS_FEATURES=docusign_send (every route is 404 while it is off). Live
# envelopes also need DOCUSIGN_LIVE_ENVELOPES_ENABLED and live hosts.
api_router.include_router(
    build_docusign_sending_router(db=db, get_current_user=get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)
# FF-30-R009 PR A — amendments of a signed agreement (core/agreement_amendments.py), behind
# COMMS_FEATURES=agreement_amendments: its switch is read ahead of the facility gate, so off every route is 404 before
# anything is read.
from core.agreement_amendments import switched_on as amendments_on  # noqa: E402
api_router.include_router(
    build_agreement_amendments_router(db=db, get_current_user=get_current_user),
    dependencies=[_Depends(amendments_on), *PRODUCT_FACILITY_DEPS],
)
# The DocuSign sign-in check (super admin with a fresh step-up, audited,
# read-only), without the facility gate, as break-glass is mounted.
api_router.include_router(build_docusign_platform_router(db=db, get_current_user=get_current_user))

# Phase HorseOps-1A — composed read-only Care Ledger endpoint.
# The line below is the Admin-4b enforcement gate for this surface.
# A disabled-facility member calling /api/horse-ledger/{horse_id} hits
# 403 "Facility unavailable" before any controller code runs. Removing
# `dependencies=PRODUCT_FACILITY_DEPS` would silently disable the gate —
# `test_get_ledger_disabled_facility_gate_applies` guards against that.
api_router.include_router(
    build_horse_ledger_router(db=db, get_current_user=get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)

# Horse Passport ownership transfer workflow. This is facility-gated product
# data and intentionally transfers only owner-safe categories from the current
# policy slice.
api_router.include_router(
    build_horse_transfers_router(
        db=db,
        get_current_user=get_current_user,
        new_id=new_id,
    ),
    dependencies=PRODUCT_FACILITY_DEPS,
)

# FF-06: horse life events (behind HLC_FEATURES=lifecycle_facts) and the
# identity capability table.
api_router.include_router(
    build_horse_life_facts_router(db=db, get_current_user=get_current_user),
    dependencies=PRODUCT_FACILITY_DEPS,
)

app.include_router(api_router)
from core.quick_add_commands import install as install_quick_add_commands
install_quick_add_commands(app, db=db, get_current_user=get_current_user, prefix="/api")

# ---------------- Middleware ----------------
# Added first, so it is the innermost ASGI middleware: CORS and
# RequestContextMiddleware wrap it, so a 413 for an over-sized body still
# carries CORS headers and an X-Request-ID. It still refuses before the handler
# reads the body (core/request_body_limit.py); no outer middleware reads it.
app.add_middleware(RequestBodyLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=get_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
    # P01-D (R-465-06): the admin shell on its own origin reads the refusal
    # code off this response header; a browser hides non-safelisted response
    # headers unless they are exposed. Origin and credential rules unchanged.
    # FF-03-R007: the wait a 429 names. FF-28-R001 Unread: when a list read as Unread was read (Mark all as read).
    # Free period slice 1b: the code of a refusal whose words are a plain string (core.paywall_gate.REFUSAL_CODE_HEADER).
    expose_headers=["X-Privileged-Session", "X-Request-ID", "Content-Disposition", "Retry-After", "X-Unread-As-Of",
                    "X-Refusal-Code"],
)
app.add_middleware(SecurityHeadersMiddleware)
# Siri voice actions: refused unless VOICE_FEATURES names siri (core/voice_features.py).
from core.voice_features import VoiceOriginGate  # noqa: E402
app.add_middleware(VoiceOriginGate)
# Phase 10A: assigns request_id + emits the request-completion log.
# Pure ASGI (contextvar-safe); additive X-Request-ID header only.
app.add_middleware(RequestContextMiddleware)
# The trusted client address for rate limits and audit rows, once per request
# (core/client_ip.py: X-Forwarded-For's first entry is client-controlled).
# C47 silent hold: an invitation's age check and send start only after the whole response has gone out, so they never
# change when it finishes (core/invite_holds.py). Just inside the client address, which passes the body through.
from core.invite_holds import SendsAfterResponse, hold_outside_error_handler  # noqa: E402
app.add_middleware(SendsAfterResponse)
app.add_middleware(ClientIpMiddleware)
# ... and outside Starlette's ServerErrorMiddleware too, so an unhandled error's 500 goes out before any send starts.
hold_outside_error_handler(app)

# The in-app AI assistant's tool rules (FD-2026-12-18-01): with AI_FEATURES naming assistant_chat, start-up fails
# closed on a tool route, dependency, person-field declaration or middleware the rules do not allow
# (core/assistant/runner.check_startup). With it off nothing from core/assistant is imported here. It is called at the
# end of this file, so it checks the app as fully built.
from core import ai_features as _ai_features  # noqa: E402


def _assistant_start_up(env=None) -> bool:
    if not _ai_features.enabled(_ai_features.ASSISTANT_CHAT, env):
        return False
    from core.assistant.runner import check_startup
    check_startup(app, get_current_user=get_current_user, require_active_facility=require_active_facility)
    return True

# ---------------- Lifecycle (startup/shutdown + background loops) ----------------
register_lifecycle(app, send_nudges=_send_nudges, operations_router=operations_router)

if _care_w1.switch_on():
    # Registered after register_lifecycle, so it runs after Identity's FW-01
    # readiness binding in on_startup: install W1's indexes, then bind W1.
    @app.on_event("startup")
    async def _care_w1_startup():
        try:
            await _care_w1.startup(db)
        except Exception:
            logging.getLogger(__name__).exception("Care W1 activation failed; it stays held")


# Last, once the app is fully built: the assistant's tool rules (_assistant_start_up, above).
_assistant_start_up()
