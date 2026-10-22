## Backend known-failure non-regression gate

**Non-regression gate:** FAIL

Baseline commit: `eebcc2d7784938f2dca1d2254f4ee067743a540c`
Raw pytest exit code: `1`

| Result | Count |
| --- | ---: |
| Total collected | 6782 |
| Selected non-live | 5455 |
| Deselected live | 1327 |
| Passed | 5437 |
| Failed | 18 |
| Errored | 0 |
| Skipped | 0 |

### KNOWN FAILURES REMAINING

Count: 0

_None._

### KNOWN ERRORS REMAINING

Count: 0

_None._

### NEW FAILURES

Count: 18

- `backend/tests/test_admin_editor_recovery.py::test_actual_admin_write_rejects_racing_new_field`
- `backend/tests/test_admin_editor_recovery.py::test_admin_lost_receipt_recovers_atomic_effect_without_duplicate_note`
- `backend/tests/test_admin_editor_recovery.py::test_admin_noop_has_exact_proof_even_if_final_receipt_is_lost`
- `backend/tests/test_admin_editor_recovery.py::test_facility_profile_receipt_scope_stale_source_and_barn_admin_denial`
- `backend/tests/test_admin_editor_recovery.py::test_invalid_admin_input_has_no_claim_and_review_contains_only_allowed_fields`
- `backend/tests/test_admin_editor_recovery.py::test_support_note_is_single_effect_and_never_enters_receipt_or_audit`
- `backend/tests/test_build_next_13a_role_routing.py::test_auth_payload_exposes_setup_completion_for_facility_admin_routing`
- `backend/tests/test_notification_editor_recovery.py::test_current_source_review_is_scoped_and_excludes_unrelated_credentials`
- `backend/tests/test_notification_editor_recovery.py::test_sms_proof_needs_fresh_confirmation_and_off_switch_before_claim`
- `backend/tests/test_private_attachments_custody.py::test_backup_evidence_requires_complete_current_key_pair_and_stays_a_review_blocker`
- `backend/tests/test_private_attachments_custody.py::test_proposals_survive_restart_revalidation_finds_changes_and_never_deletes`
- `backend/tests/test_provider_kyc_eligibility.py::test_deadline_reminders_fire_once_per_offset_and_respect_the_flag`
- `backend/tests/test_provider_practice_payee.py::test_refunds_reverse_from_the_stored_payee`
- `backend/tests/test_recovery_disposition.py::test_inventory_is_read_only_content_free_and_founder_only`
- `backend/tests/test_retention_job.py::test_hold_routes_place_by_three_roles_and_lift_by_super_admin_only`
- `backend/tests/test_retention_job.py::test_routes_are_platform_tier_and_apply_needs_the_top_roles`
- `backend/tests/test_role_scoping_audit_batch1.py::test_tenant_reset_is_the_super_admins_and_is_refused_in_production`
- `backend/tests/test_store_subscriptions_admin.py::test_refund_void_and_credit_refuse_a_store_bought_subscription`

### NEW ERRORS

Count: 0

_None._

### RESOLVED SINCE BASELINE

Count: 0

_None._

### Gate Failure Reasons

- new failing node IDs appeared: 18

Known failures are retained as a reviewed baseline only. This gate does not release, accept, skip, xfail, or weaken the underlying behavior.
