"""core/readiness_rubric.py — the readiness evaluation rubric (FD-2026-09-09-29).

Supersedes RF4 (core/rf4_feature_completion_certification.py), which is now
its predecessor and is kept only as the source of the feature-module
classifications. The founder's rule, as code:

* every line item has a status, and a status of ``launch_ready`` is allowed
  only when the item cites at least one test that exists in the repository
  and is not in the CI known-failure baseline, and every other reference
  (document, module, decision) resolves;
* every item that is not ``launch_ready`` carries a straightforward outline:
  the ordered steps that take it to launch-ready;
* the rubric covers every launch area and references every RF proof module,
  so it is at least as broad as RF4 and the RF series it evaluates.

``evaluate()`` checks those rules against the working tree and reports every
violation as a finding; ``render_markdown()`` writes the evaluation report.
The tests in backend/tests/test_readiness_rubric.py fail on any finding, so
a claim without proof, or a gap without an outline, cannot be committed.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]

RUBRIC_VERSION = "2026-09-10"
DECISION = "FD-2026-09-09-29"
SUPERSEDES = "RF4 feature completion certification (backend/core/rf4_feature_completion_certification.py)"
BASELINE_PATH = "backend/tests/ci_known_failure_baseline.json"

STATUS_LAUNCH_READY = "launch_ready"   # built, proven by tests, nothing left to do
STATUS_GATED = "gated"                 # built and proven; activation waits on a founder gate or external proof
STATUS_NOT_READY = "not_ready"         # launch scope, work remains
STATUS_DEFERRED = "deferred"           # out of launch scope by decision; the outline says what it would take
STATUSES = (STATUS_LAUNCH_READY, STATUS_GATED, STATUS_NOT_READY, STATUS_DEFERRED)

KIND_TEST = "test"          # backend/tests/<file>::<function>
KIND_DOC = "doc"            # repository path of a document
KIND_MODULE = "module"      # repository path of a source module
KIND_DECISION = "decision"  # FD-… id in docs/FOUNDER_DECISIONS_2026-09-09.md
KINDS = (KIND_TEST, KIND_DOC, KIND_MODULE, KIND_DECISION)

AREAS: Tuple[str, ...] = (
    "Enrollment and identity",
    "Access fences and tenancy",
    "Billing, payments, and payouts",
    "Provider and Premium",
    "Owner, trainer, and staff surfaces",
    "Messaging, notifications, and safeguarding",
    "Documents, storage, and retention",
    "Field, mobile, and offline",
    "Platform administration, audit, and security",
    "Launch operations and evidence",
)

# Every RF proof module must be referenced by at least one item.
RF_MODULES: Tuple[str, ...] = tuple(
    f"backend/core/{name}.py" for name in (
        "rf1_data_fences_capability_gates_proof", "rf2_identity_access_migration_proof",
        "rf3_onboarding_import_setup_proof", "rf4_feature_completion_certification",
        "rf5_web_enrollment_account_health", "rf6_canonical_systems_consolidation",
        "rf7_owner_client_portal_hardening", "rf8_staff_workforce_model", "rf9_trainer_operating_center",
        "rf10_service_provider_care_partner", "rf11_property_location_map_community_help",
        "rf12_billing_payments_exports_financial_truth", "rf13_messaging_notifications_delivery_truth",
        "rf14_documents_signatures_storage_consolidation", "rf15_offline_lock_screen_field_reliability",
        "rf16_pwa_native_app_store_readiness", "rf17_feature_shell_ux_truth",
        "rf18_qa_uat_public_launch_readiness", "rf19_staging_uat_evidence_capture",
    )
)


@dataclass(frozen=True)
class Proof:
    kind: str
    reference: str
    note: str = ""


@dataclass(frozen=True)
class LineItem:
    key: str
    area: str
    claim: str
    status: str
    proofs: Tuple[Proof, ...] = ()
    outline: Tuple[str, ...] = ()
    owner: str = "engineering"


def T(reference: str, note: str = "") -> Proof:
    return Proof(KIND_TEST, reference, note)


def D(reference: str, note: str = "") -> Proof:
    return Proof(KIND_DOC, reference, note)


def M(reference: str, note: str = "") -> Proof:
    return Proof(KIND_MODULE, reference, note)


def FD(reference: str, note: str = "") -> Proof:
    return Proof(KIND_DECISION, reference, note)


A_ENROLL, A_ACCESS, A_BILLING, A_PROVIDER, A_SURFACES, A_MESSAGING, A_DOCS, A_FIELD, A_ADMIN, A_LAUNCH = AREAS

LINE_ITEMS: Tuple[LineItem, ...] = (
    # ---- Enrollment and identity -------------------------------------------------------------
    LineItem(
        "signup_required_fields_per_path", A_ENROLL,
        "Public sign-up refuses a thin request per enrollment path, stores the profile, country, state, and an "
        "explicit Terms and Privacy consent record with versions.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_signup_required_fields.py::test_consent_must_be_explicit_true_for_both_terms_and_privacy"),
         T("backend/tests/test_signup_required_fields.py::test_signup_page_collects_the_same_fields_before_creating_the_account"),
         M("backend/core/signup_requirements.py"), FD("FD-2026-09-09-06")),
    ),
    LineItem(
        "legal_pages_versioned_consent", A_ENROLL,
        "Public Terms and Privacy pages exist, the consent checkboxes link to them, and the page versions are the "
        "versions recorded on the account; no legal review of the text is recorded, and the Privacy Policy doesn't give "
        "the legal entity name and mailing address yet.",
        STATUS_GATED,
        (T("backend/tests/test_legal_pages.py::test_page_versions_are_the_versions_the_backend_records_on_consent"),
         T("backend/tests/test_legal_pages.py::test_pages_show_the_version_and_no_draft_notice_and_cover_the_register_windows"),
         D("docs/LEGAL_PAGES.md")),
        ("Founder obtains legal review of the Terms and Privacy Policy.",
         "Apply legal's text, with the legal entity name and mailing address, to frontend/src/pages/LegalPage.jsx.",
         "Bump TERMS_VERSION and PRIVACY_VERSION in frontend/src/lib/legalVersions.js and core/signup_requirements.py.",
         "Set LEGAL_REVIEW_STATUS to approved, update the test pin, record the approval in the decisions log."),
        "founder",
    ),
    LineItem(
        "signup_profile_types_fd30", A_ENROLL,
        "The public selector offers the thirteen profile types in the founder's order, each fixing its role and "
        "enrollment path, with facility service checkboxes and lesson disciplines, a typed provider with a specify "
        "option, and rider (over 18) and guardian limited-trial sign-up with the facility contact fields.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_signup_profile_types.py::"
           "test_the_thirteen_profile_types_in_the_founders_order_and_their_roles"),
         T("backend/tests/test_signup_profile_types.py::"
           "test_each_profile_type_accepts_the_decided_shape_and_stores_its_role_and_path"),
         T("backend/tests/test_signup_profile_types.py::test_a_thin_body_is_refused_with_every_missing_field_named"),
         T("backend/tests/test_signup_profile_types.py::"
           "test_facility_services_are_a_closed_list_and_lesson_options_need_disciplines"),
         T("backend/tests/test_signup_profile_types.py::"
           "test_rider_over_18_signs_up_into_the_limited_trial_with_the_facility_contact"),
         T("backend/tests/test_signup_profile_types.py::test_parent_guardian_signs_up_publicly_into_the_limited_trial"),
         T("backend/tests/test_signup_profile_types.py::"
           "test_the_selector_and_the_signup_page_carry_the_thirteen_types_in_order"),
         M("backend/core/signup_profile_types.py"), D("docs/SIGNUP_PROFILE_TYPES.md"), FD("FD-2026-09-09-30")),
    ),
    LineItem(
        "limited_trial_enforcement", A_ENROLL,
        "The seven-day limited trial is enforced: one horse, writes refused after expiry, reads continue, the "
        "window stamped at sign-up.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_launch_migrations.py::test_limited_trial_state_and_rule_as_data"),
         T("backend/tests/test_launch_migrations.py::test_limited_trial_caps_horses_at_one_then_refuses_writes_after_expiry"),
         T("backend/tests/test_launch_migrations.py::test_signup_through_the_limited_trial_path_stamps_the_window"),
         M("backend/core/limited_trial.py"), D("docs/LAUNCH_MIGRATIONS.md")),
    ),
    LineItem(
        "leasee_grants_fd08", A_ENROLL,
        "Leasee access is a grant with owner oversight, pending-by-email activation, revocation, expiry, and audit "
        "history, with the owner-portal and horse-profile surfaces.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_leasee_grants.py::test_owner_trainer_and_manager_may_grant_and_nobody_else"),
         T("backend/tests/test_leasee_grants.py::test_owner_oversight_and_revocation_rules"),
         T("backend/tests/test_leasee_grants.py::test_pending_email_grant_activates_when_the_account_joins_the_barn"),
         M("backend/core/leasee_grants.py"), D("docs/LEASEE_ACCESS.md"), FD("FD-2026-09-09-08")),
    ),
    LineItem(
        "marketplace_signup_review_posture", A_ENROLL,
        "Owner, trainer, facility, and service-provider sign-up are active at once, each in its own workspace; "
        "riders over 18 and guardians enroll publicly into the limited trial (FD-30); staff are not public main "
        "paths.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_signup_required_fields.py::"
           "test_a_new_signup_is_not_held_and_the_guard_still_blocks_rejected_and_old_held_accounts",
           "runs in CI; pins FD-2026-11-12-01 for trainer, barn owner and service provider"),
         T("backend/tests/test_signup_required_fields.py::"
           "test_a_rejected_or_still_held_account_is_refused_on_real_routes",
           "runs in CI; a rejected or still-held account's own token is refused on real routes"),
         T("backend/tests/test_marketplace_signup.py::test_signup_horse_owner_active", "live-only"),
         T("backend/tests/test_marketplace_signup.py::test_signup_trainer_active_at_once", "live-only"),
         T("backend/tests/test_rf5_web_enrollment_account_health.py::"
           "test_rf5_keeps_staff_invite_first_while_riders_and_guardians_enroll_publicly"),
         M("backend/routes/auth.py"), M("backend/core/rf5_web_enrollment_account_health.py"),
         D("docs/FOUNDER_DECISIONS_2026-11-12.md"), D("docs/RF5_WEB_ENROLLMENT_ACCOUNT_HEALTH.md")),
    ),
    LineItem(
        "account_deletion_and_export", A_ENROLL,
        "Members can export their data and delete their account with the minor, sole-guardian, and sole-admin "
        "protections; deletion tombstones identifiers and keeps the audit trail.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_account_lifecycle.py::test_adult_self_delete_happy_path"),
         T("backend/tests/test_account_lifecycle.py::test_minor_cannot_self_delete"),
         T("backend/tests/test_account_lifecycle.py::test_guardian_assisted_deletion_of_linked_minor_succeeds"),
         M("backend/core/account_lifecycle.py")),
    ),
    LineItem(
        "auth_hardening", A_ENROLL,
        "Login lockout, single-use expiring tokens, and production refusal of weak secrets.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_login_lockout.py::test_threshold_triggers_lockout"),
         T("backend/tests/test_auth_tokens.py::test_token_is_single_use"),
         T("backend/tests/test_config.py::test_resolve_rejects_insecure_secret_in_production")),
    ),
    # ---- Access fences and tenancy -----------------------------------------------------------
    LineItem(
        "barn_isolation", A_ACCESS,
        "Every domain read and write is barn-scoped; cross-barn access is 404 without side effects; the barn_id "
        "backfill is idempotent and keeps the standalone-owner marker.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_4e_isolation_core.py::test_horses_list_isolation_both_directions"),
         T("backend/tests/test_gate_c1_cross_barn_isolation_ci_proof.py::test_gate_c1_cross_barn_mutations_404_without_side_effects_in_ci"),
         T("backend/tests/test_barn_id_null_and_readiness_gaps.py::test_backfill_is_idempotent_on_a_second_run"),
         M("backend/core/tenancy.py")),
    ),
    LineItem(
        "capability_route_guard", A_ACCESS,
        "Every route that checks a capability declares it structurally, and every declared capability is known.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_capability_route_dependency_guard.py::test_fixed_capability_routes_have_structural_dependencies"),
         T("backend/tests/test_capability_route_dependency_guard.py::test_structural_capability_dependencies_reference_known_capabilities"),
         M("backend/core/permissions.py")),
    ),
    LineItem(
        "data_fences_rf1", A_ACCESS,
        "Owner-portal, billing, forms, and horse reads use stable identity relationships and barn scope, never "
        "display-name fallbacks.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf1_data_fences_capability_gates.py::test_rf1_owner_portal_access_does_not_use_display_name_fallbacks"),
         T("backend/tests/test_rf1_data_fences_capability_gates.py::test_rf1_owner_safe_horse_endpoint_uses_stable_relationships"),
         M("backend/core/rf1_data_fences_capability_gates_proof.py")),
    ),
    LineItem(
        "stable_staff_identity_rf2", A_ACCESS,
        "Staff access, time clock, and payroll use stable user ids; the legacy payroll name filter retires on the "
        "recorded backfill signal.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf2_identity_access_migration.py::test_rf2_time_clock_uses_staff_user_id_for_ownership"),
         T("backend/tests/test_payroll_name_filter_retirement.py::test_name_filter_is_refused_after_verification_and_staff_user_id_is_the_selector"),
         M("backend/core/rf2_identity_access_migration_proof.py"), M("backend/core/launch_migrations.py"),
         FD("FD-2026-09-09-25")),
    ),
    LineItem(
        "provider_grant_scoping_rf10", A_ACCESS,
        "A service provider sees only horses and care records under an explicit grant; Premium never widens it.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf10_service_provider_care_partner.py::test_provider_operating_center_is_explicit_grant_scoped"),
         T("backend/tests/test_rf10_service_provider_care_partner.py::test_provider_direct_horse_and_care_reads_are_grant_scoped"),
         M("backend/core/rf10_service_provider_care_partner.py"), M("backend/core/provider_access.py")),
    ),
    LineItem(
        "horse_ledger_access_grants_fd27", A_ACCESS,
        "Owners, trainers, barn owners, and barn managers grant horse-ledger access to providers and, when the horse "
        "is listed, to prospective trainers, facilities, buyers, and lessees, with identity-only redaction, a no-hide "
        "rule for material care records, non-retroactive revocation, and reasoned, standing-checked, owner-approved "
        "custodian removal; a removed custodian is fenced from every barn-scoped read of the horse "
        "(removed_custodian_barn_wide_reads).",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_horse_ledger_grants.py::"
           "test_owner_trainer_barn_owner_and_manager_may_grant_providers_and_nobody_else"),
         T("backend/tests/test_horse_ledger_grants.py::test_listing_gates_prospective_parties_and_never_providers"),
         T("backend/tests/test_horse_ledger_grants.py::"
           "test_redaction_is_identity_only_and_material_records_cannot_be_hidden"),
         T("backend/tests/test_horse_ledger_grants.py::test_provider_grants_reach_the_provider_reads_with_their_redactions"),
         T("backend/tests/test_horse_ledger_grants.py::test_owner_ends_any_access_and_revocation_is_not_retroactive"),
         T("backend/tests/test_horse_ledger_grants.py::"
           "test_owner_removes_a_trainer_with_a_reason_and_approves_the_transfer_of_care"),
         T("backend/tests/test_horse_ledger_grants.py::test_another_custodian_may_initiate_but_only_the_owner_finalises"),
         T("backend/tests/test_horse_ledger_grants.py::test_a_facility_dependent_owner_must_fix_account_standing_first"),
         M("backend/core/horse_ledger_grants.py"), M("backend/routes/horse_ledger_grants.py"),
         D("docs/HORSE_LEDGER_ACCESS.md"), FD("FD-2026-09-09-27")),
    ),
    LineItem(
        "removed_custodian_barn_wide_reads", A_ACCESS,
        "A barn owner, manager, or trainer the horse owner removed from a horse (FD-27) is fenced everywhere the "
        "barn scope reaches: the horse-ledger routes and grant routes (the original fence) and, through "
        "core/horse_scope.py, the horse list and detail, the horse writes by id, the passport, the care lists "
        "keyed by horse, the onboarding name lists, and the operations horse lookups; the 404 is the one a horse "
        "in another barn gives.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_removed_custodian_fence.py::test_a_removed_manager_gets_404_on_the_horse_and_never_sees_it_in_the_list"),
         T("backend/tests/test_removed_custodian_fence.py::test_the_care_lists_drop_the_fenced_horse_and_a_fenced_horse_id_is_404"),
         T("backend/tests/test_removed_custodian_fence.py::test_everyone_else_in_the_barn_and_the_owner_still_see_the_horse"),
         T("backend/tests/test_removed_custodian_fence.py::test_the_fence_reaches_the_onboarding_and_operations_reads_and_the_care_scope_helper"),
         T("backend/tests/test_owner_sees_everything.py::test_a_removed_custodian_gets_404_on_every_ledger_read",
           "the ledger fence"),
         T("backend/tests/test_care_fd27_fence_care_lists.py::test_a_removed_custodian_acknowledges_nothing_for_that_horse",
           "acknowledge, on the barn-wide missed-care list"),
         T("backend/tests/test_care_fd27_fence_care_lists.py::test_the_missed_care_notice_never_tells_a_removed_custodian_about_that_horse",
           "the missed-care notice"),
         T("backend/tests/test_ai_day_plan.py::test_a_removed_custodian_gets_nothing_about_that_horse", "the AI day plan"),
         M("backend/core/horse_scope.py"), FD("FD-2026-09-09-27")),
        (),
    ),
    LineItem(
        "owner_sees_everything_fd28", A_ACCESS,
        "The horse's owner reads the full ledger (identity, every care section, providers, health, daily checks, "
        "alerts, history, the manager's note on their own requests); the owner-visibility policy no longer narrows "
        "the owner; the retained boundary is platform internals only.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_owner_sees_everything.py::test_owner_ledger_is_the_full_ledger_despite_a_restrictive_policy"),
         T("backend/tests/test_owner_sees_everything.py::test_owner_reads_history_daily_checks_and_alerts"),
         T("backend/tests/test_owner_sees_everything.py::"
           "test_owner_summary_carries_full_sections_and_the_manager_note_on_the_owners_request"),
         T("backend/tests/test_owner_sees_everything.py::"
           "test_visibility_policy_writes_say_they_no_longer_apply_to_the_owner"),
         M("backend/routes/horse_ledger.py"), D("docs/HORSE_LEDGER_ACCESS.md"), FD("FD-2026-09-09-28")),
    ),
    # ---- Billing, payments, and payouts ------------------------------------------------------
    LineItem(
        "stripe_subscriptions_catalog", A_BILLING,
        "The subscription catalog validates in production against real Price IDs, Premium included; admin billing "
        "joins invoices, events, and emails per subscription.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_build_next_1_billing_launch_readiness.py::test_build_next_1_catalog_report_has_no_blockers_from_locked_constants"),
         T("backend/tests/test_service_provider_premium_readiness.py::test_production_boot_blocks_when_premium_price_ids_are_missing"),
         T("backend/tests/test_admin_billing_15e.py::test_subscription_detail_joins_invoices_events_emails"),
         M("backend/core/billing_provisioning.py")),
    ),
    LineItem(
        "webhook_security_and_idempotency", A_BILLING,
        "Stripe webhooks reject bad or missing signatures and are idempotent on duplicate events, on both the "
        "current and the legacy membership endpoints.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_barn_invoice_payments.py::test_webhook_rejects_bad_signature_when_secret_configured"),
         T("backend/tests/test_barn_invoice_payments.py::test_webhook_is_idempotent_on_duplicate_event_id"),
         T("backend/tests/test_membership_legacy_stripe_webhook_security.py::test_legacy_webhook_rejects_invalid_signature")),
    ),
    LineItem(
        "barn_invoices_connect_and_fees", A_BILLING,
        "Barn invoices collect through Stripe Checkout to the barn's Connected Account with the platform fee, "
        "refunds reverse transfers and fees correctly; proven in test mode, live money behind per-surface flags.",
        STATUS_GATED,
        (T("backend/tests/test_barn_invoice_payments.py::test_webhook_account_updated_syncs_barn_connect_status"),
         T("backend/tests/test_barn_invoice_payments.py::test_connect_collected_invoice_can_be_stripe_refunded_with_transfer_reversal"),
         T("backend/tests/test_barn_platform_fee.py::test_refund_of_a_non_connect_invoice_records_no_fee_reversal"),
         M("backend/core/rf12_billing_payments_exports_financial_truth.py"), D("docs/V5_PRODUCTION_CUTOVER_PLAN.md")),
        ("Founder creates the live Stripe product, prices, and webhook endpoints and places the keys in the vault "
         "(cutover plan section 4.2).",
         "Each STRIPE_LIVE_*_ENABLED surface is turned on one at a time with its own founder proof."),
        "founder",
    ),
    LineItem(
        "provider_kyc_eligibility", A_BILLING,
        "Seven-state payout eligibility derived from account.updated, redacted requirements, step-up "
        "notifications, deadline reminders, and admin review and hold that can only narrow.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_provider_kyc_eligibility.py::test_derivation_table_every_stripe_combination_maps_to_one_status"),
         T("backend/tests/test_provider_kyc_eligibility.py::test_redaction_keeps_field_names_and_error_codes_never_values"),
         T("backend/tests/test_provider_kyc_eligibility.py::test_account_updated_writes_eligibility_and_the_legacy_status"),
         M("backend/core/provider_kyc.py"), D("docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md")),
    ),
    LineItem(
        "practice_accounts_kyc2", A_BILLING,
        "Practice-level Connected Accounts with memberships and Authorized Representative attestation exist behind "
        "PROVIDER_PRACTICE_ACCOUNTS_ENABLED; no practice UI exists.",
        STATUS_DEFERRED,
        (T("backend/tests/test_provider_practices.py::test_every_practice_route_is_404_with_the_flag_off"),
         T("backend/tests/test_provider_practices.py::test_attestation_is_required_before_the_account_can_be_created"),
         M("backend/core/provider_practices.py"), FD("FD-2026-09-09-09")),
        ("Founder confirms whether a first-cohort provider is a clinic, farrier group, or multi-practitioner business.",
         "If so: build the practice management UI (create, memberships, attestation), run the Gate D test-mode proof "
         "in the architecture doc section 5, then set the flag.",
         "If not: leave the flag unset; nothing changes for individuals."),
        "founder",
    ),
    LineItem(
        "practice_as_payee_kyc3", A_BILLING,
        "An invoice's payee is resolved once at creation (choice, only eligible practice, or the individual), paid "
        "to that Connected Account with its own fee tier, refunds reverse from the stored payee, and the invoice "
        "page offers the choice.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_provider_practice_payee.py::test_resolution_rules_per_3_5"),
         T("backend/tests/test_provider_practice_payee.py::test_checkout_pays_the_practice_with_its_own_tier_and_block_rule"),
         T("backend/tests/test_provider_practice_payee.py::test_refunds_reverse_from_the_stored_payee"),
         M("backend/core/provider_payee.py"), FD("FD-2026-09-09-10")),
    ),
    LineItem(
        "fee_tiers_and_admin_billing_actions", A_BILLING,
        "Fee tiers are assigned only by platform billing authority and match the fee actually charged; refunds, "
        "voids, and credits write the ledger and the audit trail.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_provider_fee_tier_assignment.py::test_requires_platform_billing_authority"),
         T("backend/tests/test_provider_fee_tier_assignment.py::test_effective_fee_bps_matches_platform_fee_cents_precedence"),
         M("backend/routes/admin_billing_actions.py")),
    ),
    LineItem(
        "dunning_engine", A_BILLING,
        "The staged nonpayment clock, access blocks, and the platform-role dunning view; the automatic tick is "
        "staged automation, off at cutover.",
        STATUS_GATED,
        (T("backend/tests/test_dunning_engine.py::test_dunning_stage_for_days_past_due"),
         T("backend/tests/test_dunning_engine.py::test_is_dunning_access_blocked"),
         T("backend/tests/test_admin_portal_dunning.py::test_dunning_view_requires_platform_role"),
         M("backend/core/dunning.py")),
        ("Run the manual tick during the two-week evidence window.",
         "Founder unsets DISABLE_DUNNING_TICK and records the activation in the decisions log."),
        "founder",
    ),
    LineItem(
        "store_subscriptions", A_BILLING,
        "Subscriptions sold inside the iOS and Android apps through store billing (FD-2026-09-11-03): every priced "
        "tier at web parity, RevenueCat as the store-billing layer, one active subscription per account from one "
        "source, the selling source managing it. Slice 1, the entitlement source model, is built: providers apple "
        "and google beside stripe, one store product per priced tier and cycle at web parity, the provider-neutral "
        "row a purchase produces (no raw transaction id), and the one-active-subscription rule answering 409 on "
        "Stripe checkout and the Stripe portal. Slice 2, the RevenueCat webhook receiver, is built: "
        "POST /api/webhook/store-subscriptions verifies the shared secret in constant time, claims each event once "
        "by RevenueCat's event id, maps purchase, renewal, product change, cancellation, refund, billing issue, "
        "pause, expiration, and transfer onto the states the Stripe webhook produces, drops out-of-order events, "
        "records a source conflict instead of displacing an active Stripe subscription, and audits every change. "
        "Slice 3 is built: the dunning clock, the reinstatement fee, the Stripe invoice item, the access restriction, "
        "and the dunning emails never apply to a store row (the store runs its own grace period and reports the "
        "outcome), and the account export and deletion carry subscription history from both sources, redacted. "
        "Slices 4 and 6 are built: inside the shell the membership page sells the priced tiers through "
        "RevenueCat (paywall per tier, restore, Customer Center as the manage action, app user id = EquineSync "
        "user id, the backend confirmed through the webhook), sign-up in the shell hands the chosen tier to it, a "
        "web-bought subscription shows a neutral note in the shell and a store-bought one shows the store note on "
        "the web with no Stripe portal, and the RF16 and store-posture pins now guard the purchase flow's "
        "presence and the absence of any link-out. Slice 5 is built: every admin subscription surface names the "
        "source (roster, detail, dunning, health counts, the legacy billing dashboard, the assist facility view) "
        "and the platform's refund, void, and credit actions refuse a store-bought subscription with 409 "
        "store_managed. Engineering is complete; what remains is the founder's sandbox purchase proof.",
        STATUS_NOT_READY,
        (T("backend/tests/test_store_subscription_source_model.py::test_every_priced_tier_has_one_product_per_cycle_and_contract_and_free_tiers_have_none"),
         T("backend/tests/test_store_subscription_source_model.py::test_a_store_purchase_row_is_provider_neutral_and_never_carries_the_raw_transaction_id"),
         T("backend/tests/test_store_subscription_source_model.py::test_one_active_subscription_per_account_from_one_source"),
         T("backend/tests/test_store_subscription_source_model.py::test_checkout_answers_409_while_a_store_subscription_is_active_and_the_free_path_is_untouched"),
         T("backend/tests/test_store_subscriptions_webhook.py::test_the_authorization_header_is_compared_with_the_configured_secret"),
         T("backend/tests/test_store_subscriptions_webhook.py::test_an_initial_purchase_creates_the_store_row_points_the_barn_and_projects_the_account"),
         T("backend/tests/test_store_subscriptions_webhook.py::test_the_same_event_id_is_processed_once"),
         T("backend/tests/test_store_subscriptions_webhook.py::test_the_lifecycle_maps_onto_the_states_the_stripe_webhook_produces"),
         T("backend/tests/test_store_subscriptions_webhook.py::test_a_store_purchase_over_an_active_stripe_subscription_is_recorded_as_a_source_conflict"),
         M("backend/core/store_subscriptions.py"), M("backend/core/entitlements.py"),
         T("backend/tests/test_store_subscriptions_lifecycle.py::test_the_dunning_engine_never_touches_a_store_subscription"),
         T("backend/tests/test_store_subscriptions_lifecycle.py::test_the_export_carries_both_sources_redacted_and_deletion_marks_the_rows"),
         M("backend/core/store_subscription_events.py"), M("backend/routes/store_subscriptions_webhook.py"),
         M("backend/core/dunning.py"), M("backend/core/account_lifecycle.py"),
         T("backend/tests/test_native_shell_store_posture.py::test_the_shell_sells_through_revenuecat_and_identifies_the_user"),
         T("backend/tests/test_native_shell_store_posture.py::test_the_billing_page_sells_manages_and_restores_in_the_shell_and_keeps_one_source"),
         T("backend/tests/test_native_shell_store_posture.py::test_the_shell_never_links_out_to_web_checkout_and_rf16_guards_it"),
         M("frontend/src/native/storeBilling.js"),
         T("backend/tests/test_store_subscriptions_admin.py::test_the_portal_roster_and_detail_name_the_source_and_leak_no_identifier"),
         T("backend/tests/test_store_subscriptions_admin.py::test_refund_void_and_credit_refuse_a_store_bought_subscription"),
         M("backend/routes/admin_portal/subscriptions.py"), M("backend/routes/admin_billing_actions.py"),
         FD("FD-2026-09-11-03"), FD("FD-2026-09-11-04"), D("docs/SERVICE_PROVIDER_REGISTER.md", "RevenueCat and store rows")),
        ("Founder side (Cowork): Paid Applications Agreement, Google merchant profile, products per tier and period on "
         "both stores, sandbox and license testers, small-business enrolments, RevenueCat project and webhook secret "
         "in the vault, privacy labels and review notes, Terms and Privacy updates.",
         "Founder's sandbox purchase proof on an iPhone and an Android (FD-2026-09-11-04); re-evaluate to gated on "
         "the tests and that proof, launch_ready after the live activation proof at the public release."),
    ),
    LineItem(
        "stripe_live_readiness", A_BILLING,
        "Live Stripe configuration is validated without enabling live money, and the report never carries raw "
        "secrets.",
        STATUS_GATED,
        (T("backend/tests/test_stripe_live_config_readiness.py::test_ready_live_config_passes_without_enabling_live_money"),
         T("backend/tests/test_stripe_live_config_readiness.py::test_rendered_wave_b_report_never_contains_raw_secret_inputs")),
        ("Founder completes cutover plan section 4.2 and 4.3 and runs the live-config readiness script on the "
         "production environment.",),
        "founder",
    ),
    # ---- Provider and Premium ----------------------------------------------------------------
    LineItem(
        "premium_client_notes", A_PROVIDER,
        "Service Provider Premium is structural: only a verified capability is ever granted; client notes are "
        "verified with a route gate, UI gate, audit, and tests.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_service_provider_premium_entitlements.py::test_free_provider_cannot_author_visit_notes_and_the_denial_is_audited"),
         T("backend/tests/test_service_provider_premium_entitlements.py::test_premium_signup_that_never_completed_checkout_is_not_premium"),
         M("backend/core/provider_entitlements.py"), D("docs/SERVICE_PROVIDER_PREMIUM_READINESS.md")),
    ),
    LineItem(
        "premium_advanced_reporting", A_PROVIDER,
        "Provider reports (invoices, visit notes, care, horses and grants) as Excel, PDF, or manifest, gated by the "
        "verified advanced_reporting capability, audited without rows, scoped to the provider's grants.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_service_provider_advanced_reporting.py::test_premium_export_is_scoped_to_the_provider_and_audited_without_rows"),
         T("backend/tests/test_service_provider_advanced_reporting.py::test_notes_care_and_horses_never_exceed_the_grants"),
         T("backend/tests/test_service_provider_advanced_reporting.py::test_free_provider_sees_the_locked_family_list_and_is_refused_on_export"),
         T("backend/tests/test_service_provider_advanced_reporting.py::test_advanced_reporting_is_verified_with_route_ui_and_audit_gates"),
         M("backend/core/provider_reports.py"), M("backend/core/provider_entitlements.py"),
         D("docs/SERVICE_PROVIDER_PREMIUM_READINESS.md"), FD("FD-2026-09-09-14")),
    ),
    LineItem(
        "premium_document_uploads", A_PROVIDER,
        "Provider document uploads through presigned R2 PUTs with signed reads, grant-scoped and audited. The Gate D "
        "bucket proof passed on 19 Sep 2026 against the real bucket (docs/evidence/storage-proof-20260919T112426Z.json) "
        "and document_uploads is in VERIFIED_CAPABILITIES; the application half passed on staging on 20 Sep 2026 "
        "(docs/evidence/storage-app-proof-20260920T032056Z.json: upload intent, PUT, confirm, provider and facility "
        "signed reads with digest match, archive, five audit rows). Owner visibility per FD-28 is not built.",
        STATUS_GATED,
        (T("backend/tests/test_service_provider_document_uploads.py::test_capability_is_locked_for_free_plans_and_refused_for_non_providers"),
         T("backend/tests/test_service_provider_document_uploads.py::test_upload_intent_confirm_read_and_archive_are_grant_scoped_and_audited"),
         T("backend/tests/test_service_provider_document_uploads.py::test_document_uploads_is_verified_with_its_gate_ui_and_proof_recorded"),
         T("backend/tests/test_retention_job.py::test_provider_documents_are_purged_object_first_thirty_days_after_archive"),
         M("backend/routes/provider_documents.py"), M("backend/core/provider_documents.py"), M("backend/storage.py"),
         M("backend/scripts/storage_app_proof.py"),
         D("docs/SERVICE_PROVIDER_PREMIUM_READINESS.md"), D("docs/STORAGE_PROOF_RUNBOOK.md"),
         FD("FD-2026-09-09-20"), FD("FD-2026-09-09-28")),
        ("Promote main to release/production; production already carries the seven STORAGE_* names.",
         "Build owner visibility under FD-28: a horse owner lists and reads the provider documents about their "
         "horse through the owner ledger; test it beside the retention pin."),
    ),
    LineItem(
        "premium_messaging_and_workspace", A_PROVIDER,
        "Provider messaging and premium workspace features.",
        STATUS_DEFERRED,
        (M("backend/core/provider_entitlements.py", "reported as disabled_pending_verification for every plan"),),
        ("Founder defines the workspace feature set.",
         "Provider messaging waits on the RF13 delivery truth, then needs permissions, notification rules, and "
         "safeguarding boundaries verified before its gate, UI, audit, and tests."),
        "founder",
    ),
    LineItem(
        "provider_invoicing_and_connect_ui", A_PROVIDER,
        "Providers issue invoices with the payee choice and see their Connect status, next action and last payout on "
        "the provider, trainer, and barn surfaces; payouts Stripe reports are recorded per account and the platform "
        "admin sees each account's first-payout outcome (FD-2026-09-19-01; sandbox proof complete 20 Sep 2026, "
        "docs/PROVIDER_PAYMENTS_SANDBOX_PROOF_2026-09-20.md).",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_provider_practice_payee.py::test_provider_invoice_page_offers_the_payee_choice_and_shows_billed_by"),
         T("backend/tests/test_provider_kyc_eligibility.py::test_connect_status_panel_reads_the_three_status_routes_and_the_eligibility_view"),
         T("backend/tests/test_provider_payouts.py::test_failed_first_payout_is_the_tripwire_signal_on_connect_status_and_admin"),
         M("backend/core/provider_payouts.py"), D("docs/PROVIDER_PAYMENTS_SANDBOX_PROOF_2026-09-20.md")),
    ),
    # ---- Owner, trainer, and staff surfaces --------------------------------------------------
    LineItem(
        "owner_portal_hardening_rf7", A_SURFACES,
        "Owner and guardian portal reads use the owner-safe horse inventory and the owner-care-ledger request "
        "contract; the RF7 proof reads ready with its deferred policy rows explicit.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf7_owner_client_portal_hardening.py::test_rf7_owner_portal_uses_owner_safe_horse_inventory_for_owner_roles"),
         T("backend/tests/test_rf7_owner_client_portal_hardening.py::test_rf7_owner_and_guardian_service_submission_uses_owner_care_ledger_contract"),
         T("backend/tests/test_rf7_owner_client_portal_hardening.py::test_rf7_report_ready_with_deferred_policy_rows"),
         M("backend/core/rf7_owner_client_portal_hardening.py")),
    ),
    LineItem(
        "trainer_operating_center_rf9", A_SURFACES,
        "Trainer lessons and training records are stable-id scoped to the trainer and the barn; the operating "
        "center projects only trainer-owned context.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf9_trainer_operating_center.py::test_trainer_create_lesson_stamps_current_trainer_id_and_rejects_other_trainer"),
         T("backend/tests/test_rf9_trainer_operating_center.py::test_trainer_operating_center_projects_only_trainer_owned_context"),
         M("backend/core/rf9_trainer_operating_center.py"), D("docs/RF9_TRAINER_OPERATING_CENTER_PLAN.md")),
    ),
    LineItem(
        "trainer_packages_billing_truth", A_SURFACES,
        "Trainer package and lesson billing truth beyond Connect checkout.",
        STATUS_DEFERRED,
        (M("backend/core/rf9_trainer_operating_center.py", "row trainer_packages_billing_deferred"), FD("FD-2026-09-09-26")),
        ("Define package pricing, lesson counting, and settlement rules with the founder.",
         "Build on the provider-payments surface with tests; then the RF9 row closes."),
        "founder",
    ),
    LineItem(
        "staff_workforce_rf8", A_SURFACES,
        "Staff directory, forms, self-service, and payroll are id-based; legacy name-only rows are backfilled by "
        "the launch migrations; the RF8 proof reads ready with its deferred migration rows explicit.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf8_staff_workforce_model.py::test_rf8_self_service_and_payroll_stay_id_based"),
         T("backend/tests/test_rf8_staff_workforce_model.py::test_rf8_frontend_staff_forms_submit_stable_user_ids"),
         T("backend/tests/test_rf8_staff_workforce_model.py::test_rf8_report_ready_with_deferred_migration_rows"),
         T("backend/tests/test_launch_migrations.py::test_staff_identity_backfill_resolves_unique_names_and_lists_the_rest"),
         M("backend/core/rf8_staff_workforce_model.py"), D("docs/RF8_STAFF_WORKFORCE_MODEL_PLAN.md")),
    ),
    LineItem(
        "canonical_systems_rf6", A_SURFACES,
        "Task Engine, Inventory, and Owner Updates are canonical; the superseded feature modules migrate into them "
        "idempotently.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf6_canonical_systems_consolidation.py::test_rf6_task_engine_is_canonical_over_staff_tasks"),
         T("backend/tests/test_launch_migrations.py::test_staff_tasks_migrate_to_task_engine_once_and_archive_the_legacy_row"),
         T("backend/tests/test_launch_migrations.py::test_owner_media_updates_migrate_when_the_horse_resolves_uniquely"),
         M("backend/core/rf6_canonical_systems_consolidation.py"), D("docs/RF6_CANONICAL_SYSTEMS_CONSOLIDATION.md")),
    ),
    LineItem(
        "horse_ledger_and_transfers", A_SURFACES,
        "The horse care ledger, task engine completion, and owner-approved horse transfers.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_task_engine.py::test_complete_idempotent"),
         T("backend/tests/test_horse_transfers.py::test_barn_manager_cannot_start_transfer_without_owner_approval"),
         T("backend/tests/test_horse_ledger_1k.py::test_owner_frontend_surface_still_avoids_private_ledger_terms")),
    ),
    LineItem(
        "community_help", A_SURFACES,
        "Community help with the three switches, routine-husbandry eligibility, reviewer approval, and alerts; the "
        "24-hour escalation loop is staged automation.",
        STATUS_GATED,
        (T("backend/tests/test_community_help.py::test_nothing_is_visible_until_a_program_switch_and_the_member_opt_in_are_both_on"),
         T("backend/tests/test_community_help.py::test_only_routine_husbandry_is_community_eligible"),
         M("backend/core/rf11_property_location_map_community_help.py"), D("docs/COMMUNITY_HELP.md")),
        ("Staff run the manual escalation pass during the launch window.",
         "Founder unsets DISABLE_COMMUNITY_HELP_ESCALATION after two weeks of clean evidence."),
        "founder",
    ),
    LineItem(
        "onboarding_import_rf3", A_SURFACES,
        "CSV import is review-first and non-mutating until the review marker; deferred import kinds are explicit.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf3_onboarding_import_setup.py::test_rf3_csv_commit_requires_review_marker_before_mutation"),
         T("backend/tests/test_rf3_onboarding_import_setup.py::test_rf3_deferred_import_kinds_are_explicit_not_fake_live"),
         M("backend/core/rf3_onboarding_import_setup_proof.py")),
    ),
    LineItem(
        "role_intake_and_first_login_journeys", A_SURFACES,
        "Every role's intake shell, first-login routing, role-gated dashboard and legacy routes, and the "
        "launch-trust journey evidence, pinned at source; live role sessions are captured by the staging "
        "rehearsal and the pilot.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_build_next_13g_trainer_intake_shell.py::test_role_landing_routes_trainer_to_intake_home_without_breaking_manager"),
         T("backend/tests/test_build_next_13g_trainer_intake_shell.py::test_tp1_tp2_trainer_review_posture_and_operating_summary_are_truthful"),
         T("backend/tests/test_build_next_17a_launch_trust_route_taxonomy.py::test_dashboard_shells_are_wrappers_not_new_workflow_engines"),
         T("backend/tests/test_build_next_17c_role_journey_launch_trust_evidence.py::test_locked_dashboard_routes_remain_role_gated"),
         T("backend/tests/test_build_next_17c_role_journey_launch_trust_evidence.py::test_bn17c_report_records_known_direct_route_and_copy_followups"),
         T("backend/tests/test_build_next_17d_role_journey_cleanup.py::test_bn17d_direct_legacy_product_routes_are_role_gated"),
         T("backend/tests/test_rf17_feature_shell_ux_truth.py::test_rf17_report_is_ready_without_blockers"),
         M("backend/core/rf17_feature_shell_ux_truth.py"),
         D("docs/role-intake/build_next_17c_role_journey_launch_trust_evidence.md"),
         D("docs/GATE_2_TRAINER_PROVIDER_PROMISE_PLAN.md")),
    ),
    # ---- Messaging, notifications, and safeguarding -----------------------------------------
    LineItem(
        "minor_safeguarding_and_messaging_rules", A_MESSAGING,
        "Unknown age fails closed; guardian-only under 13, guardian-copy for 13 to 17, applied on messages and "
        "group audiences and recorded on the row.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_cgp006_iwp0002_guardian_minor_safeguarding.py::test_gms_t_001_unknown_age_fails_closed_for_guarded_action"),
         T("backend/tests/test_minor_messaging_rules.py::test_rule_table_is_guardian_only_under_13_guardian_copy_13_to_17_and_fails_closed"),
         T("backend/tests/test_minor_messaging_rules.py::test_recipient_list_rules_for_group_messaging_audiences"),
         M("backend/core/minor_communication.py"), D("docs/MINOR_MESSAGING_RULES.md"), FD("FD-2026-09-09-16")),
    ),
    LineItem(
        "group_messaging_held_state", A_MESSAGING,
        "Group messaging records are logged locally and held; nothing claims external delivery.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf13_messaging_notifications_delivery_truth.py::test_group_message_custom_recipients_are_normalized_and_push_preview_only"),
         M("backend/core/rf13_messaging_notifications_delivery_truth.py")),
    ),
    LineItem(
        "sms_a2p", A_MESSAGING,
        "SMS consent, STOP and HELP handling by phone hash; sending is off until A2P approval.",
        STATUS_GATED,
        (T("backend/tests/test_sms_notifications.py::test_twilio_stop_keyword_opts_out_by_phone_hash_without_raw_event_storage"),
         T("backend/tests/test_sms_notifications.py::test_twilio_help_keyword_returns_branded_help_message"),
         FD("FD-2026-09-09-18")),
        ("Founder obtains A2P approval and records the STOP and HELP proof.",
         "Set TWILIO_SMS_ENABLED=true and record the activation."),
        "founder",
    ),
    LineItem(
        "push_notifications", A_MESSAGING,
        "The Capacitor shell registers Firebase Cloud Messaging tokens on both platforms (provider fcm) beside the "
        "retired Expo harness's tokens; tokens are hashed and never echoed; the founder's push proof dispatches by "
        "provider through the FCM HTTP v1 transport with safe diagnostics only; delivery beyond the proof stays "
        "gated until the founder runs the proof on a device and enables push.",
        STATUS_GATED,
        (T("backend/tests/test_fcm_push_notifications.py::test_registration_stores_the_fcm_token_under_its_own_key_and_echoes_only_the_hash"),
         T("backend/tests/test_fcm_push_notifications.py::test_the_token_model_accepts_fcm_tokens_and_keeps_the_expo_contract"),
         T("backend/tests/test_fcm_push_notifications.py::test_the_proof_route_dispatches_fcm_tokens_through_the_transport_and_records_no_token"),
         T("backend/tests/test_native_shell_store_posture.py::test_push_registration_uses_firebase_messaging_and_the_fcm_provider"),
         T("backend/tests/test_expo_push_notifications.py::test_expo_push_token_accepts_expo_token_and_redacts_hash"),
         M("backend/core/fcm_push.py"), FD("FD-2026-09-11-02")),
        ("Founder places the Firebase files and the FCM service account (mobile build runbook section 9).",
         "Native shell reaches TestFlight and Play internal testing (native_shell_rf16); the founder runs the push "
         "proof on an iPhone and an Android and enables push."),
        "founder",
    ),
    LineItem(
        "external_email_automation", A_MESSAGING,
        "Owner digests, weekly recaps, nudges, and subscription emails are built; the loops are staged automation, "
        "off at cutover.",
        STATUS_GATED,
        (T("backend/tests/test_notification_dispatcher_crash_survival.py::test_start_dispatcher_survives_ensure_indexes_failure_and_enters_loop"),
         D("docs/V5_PRODUCTION_CUTOVER_PLAN.md", "section 4.5 staged automation table")),
        ("Founder enables each DISABLE_* loop after two weeks of clean evidence, one at a time, recording each.",),
        "founder",
    ),
    # ---- Documents, storage, and retention ---------------------------------------------------
    LineItem(
        "service_register_and_retention_policy", A_DOCS,
        "Every approved service provider, the decided retention table, and the archival and deletion SLAs are "
        "recorded; Supabase approved but unused.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_service_register_and_stead.py::test_register_records_r2_atlas_and_supabase_as_approved_but_unused"),
         T("backend/tests/test_service_register_and_stead.py::test_register_carries_the_decided_retention_table_and_slas"),
         D("docs/SERVICE_PROVIDER_REGISTER.md"), FD("FD-2026-09-09-20")),
    ),
    LineItem(
        "retention_and_deletion_job", A_DOCS,
        "The four retention windows run as a bounded, audited job with legal holds; dry run by default, the "
        "loop on in dry run at cutover.",
        STATUS_GATED,
        (T("backend/tests/test_retention_job.py::test_dry_run_reports_every_window_and_removes_nothing"),
         T("backend/tests/test_retention_job.py::test_apply_removes_expired_rows_objects_first_and_audits_ids_not_content"),
         T("backend/tests/test_retention_job.py::test_legal_hold_blocks_every_pass_by_record_user_or_barn_and_lifts_only_once"),
         T("backend/tests/test_retention_job.py::test_provider_documents_are_purged_object_first_thirty_days_after_archive"),
         M("backend/core/retention.py"), D("docs/DATA_RETENTION_JOB.md")),
        ("Review the dry-run records from the rehearsal and the first weeks of production.",
         "Founder sets RETENTION_JOB_APPLY=true and records the activation."),
        "founder",
    ),
    LineItem(
        "native_report_exports", A_DOCS,
        "The six report families and the custom builder download as native Excel and PDF files beside the "
        "manifests, barn-scoped, without archived rows, behind the facility gate.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_report_exports.py::test_family_export_downloads_a_real_xlsx_scoped_to_the_barn_without_archived_rows"),
         T("backend/tests/test_report_exports.py::test_family_export_pdf_and_manifest_carry_the_same_rows"),
         T("backend/tests/test_report_exports.py::test_custom_builder_selection_downloads_as_a_real_file"),
         T("backend/tests/test_report_exports.py::test_server_registers_the_router_behind_the_facility_gate_and_the_manifest_endpoint_stays"),
         M("backend/core/report_exports.py"), M("backend/core/rf12_billing_payments_exports_financial_truth.py"),
         D("docs/REPORT_EXPORTS.md"), FD("FD-2026-09-09-14")),
    ),
    LineItem(
        "object_storage_r2", A_DOCS,
        "Cloudflare R2 through the S3-compatible provider. Proved on 19 Sep 2026 against the bucket the service is "
        "configured for: presigned PUT 200, signed read 200 with the digest matching, the unsigned public URL 403 "
        "(documents are read through signed URLs only), the object 404 after delete; no credential or signed URL "
        "recorded (docs/evidence/storage-proof-20260919T112426Z.json).",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf14_documents_signatures_storage_consolidation.py::test_document_scan_prepare_upload_is_upload_intent_only"),
         T("backend/tests/test_service_provider_document_uploads.py::test_document_uploads_is_verified_with_its_gate_ui_and_proof_recorded"),
         M("backend/core/rf14_documents_signatures_storage_consolidation.py"), M("backend/storage.py"),
         M("backend/scripts/storage_proof.py"), D("docs/STORAGE_PROOF_RUNBOOK.md")),
        (),
        "founder",
    ),
    LineItem(
        "docusign_legal_signatures", A_DOCS,
        "DocuSign envelope creation and webhook status sync are built, disabled by default, and fail closed.",
        STATUS_GATED,
        (T("backend/tests/test_build_next_6f_docusign_webhook_status_sync.py::test_bn6f_webhook_processing_disabled_by_default"),
         T("backend/tests/test_build_next_6f_docusign_webhook_status_sync.py::test_bn6f_webhook_requires_secret_even_when_enabled"),
         T("backend/tests/test_build_next_6e_docusign_sandbox_envelope.py::test_bn6e_sandbox_envelope_creation_is_disabled_by_default"),
         FD("FD-2026-09-09-21")),
        ("Founder closes the DocuSign production gate: production credentials, legal approval, signer policy, and "
         "native or web posture verified.",),
        "founder",
    ),
    LineItem(
        "predecessor_component_supersession_fd04", A_DOCS,
        "No component of the V0.3.1 predecessor exists in the repository (its decision note is the only mention); "
        "supersession by the V5 implementation record is in effect until a byte-exact accession record is committed.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_service_register_and_stead.py::test_stead_note_records_supersession_until_an_accession_exists"),
         D("docs/STEAD_DECISION_NOTE.md"), FD("FD-2026-09-09-04")),
    ),
    LineItem(
        "ai_draft_only", A_DOCS,
        "AI extraction produces drafts only, under a daily budget, and review never saves a record by itself.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_ai_draft_pipeline.py::test_inline_text_job_is_draft_only_and_review_does_not_save_records"),
         T("backend/tests/test_ai_draft_pipeline.py::test_ai_daily_budget_blocks_second_job_before_extraction")),
    ),
    # ---- Field, mobile, and offline ----------------------------------------------------------
    LineItem(
        "offline_narrow_core_rf15", A_FIELD,
        "Narrow field core: sensitive and provider workflows stay online-only; the registry classifies every "
        "workflow.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_rf15_offline_lock_screen_field_reliability.py::test_rf15_registry_classifies_every_workflow_with_allowed_capability"),
         T("backend/tests/test_rf15_offline_lock_screen_field_reliability.py::test_rf15_sensitive_and_provider_workflows_stay_online_only"),
         M("backend/core/rf15_offline_lock_screen_field_reliability.py"), D("docs/OFFLINE_SECURITY_MODEL.md"),
         FD("FD-2026-09-09-22")),
    ),
    LineItem(
        "native_shell_rf16", A_FIELD,
        "Capacitor shell with the decided identity, TestFlight first, Play internal testing after. The shell "
        "source evidence and every RF16 build row (web bundle, iOS simulator, Android debug) are measured green "
        "by the manual native-builds workflow on a hosted macOS runner (run 34659097047, Node 22, JDK 21) and the "
        "report is committed under docs/mobile; what remains is the founder's: the device proofs on the Mac, "
        "the TestFlight build, and Play internal testing.",
        STATUS_GATED,
        (T("backend/tests/test_rf16_pwa_native_app_store_readiness.py::test_rf16_source_shell_evidence_is_present"),
         T("backend/tests/test_rf16_pwa_native_app_store_readiness.py::test_rf16_records_local_native_toolchain_blockers_without_source_blockers"),
         T("backend/tests/test_rf16_pwa_native_app_store_readiness.py::test_rf16_script_writes_report"),
         T("backend/tests/test_native_shell_store_posture.py::test_the_billing_page_sells_manages_and_restores_in_the_shell_and_keeps_one_source"),
         T("backend/tests/test_native_shell_store_posture.py::test_the_shell_reports_web_errors_through_the_capacitor_sdk_and_leaves_native_reporting_off"),
         M("backend/core/rf16_pwa_native_app_store_readiness.py"), D("docs/MOBILE_BUILD_RUNBOOK.md"),
         D("docs/mobile/rf16_pwa_native_app_store_readiness_report.md",
           "native-builds run 34659097047 on a2e88f8: overall ready, every source and build row ready, no issues"),
         FD("FD-2026-09-09-23"), FD("FD-2026-09-11-02")),
        ("Mac session: place the Firebase files, enable the Xcode push capability, run the shell on an iPhone and "
         "an Android, and record the push and Sentry proofs (runbook sections 6 and 9).",
         "Founder builds and submits the TestFlight build, then Play internal testing (runbook sections 7 and 8).",
         "Re-evaluate with the RF16 tests, the committed report, and the store evidence as proof."),
        "founder",
    ),
    LineItem(
        "mobile_screenshot_evidence", A_FIELD,
        "Mobile readiness matrix for the launch mobile surfaces, pinned at source; the six 390x844 HorseOps "
        "screenshots (Build-Next-2B) were captured on 12 Sep 2026 from the V5 build with seeded test accounts and "
        "are committed under docs/mobile/horseops_1j_screenshots/.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_build_next_2_mobile_readiness.py::test_build_next_2_reuses_locked_horseops_mobile_evidence"),
         T("backend/tests/test_build_next_2_mobile_readiness.py::test_build_next_2a_matrix_covers_launch_mobile_surfaces_and_2b_gate"),
         T("backend/tests/test_build_next_2_mobile_readiness.py::test_mobile_readiness_page_is_field_only_and_mobile_routed"),
         T("backend/tests/test_build_next_2_mobile_readiness.py::test_build_next_2_scope_does_not_expand_runtime_features"),
         T("backend/tests/test_horse_ledger_1j.py::test_horseops_1j_screenshots_exist_as_mobile_jpegs"),
         D("docs/mobile/build_next_2_mobile_readiness_matrix.md"),
         D("docs/mobile/PHASE_HORSEOPS_1J_README.md", "capture record, accounts used, and the two layout findings ticketed")),
    ),
    # ---- Platform administration, audit, and security ---------------------------------------
    LineItem(
        "platform_roles_and_admin_portal", A_ADMIN,
        "Platform roles are separate from the barn admin role; every portal endpoint requires one; mutations write "
        "audit entries with before and after.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_admin_portal_admin1.py::test_role_admin_barn_admin_does_not_inherit_platform_access"),
         T("backend/tests/test_admin_portal_admin1.py::test_portal_me_allows_each_platform_role"),
         T("backend/tests/test_admin_portal_admin3.py::test_each_mutation_writes_audit_log_with_before_after"),
         M("backend/core/permissions.py")),
    ),
    LineItem(
        "equinesync_admin_console_fd31", A_ADMIN,
        "EquineSync employees reach any account, any horse, and any facility through reason-required, audited, "
        "read-only assist views inside the admin portal; a feature usability report covers every module; "
        "\"Admin\" means an EquineSync employee and \"Barn Admin\" a client facility administrator, on both sides.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_equinesync_admin_console.py::"
           "test_assist_reads_need_a_platform_role_and_a_reason_and_are_audited"),
         T("backend/tests/test_equinesync_admin_console.py::"
           "test_assist_reaches_any_account_any_horse_and_any_facility_across_barns"),
         T("backend/tests/test_equinesync_admin_console.py::test_assist_strips_secrets_and_flags_minor_data"),
         T("backend/tests/test_equinesync_admin_console.py::"
           "test_feature_usability_reports_function_activity_failures_and_support"),
         T("backend/tests/test_equinesync_admin_console.py::test_admin_and_barn_admin_are_named_distinctly"),
         M("backend/core/platform_assist.py"), M("backend/routes/admin_portal/assist.py"),
         D("docs/EQUINESYNC_ADMIN.md"), FD("FD-2026-09-09-31")),
    ),
    LineItem(
        "audit_trail", A_ADMIN,
        "Security-relevant actions write the audit log; passwords and secrets never appear in it.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_admin_portal_admin1.py::test_portal_me_emits_audit_log"),
         T("backend/tests/test_admin_8_seed_scripts.py::test_no_password_value_in_audit_log"),
         M("backend/core/audit.py")),
    ),
    LineItem(
        "health_and_readiness_probes", A_ADMIN,
        "Liveness never touches the database; readiness degrades on a failed index block and exposes only "
        "booleans.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_health_10b.py::test_liveness_never_touches_db_and_is_200"),
         T("backend/tests/test_health_10b.py::test_readiness_degrades_gracefully_with_additive_fields"),
         M("backend/core/runtime_state.py")),
    ),
    LineItem(
        "secrets_and_vault_policy", A_ADMIN,
        "No secret is committed; production refuses weak secrets; readiness reports never carry raw secrets.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_config.py::test_resolve_rejects_insecure_secret_in_production"),
         T("backend/tests/test_stripe_live_config_readiness.py::test_rendered_wave_b_report_never_contains_raw_secret_inputs"),
         D("docs/PHASE_15A_ENV_PLACEHOLDERS.md")),
    ),
    # ---- Launch operations and evidence ------------------------------------------------------
    LineItem(
        "ci_known_failure_gate", A_LAUNCH,
        "CI fails on any new failing node against the reviewed baseline; live tests are classified explicitly; "
        "the test database is isolated.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_ci_marker_classification.py::test_live_allowlist_covers_every_audited_network_candidate"),
         T("backend/tests/test_ci_database_isolation.py::test_application_database_handle_matches_configured_db_name"),
         M("backend/tests/ci_known_failure_gate.py"), D("docs/KNOWN_FAILURE_BASELINE_GATE_MAP.md")),
    ),
    LineItem(
        "launch_migrations_and_backfills", A_LAUNCH,
        "Six idempotent, additive migration categories with a dry-run runner and production sizing.",
        STATUS_GATED,
        (T("backend/tests/test_launch_migrations.py::test_runner_orders_identity_before_tasks_and_reports_the_payroll_signal"),
         T("backend/tests/test_launch_migrations.py::test_supply_inventory_migrates_to_inventory_with_canonical_categories"),
         M("backend/core/launch_migrations.py"), D("docs/LAUNCH_MIGRATIONS.md"), FD("FD-2026-09-09-02")),
        ("Dry run against the restored copy in the rehearsal and save the report.",
         "Apply at cutover and record the applied report."),
        "founder",
    ),
    LineItem(
        "staging_rehearsal", A_LAUNCH,
        "The production-shaped rehearsal against a restored copy of production data, with the evidence record; "
        "the prerequisite of the closed production pilot (FD-2026-09-11-01).",
        STATUS_NOT_READY,
        (D("docs/STAGING_REHEARSAL_RUNBOOK.md"), D("docs/V5_PRODUCTION_CUTOVER_PLAN.md", "section 3"),
         M("backend/core/rehearsal_evidence.py"), FD("FD-2026-09-09-01"), FD("FD-2026-09-11-01")),
        ("Founder completes the runbook's F1 to F5: Atlas restore into the Financial Assurance project, the "
         "scoped database user, the staging environment, the release deploy, the pilot roster.",
         "Engineering runs E1 to E8 and closes the evidence record.",
         "Re-evaluate with the closed record as proof."),
        "founder",
    ),
    LineItem(
        "uat_evidence_rf18_rf19", A_LAUNCH,
        "RF18 and RF19 evidence rows, re-scoped by FD-2026-09-11-01 from scripted UAT to pilot evidence: the "
        "rehearsal captures the four FD-33 trainer scenarios, the closed production pilot supplies the rest, and "
        "the founder accepts, fails, defers, or reruns each row at the close-of-pilot review.",
        STATUS_NOT_READY,
        (M("backend/core/rf18_qa_uat_public_launch_readiness.py"), M("backend/core/rf19_staging_uat_evidence_capture.py"),
         FD("FD-2026-09-11-01")),
        ("Close the RF18 and RF19 known-failure baseline nodes.",
         "Capture evidence per row during the rehearsal (the four FD-33 trainer scenarios) and the pilot.",
         "Founder accepts, fails, defers, or reruns each row at the close-of-pilot review (the one proof row open "
         "by design).",
         "Re-evaluate with the RF18 and RF19 tests and the accepted rows as proof."),
        "founder",
    ),
    LineItem(
        "closed_production_pilot", A_LAUNCH,
        "Launch proceeds as a closed production pilot (FD-2026-09-11-01): invited facilities and users on "
        "production data, web Stripe billing live with each live surface enabled one at a time with the founder's "
        "proof, store subscriptions in sandbox until the public release (FD-2026-09-11-04), native apps through "
        "TestFlight and Google Play internal testing, two to three "
        "weeks, a close-of-pilot review, then the hard launch (public store release and open sign-up). The pilot "
        "documents carry the posture; the rehearsal is its prerequisite.",
        STATUS_GATED,
        (D("docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md"), D("docs/PILOT_SUPPORT_RUNBOOK.md"),
         D("docs/V5_PRODUCTION_CUTOVER_PLAN.md", "section 2 and 4.5"),
         T("backend/tests/test_gate7_pilot_evidence_privacy_protocol.py::test_protocol_preserves_retained_activation_stop_rules"),
         T("backend/tests/test_gate7_pilot_support_runbook.py::test_gate7_pilot_support_runbook_carries_activation_stop_rules"),
         FD("FD-2026-09-11-01"), FD("FD-2026-09-11-04")),
        ("Staging rehearsal passes (staging_rehearsal) and production prerequisites are in place "
         "(production_cutover_prerequisites).",
         "Founder names the pilot cohort and the Cowork workstreams deliver the store readiness, legal review, "
         "and invitations (the founder's Cowork launch directive, kept outside this repository).",
         "Native builds reach TestFlight and Play internal testing (native_shell_rf16).",
         "Founder enables each live billing surface with its proof; the pilot runs two to three weeks.",
         "Close-of-pilot review: usage, defects, support load; findings fixed; RF18 and RF19 rows accepted; "
         "then the hard launch."),
        "founder",
    ),
    LineItem(
        "production_cutover_prerequisites", A_LAUNCH,
        "GitHub production secrets, live Stripe configuration, the production environment set, and the Render "
        "service, per the cutover plan.",
        STATUS_GATED,
        (D("docs/V5_PRODUCTION_CUTOVER_PLAN.md", "section 4"),),
        ("Founder completes cutover plan sections 4.1 to 4.4.",
         "Set the DISABLE_* variables explicitly on the production service per section 4.5."),
        "founder",
    ),
    LineItem(
        "proof_rows_and_decisions_log", A_LAUNCH,
        "Every proof-module founder-decision row is decided or carries the reason it stays open (RF19 acceptance, "
        "now at the close-of-pilot review), and the decisions log matches the modules, including the 11 Sep "
        "decisions FD-2026-09-11-01 and FD-2026-09-11-02.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_proof_rows_closed_2026_09_09.py::test_seven_rows_are_decided_and_cite_their_fd_ids"),
         T("backend/tests/test_proof_rows_closed_2026_09_09.py::test_rf19_acceptance_stays_open_until_the_rehearsal_captures_evidence"),
         T("backend/tests/test_proof_rows_closed_2026_09_09.py::test_no_other_founder_review_rows_remain_in_the_seven_modules"),
         T("backend/tests/test_proof_rows_closed_2026_09_09.py::test_decisions_doc_records_the_closures_and_the_open_row"),
         D("docs/FOUNDER_DECISIONS_2026-09-09.md"), FD("FD-2026-09-11-01"), FD("FD-2026-09-11-02")),
        (),
    ),
    LineItem(
        "pilot_evidence_privacy_protocol", A_LAUNCH,
        "The pilot evidence privacy protocol (docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md) carries its fifteen operator "
        "sections, the front-loaded Gate 7 privacy decisions, the pilot conditions FD-2026-09-11-01 lifted (production "
        "deployment, live Checkout, live collection, the Customer Portal) and the retained activation stop rules, and "
        "no secret shapes.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_gate7_pilot_evidence_privacy_protocol.py::test_pilot_evidence_privacy_protocol_exists"),
         T("backend/tests/test_gate7_pilot_evidence_privacy_protocol.py::test_protocol_carries_required_operator_sections"),
         T("backend/tests/test_gate7_pilot_evidence_privacy_protocol.py::test_protocol_front_loads_gate7_privacy_decisions"),
         T("backend/tests/test_gate7_pilot_evidence_privacy_protocol.py::test_protocol_preserves_retained_activation_stop_rules"),
         T("backend/tests/test_gate7_pilot_evidence_privacy_protocol.py::test_protocol_does_not_contain_secret_shapes"),
         D("docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md")),
        (),
    ),
    LineItem(
        "pilot_support_runbook", A_LAUNCH,
        "The pilot support runbook (docs/PILOT_SUPPORT_RUNBOOK.md) names the owner and the platform roles that may "
        "own tickets, the /support and /admin/portal/support channels, the urgent/high/medium/low ladder with the "
        "safer-severity rule, the status transitions, the evidence limits, the activation stop rules, and the "
        "suspension and rollback steps.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_gate7_pilot_support_runbook.py::test_gate7_pilot_support_runbook_exists_and_names_owner_and_channels"),
         T("backend/tests/test_gate7_pilot_support_runbook.py::test_gate7_pilot_support_runbook_defines_severity_escalation_and_triage"),
         T("backend/tests/test_gate7_pilot_support_runbook.py::test_gate7_pilot_support_runbook_covers_privacy_evidence_and_audit_limits"),
         T("backend/tests/test_gate7_pilot_support_runbook.py::test_gate7_pilot_support_runbook_carries_activation_stop_rules"),
         T("backend/tests/test_gate7_pilot_support_runbook.py::test_gate7_pilot_support_runbook_covers_suspension_and_rollback"),
         D("docs/PILOT_SUPPORT_RUNBOOK.md")),
        (),
    ),
    LineItem(
        "readiness_rubric_supersedes_rf4", A_LAUNCH,
        "This rubric is the readiness truth: every launch-ready claim cites an existing, non-baseline test; every "
        "gap carries an outline; RF4 is its predecessor.",
        STATUS_LAUNCH_READY,
        (T("backend/tests/test_readiness_rubric.py::test_rubric_has_no_findings_against_the_working_tree"),
         T("backend/tests/test_readiness_rubric.py::test_rubric_covers_every_area_and_every_rf_module"),
         T("backend/tests/test_rf4_feature_completion_certification.py::test_rf4_classifies_every_feature_module_key",
           "RF4's classifications remain the feature inventory the rubric inherits"),
         M("backend/core/rf4_feature_completion_certification.py", "predecessor"),
         D("docs/READINESS_EVALUATION_RUBRIC.md"), FD(DECISION)),
    ),
)


# --- evaluation ------------------------------------------------------------------------------

_TEST_REF = re.compile(r"^(backend/tests/test_[A-Za-z0-9_]+\.py)::(test_[A-Za-z0-9_]+)$")


def load_baseline_nodes(root: Path = ROOT) -> set:
    path = root / BASELINE_PATH
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return {row.get("nodeid") for row in data.get("known_failure_or_error_nodes", []) if row.get("nodeid")}


def _test_exists(root: Path, reference: str) -> bool:
    match = _TEST_REF.match(reference)
    if not match:
        return False
    path = root / match.group(1)
    if not path.exists():
        return False
    return re.search(rf"^def {re.escape(match.group(2))}\(", path.read_text(encoding="utf-8"), re.M) is not None


def _decision_exists(root: Path, reference: str) -> bool:
    doc = root / "docs" / "FOUNDER_DECISIONS_2026-09-09.md"
    return doc.exists() and reference in doc.read_text(encoding="utf-8")


def evaluate(root: Path = ROOT, items: Sequence[LineItem] = LINE_ITEMS) -> Dict[str, Any]:
    """Apply the rubric rules to ``items`` against the tree at ``root``.
    Returns findings (rule violations), per-item results, counts, and the
    overall verdict."""
    baseline = load_baseline_nodes(root)
    findings: List[Dict[str, str]] = []
    results: List[Dict[str, Any]] = []
    seen_keys: set = set()

    def finding(item: LineItem, rule: str, detail: str) -> None:
        findings.append({"item": item.key, "rule": rule, "detail": detail})

    for item in items:
        if item.key in seen_keys:
            finding(item, "unique_key", "duplicate line item key")
        seen_keys.add(item.key)
        if item.area not in AREAS:
            finding(item, "known_area", f"unknown area {item.area!r}")
        if item.status not in STATUSES:
            finding(item, "known_status", f"unknown status {item.status!r}")
        resolved: List[Dict[str, Any]] = []
        test_proofs = 0
        for proof in item.proofs:
            if proof.kind == KIND_TEST:
                ok = _test_exists(root, proof.reference)
                in_baseline = proof.reference in baseline
                test_proofs += 1
                if not ok:
                    finding(item, "test_exists", f"test not found: {proof.reference}")
                if in_baseline and item.status == STATUS_LAUNCH_READY:
                    finding(item, "test_not_in_baseline", f"launch_ready cites a known-failing node: {proof.reference}")
                resolved.append({"kind": proof.kind, "reference": proof.reference, "note": proof.note,
                                 "resolves": ok, "known_failing": in_baseline})
            elif proof.kind in (KIND_DOC, KIND_MODULE):
                ok = (root / proof.reference).exists()
                if not ok:
                    finding(item, "path_exists", f"{proof.kind} not found: {proof.reference}")
                resolved.append({"kind": proof.kind, "reference": proof.reference, "note": proof.note, "resolves": ok})
            elif proof.kind == KIND_DECISION:
                ok = _decision_exists(root, proof.reference)
                if not ok:
                    finding(item, "decision_recorded", f"decision not in the log: {proof.reference}")
                resolved.append({"kind": proof.kind, "reference": proof.reference, "note": proof.note, "resolves": ok})
            else:
                finding(item, "known_kind", f"unknown proof kind {proof.kind!r}")
        if item.status == STATUS_LAUNCH_READY:
            if test_proofs == 0:
                finding(item, "ready_needs_test", "launch_ready without a test proof")
            if item.outline:
                finding(item, "ready_has_no_outline", "launch_ready items carry no outline; drop it or change the status")
        else:
            if not item.outline:
                finding(item, "gap_needs_outline", f"{item.status} without an outline of what reaches launch-ready")
            if any(not step.strip() for step in item.outline):
                finding(item, "outline_steps_nonempty", "an outline step is blank")
        results.append({
            "key": item.key, "area": item.area, "claim": item.claim, "status": item.status,
            "owner": item.owner, "proofs": resolved, "outline": list(item.outline),
        })

    covered_areas = {item.area for item in items}
    for area in AREAS:
        if area not in covered_areas:
            findings.append({"item": "(rubric)", "rule": "area_covered", "detail": f"no line item in area {area!r}"})
    referenced_modules = {p.reference for item in items for p in item.proofs if p.kind == KIND_MODULE}
    for module in RF_MODULES:
        if module not in referenced_modules:
            findings.append({"item": "(rubric)", "rule": "rf_module_referenced",
                             "detail": f"RF proof module not referenced: {module}"})

    counts = {status: sum(1 for r in results if r["status"] == status) for status in STATUSES}
    return {
        "rubric_version": RUBRIC_VERSION,
        "decision": DECISION,
        "supersedes": SUPERSEDES,
        "rubric_valid": not findings,
        "launch_ready": not findings and counts[STATUS_NOT_READY] == 0 and counts[STATUS_GATED] == 0,
        "counts": counts,
        "item_count": len(results),
        "findings": findings,
        "items": results,
        "areas": list(AREAS),
    }


# --- rendering -------------------------------------------------------------------------------

_STATUS_LABEL = {
    STATUS_LAUNCH_READY: "Launch ready",
    STATUS_GATED: "Gated",
    STATUS_NOT_READY: "Not ready",
    STATUS_DEFERRED: "Deferred",
}


def _proof_cell(proofs: Iterable[Dict[str, Any]]) -> str:
    parts = []
    for p in proofs:
        ref = p["reference"]
        if p["kind"] == KIND_TEST:
            text = f"`{ref}`"
            if p.get("known_failing"):
                text += " (known failing)"
        elif p["kind"] == KIND_DECISION:
            text = ref
        else:
            text = f"`{ref}`"
        if p.get("note"):
            text += f" ({p['note']})"
        parts.append(text)
    return "<br>".join(parts) if parts else "none"


def render_markdown(report: Dict[str, Any]) -> str:
    counts = report["counts"]
    lines: List[str] = [
        "# Readiness evaluation report",
        "",
        f"Rubric version {report['rubric_version']} ({report['decision']}). Supersedes {report['supersedes']}. "
        "Generated by `backend/scripts/build_readiness_evaluation.py`; the rules and line items are "
        "`backend/core/readiness_rubric.py` and the guide is `docs/READINESS_EVALUATION_RUBRIC.md`.",
        "",
        f"Rubric valid: **{'yes' if report['rubric_valid'] else 'NO'}** (every launch-ready claim cites an existing, "
        "non-baseline test; every gap carries an outline).  ",
        f"Launch ready overall: **{'yes' if report['launch_ready'] else 'not yet'}**.",
        "",
        "| Status | Items |",
        "| --- | --- |",
    ]
    for status in STATUSES:
        lines.append(f"| {_STATUS_LABEL[status]} | {counts[status]} |")
    lines.append(f"| Total | {report['item_count']} |")
    lines.append("")
    if report["findings"]:
        lines += ["## Findings (rule violations)", ""]
        for f in report["findings"]:
            lines.append(f"- `{f['item']}` {f['rule']}: {f['detail']}")
        lines.append("")
    for area in report["areas"]:
        rows = [r for r in report["items"] if r["area"] == area]
        lines += [f"## {area}", "", "| Item | Status | Claim | Proof | Owner |", "| --- | --- | --- | --- | --- |"]
        for r in rows:
            lines.append(f"| `{r['key']}` | {_STATUS_LABEL[r['status']]} | {r['claim']} | {_proof_cell(r['proofs'])} "
                         f"| {r['owner']} |")
        lines.append("")
    lines += ["## What reaches launch-ready", "",
              "Every item that is not launch ready, with its outline. Gated items are built and proven and wait on "
              "the named gate; not-ready items have engineering work left; deferred items are outside launch scope "
              "by decision.", ""]
    for status in (STATUS_NOT_READY, STATUS_GATED, STATUS_DEFERRED):
        rows = [r for r in report["items"] if r["status"] == status]
        if not rows:
            continue
        lines += [f"### {_STATUS_LABEL[status]}", ""]
        for r in rows:
            lines.append(f"**`{r['key']}`** ({r['area']}, owner: {r['owner']})")
            for i, step in enumerate(r["outline"], 1):
                lines.append(f"{i}. {step}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
