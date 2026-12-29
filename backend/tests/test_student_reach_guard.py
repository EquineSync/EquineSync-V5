"""Every function under core/ and routes/ that reads riders or student profiles either works out the fence
(core/student_reach) or is listed below with one of the fixed reasons. A new function that reads either collection
without the fence fails this test, and so does a listed one that no longer reads them or now reads the fence.

A route handler counts as its own function; a helper nested inside a function counts with it. Source scan only."""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
COLLECTIONS = {"riders", "student_profiles"}
COLLECTION_NAMES = {"STUDENT_PROFILE_COLLECTION"}

PR_2 = "fenced in PR 2"
CHECK = "a check: it answers yes or no and its answer names no student"
FAMILY = "the family's, a guardian's or the student's own path"
AFTER_LOADER = "reached only with a row a fenced loader returned"
JOB = "a job, startup step or notice that no staff screen shows"
PLATFORM = "platform roles only"
OWN_WRITE = "the row this staff request writes, and nothing else"
NAME_ONLY = "names the collection and reads nothing"
THE_FENCE = "the fence itself"
CALLER_FENCES = "a helper whose caller applies the fence to what it returns"
RULED = "left out of the fence by the reviewing lead's ruling"
REASONS = {PR_2, CHECK, FAMILY, AFTER_LOADER, JOB, PLATFORM, OWN_WRITE, NAME_ONLY, THE_FENCE, CALLER_FENCES, RULED}

# (file under backend/, function) -> reason. Counts, totals, pages and exports a staff screen shows are never listed.
ALLOWED = {
    ("core/access_editor_commands.py", "reconcile"): AFTER_LOADER,
    ("core/account_lifecycle.py", "_is_sole_active_guardian"): CHECK,
    ("core/account_lifecycle.py", "export_user_data"): FAMILY,
    ("core/account_lifecycle.py", "find_linked_minor_profile"): FAMILY,
    ("core/acknowledgement_receipts.py", "_adult"): CHECK,
    ("core/adulthood.py", "_profile"): JOB,
    ("core/adulthood.py", "_settle_rider_rows"): JOB,
    ("core/adulthood.py", "_sweep_waiting"): JOB,
    ("core/adulthood.py", "_undo_completion"): PLATFORM,
    ("core/adulthood.py", "_withheld_for"): JOB,
    ("core/adulthood.py", "complete"): JOB,
    ("core/adulthood.py", "drop_waiting_mark"): JOB,
    ("core/adulthood.py", "sweep"): JOB,
    ("core/agreement_amendments.py", "_reads_where_it_stands"): CHECK,
    ("core/agreement_amendments.py", "_student_today"): CHECK,
    ("core/ai_minor_names.py", "_other_names"): CHECK,
    ("core/ai_minor_names.py", "barn_minor_names"): CHECK,
    ("core/ai_minor_names.py", "only_record_of_a_name"): CHECK,
    ("core/assistant/minors.py", "_adult_riders"): CHECK,
    ("core/assistant/minors.py", "_adult_students"): CHECK,
    ("core/barn_age_corrections.py", "_read_mark"): JOB,
    ("core/barn_age_corrections.py", "a_row_says_minor"): CHECK,
    ("core/barn_age_corrections.py", "account_agrees"): CHECK,
    ("core/barn_age_corrections.py", "apply_support"): PLATFORM,
    ("core/barn_age_corrections.py", "apply_with_record"): AFTER_LOADER,
    ("core/barn_age_corrections.py", "clear_mark"): JOB,
    ("core/barn_age_corrections.py", "linked_records"): CHECK,
    ("core/barn_age_corrections.py", "other_rows_for"): PLATFORM,
    ("core/barn_age_corrections.py", "record_waiting_date"): JOB,
    ("core/barn_age_corrections.py", "records_that_disagree"): PLATFORM,
    ("core/barn_age_corrections.py", "tied_profile"): PLATFORM,
    ("core/barn_joining.py", "<module>"): NAME_ONLY,
    ("core/billing_age.py", "age_conflict"): CHECK,
    ("core/billing_age.py", "self_age_queries"): CHECK,
    ("core/billing_responsibility.py", "resolve_assignment"): CHECK,
    ("core/billing_takeover.py", "_profiles_of"): JOB,
    ("core/billing_takeover.py", "_sibling_riders"): JOB,
    ("core/billing_takeover.py", "sweep"): JOB,
    ("core/birthdate_corrections.py", "barn_record_holds_age"): PLATFORM,
    ("core/birthdate_corrections.py", "come_of_age_one"): JOB,
    ("core/birthdate_corrections.py", "linked_profile_ids"): CHECK,
    ("core/birthdate_corrections.py", "refuse_linked_caller"): PLATFORM,
    ("core/boarding_agreement_terms.py", "_current_owner_profile"): CHECK,
    ("core/broadcast_audiences.py", "_program_clients"): PR_2,
    ("core/broadcasts.py", "_still_reachable"): CHECK,
    ("core/calendar_import.py", "_context"): PR_2,
    ("core/calendar_import.py", "_rows_for"): PR_2,
    ("core/calendar_import.py", "commit_plan"): PR_2,
    ("core/calendar_import.py", "preview"): PR_2,
    ("core/calendar_import.py", "review_context"): PR_2,
    ("core/care_editor_review.py", "<module>"): NAME_ONLY,
    ("core/care_item_instructions.py", "guardian_stands_for_minor"): CHECK,
    ("core/care_item_instructions.py", "guardian_ward_ids"): FAMILY,
    ("core/care_item_instructions.py", "wards_waiting_on_an_age"): FAMILY,
    ("core/child_rider_trainers.py", "_lesson_tie"): AFTER_LOADER,
    ("core/child_rider_trainers.py", "profile_stands"): CHECK,
    ("core/child_rider_trainers.py", "rider_rows"): AFTER_LOADER,
    ("core/community_help.py", "member_horse_ids"): FAMILY,
    ("core/contact_blocks.py", "_billing_agreement"): CHECK,
    ("core/contact_blocks.py", "_guardian_payer_now"): CHECK,
    ("core/corrections.py", "<module>"): NAME_ONLY,
    ("core/event_estimate_authority.py", "adult"): CHECK,
    ("core/event_estimate_authority.py", "party"): CHECK,
    ("core/event_estimate_reviews.py", "subjects_for"): FAMILY,
    ("core/facility_invoice_tax.py", "fence_responsibility"): CHECK,
    ("core/finance_editor_commands.py", "<module>"): NAME_ONLY,
    ("core/guardian_envelopes.py", "_still_verified"): CHECK,
    ("core/guardian_first_joins.py", "guardians_who_count"): FAMILY,
    ("core/guardian_managed_login.py", "_pipeline"): CHECK,
    ("core/guardian_managed_login.py", "guardian_managed"): CHECK,
    ("core/guardian_terms.py", "agree"): FAMILY,
    ("core/guardian_terms.py", "children_to_agree_for"): FAMILY,
    ("core/hlc_notices.py", "an_age_was_recorded"): JOB,
    ("core/input_recovery.py", "<module>"): NAME_ONLY,
    ("core/input_recovery.py", "_billing_subject"): CHECK,
    ("core/input_recovery.py", "_rider_here"): CHECK,
    ("core/input_recovery.py", "_trainer_beneficiary"): CHECK,
    ("core/lease_agreements.py", "grant_for_signature_request"): CHECK,
    ("core/lease_exercise.py", "_lessee_rider_ids"): PR_2,
    ("core/leasee_grants.py", "_known_minor"): CHECK,
    ("core/leasee_grants.py", "_still_live"): CHECK,
    ("core/lesson_allowance.py", "decide"): CHECK,
    ("core/lesson_booking_requests.py", "_person_is_minor"): CHECK,
    ("core/lesson_coverage_safety.py", "bind_authority"): CHECK,
    ("core/lesson_coverage_safety.py", "needs_review"): CHECK,
    ("core/lesson_coverage_safety.py", "status"): CHECK,
    ("core/lesson_group_bookings.py", "_family_authority"): FAMILY,
    ("core/lesson_group_roster.py", "_rider_labels"): PR_2,
    ("core/lesson_leases.py", "lesson_refusal"): CHECK,
    ("core/lesson_notices.py", "_adult_rider"): CHECK,
    ("core/lesson_notices.py", "_rider_audience"): PR_2,
    ("core/lesson_notices.py", "_rider_login"): CHECK,
    ("core/lesson_notices.py", "_rule"): CHECK,
    ("core/lesson_openings.py", "_audience"): CHECK,
    ("core/lesson_openings.py", "_barn_riders"): CHECK,
    ("core/lifespan.py", "<module>"): NAME_ONLY,
    ("core/minor_block_notice.py", "_students_needing_attention"): PR_2,
    ("core/minor_communication.py", "_linked_to_a_guardian"): CHECK,
    ("core/minor_communication.py", "_weighed_records"): CHECK,
    ("core/minor_communication.py", "barn_records_age_for"): CHECK,
    ("core/minor_communication.py", "message_guardian_minor_safeguarding_gate"): CHECK,
    ("core/minor_communication.py", "message_minor_communication_gate"): CHECK,
    ("core/minor_communication.py", "no_age_on_file"): CHECK,
    ("core/minor_contact_restrictions.py", "<module>"): NAME_ONLY,
    ("core/minor_contact_restrictions.py", "create_restriction"): FAMILY,
    ("core/minor_safety.py", "<module>"): NAME_ONLY,
    ("core/minor_safety.py", "ensure_minor_safety_indexes"): JOB,
    ("core/minor_safety.py", "load_verified_guardian_linked_students"): FAMILY,
    ("core/missing_ages.py", "_target"): CALLER_FENCES,
    ("core/missing_ages.py", "profile_logins"): CHECK,
    ("core/onboarding_import_kinds.py", "<module>"): NAME_ONLY,
    ("core/onboarding_import_kinds.py", "_riders_context"): CHECK,
    ("core/onboarding_import_kinds.py", "_training_context"): CHECK,
    ("core/ordinary_owner_messages.py", "adult"): CHECK,
    ("core/ordinary_owner_messages.py", "policy_lookups"): CHECK,
    ("core/own_lessons.py", "visible_riders"): FAMILY,
    ("core/own_lessons.py", "workspace"): FAMILY,
    ("core/owner_update_readers.py", "guardian_minors"): FAMILY,
    ("core/participant_inbox.py", "authorize_minors"): CHECK,
    ("core/planned_rides.py", "book"): OWN_WRITE,
    ("core/practice_assignments.py", "_guard_contact_block"): CHECK,
    ("core/practice_assignments.py", "_guard_minor_contact"): CHECK,
    ("core/practice_assignments.py", "minor_without_guardian"): CHECK,
    ("core/quick_add_commands.py", "<module>"): NAME_ONLY,
    ("core/recovery_access_editors.py", "snapshot"): AFTER_LOADER,
    ("core/recovery_onboarding.py", "<module>"): NAME_ONLY,
    ("core/recovery_onboarding.py", "authorize"): NAME_ONLY,
    ("core/recovery_onboarding.py", "validate_payload"): NAME_ONLY,
    ("core/rf19_staging_uat_evidence_capture.py", "<module>"): NAME_ONLY,
    ("core/rf3_onboarding_import_setup_proof.py", "build_rf3_proof"): NAME_ONLY,
    ("core/rider_access.py", "adult_on_every_record"): CHECK,
    ("core/rider_access.py", "riders_visible_to"): FAMILY,
    ("core/rider_assessments.py", "_correction_notice"): JOB,
    ("core/rider_assessments.py", "_guardian_links"): CHECK,
    ("core/rider_assessments.py", "_is_family"): CHECK,
    ("core/rider_assessments.py", "_notify"): JOB,
    ("core/rider_assessments.py", "_own_login"): CHECK,
    ("core/rider_assessments.py", "_recheck_held"): JOB,
    ("core/rider_assessments.py", "_release_lineage"): JOB,
    ("core/rider_assessments.py", "_settle_deferred_skips"): JOB,
    ("core/rider_assessments.py", "_sign_correction"): AFTER_LOADER,
    ("core/rider_assessments.py", "_visible_family_rider"): FAMILY,
    ("core/rider_assessments.py", "decision_recheck_page"): JOB,
    ("core/rider_assessments.py", "release_held_notices_for_guardian"): JOB,
    ("core/rider_assessments.py", "release_held_notices_for_rider"): JOB,
    ("core/rider_assessments.py", "release_held_notices_for_student"): JOB,
    ("core/rider_billing.py", "_live_rows"): CHECK,
    ("core/rider_profile.py", "_own_profile"): CHECK,
    ("core/rider_profile_links.py", "_audience"): JOB,
    ("core/rider_profile_links.py", "_notices"): JOB,
    ("core/rider_programs.py", "_rider"): AFTER_LOADER,
    ("core/rider_programs.py", "_student"): AFTER_LOADER,
    ("core/rider_ride_entries.py", "_own_rider_ids"): FAMILY,
    ("core/safeguarding.py", "_later_guardians"): CHECK,
    ("core/safeguarding.py", "create_report"): CHECK,
    ("core/safeguarding.py", "list_reports"): RULED,
    ("core/schedule_fences.py", "lesson_subjects"): NAME_ONLY,
    ("core/service_openings.py", "_required_steps"): CHECK,
    ("core/service_openings.py", "add_interest"): PR_2,
    ("core/service_request_deletion.py", "_theirs"): CHECK,
    ("core/setup_step_assignments.py", "<module>"): NAME_ONLY,
    ("core/signed_copy_footing.py", "_now"): AFTER_LOADER,
    ("core/student_contact_authority.py", "mutate"): AFTER_LOADER,
    ("core/student_reach.py", "_could_be"): THE_FENCE,
    ("core/student_reach.py", "_fence"): THE_FENCE,
    ("core/student_reach.py", "_logins"): THE_FENCE,
    ("core/testimonial_consents.py", "_live"): CHECK,
    ("core/testimonial_consents.py", "_wards"): FAMILY,
    ("core/trainer_billing_authority.py", "_subject_record"): PR_2,
    ("core/trainer_billing_authority.py", "subject"): PR_2,
    ("core/trainer_billing_authority.py", "workspace"): PR_2,
    ("core/training_event_costs.py", "_riders"): PR_2,
    ("core/training_event_guardians.py", "admissible_rider_ids"): CHECK,
    ("core/training_event_guardians.py", "adult_rider_ids"): CHECK,
    ("core/training_event_guardians.py", "riders_past_review"): CHECK,
    ("core/training_event_guardians.py", "riders_to_review"): CHECK,
    ("core/training_event_guardians.py", "student_for_rider"): CHECK,
    ("core/training_event_itinerary.py", "_can_consent"): CHECK,
    ("core/training_event_itinerary.py", "_group"): PR_2,
    ("core/training_event_itinerary.py", "_personal"): FAMILY,
    ("core/training_event_results.py", "results_view"): PR_2,
    ("core/training_event_ride_times.py", "match_rows"): PR_2,
    ("core/training_event_withdrawals.py", "_impact"): PR_2,
    ("core/training_events.py", "_entry_view"): PR_2,
    ("core/training_events.py", "_pair"): PR_2,
    ("core/training_events.py", "_rider"): PR_2,
    ("core/training_events.py", "_subject_names"): PR_2,
    ("core/training_shared_allocations.py", "party_names"): PR_2,
    ("routes/adulthood.py", "_my_profile_ids"): FAMILY,
    ("routes/adulthood.py", "_profile"): CHECK,
    ("routes/billing.py", "_student_from_horse"): CHECK,
    ("routes/billing.py", "_student_from_profile_id"): CHECK,
    ("routes/billing.py", "_students_for_payment_subjects"): CHECK,
    ("routes/billing.py", "dated_draft"): PR_2,
    ("routes/billing_responsibilities.py", "create"): PR_2,
    ("routes/birthdate_corrections.py", "correct_rider_birthdate"): PLATFORM,
    ("routes/care.py", "build_router"): OWN_WRITE,
    ("routes/care.py", "create_rider"): OWN_WRITE,
    ("routes/document_signatures.py", "_load_student_profile"): AFTER_LOADER,
    ("routes/document_signatures.py", "_student_minor_status"): CHECK,
    ("routes/minor_contact_restrictions.py", "<module>"): NAME_ONLY,
    ("routes/minor_contact_restrictions.py", "_guardian_students"): FAMILY,
    ("routes/onboarding.py", "<module>"): NAME_ONLY,
    ("routes/onboarding.py", "_build_readiness"): CHECK,
    ("routes/onboarding.py", "_derived_complete"): CHECK,
    ("routes/operations.py", "_insert_lesson_in_session"): CHECK,
    ("routes/operations.py", "_lesson_stop_subjects"): CHECK,
    ("routes/operations.py", "_prepare_lesson"): PR_2,
    ("routes/operations.py", "_raise_stop_fenced"): OWN_WRITE,
    ("routes/operations.py", "_require_same_barn_rider"): PR_2,
    ("routes/operations.py", "_student_from_profile_id"): CHECK,
    ("routes/operations.py", "_students_for_subjects"): CHECK,
    ("routes/operations.py", "horse_lesson_impact"): PR_2,
    ("routes/operations.py", "schedule_change_context"): CHECK,
    ("routes/own_lessons.py", "own_lessons"): FAMILY,
    ("routes/recurring_charges.py", "_student_from_horse"): CHECK,
    ("routes/recurring_charges.py", "_student_from_profile_id"): CHECK,
    ("routes/recurring_charges.py", "_students_for_payment_subjects"): CHECK,
    ("routes/student_guardians.py", "create_guardian_invite"): AFTER_LOADER,
    ("routes/student_guardians.py", "create_student_profile"): OWN_WRITE,
    ("routes/student_guardians.py", "issue_student_login"): AFTER_LOADER,
    ("routes/student_guardians.py", "patch_student_status"): AFTER_LOADER,
    ("routes/trainer_billing_packages.py", "_buyable_riders"): PR_2,
    ("routes/trainer_billing_packages.py", "_student_from_profile_id"): CHECK,
    ("routes/trainer_billing_packages.py", "_tell_trainer_of_purchase"): PR_2,
    ("routes/trainer_billing_packages.py", "purchase_package"): PR_2,
    ("routes/trainer_operating_center.py", "trainer_operating_center"): PR_2,
}


def _reads(node):
    if isinstance(node, ast.Attribute) and node.attr in COLLECTIONS:
        return True
    if isinstance(node, ast.Subscript):
        key = node.slice
        if isinstance(key, ast.Constant) and key.value in COLLECTIONS:
            return True
        if (isinstance(key, ast.Name) and key.id in COLLECTION_NAMES
                or isinstance(key, ast.Attribute) and key.attr in COLLECTION_NAMES):
            return True
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in COLLECTIONS


def _fences(function):
    return any(isinstance(n, ast.Name) and n.id == "student_reach"
               or isinstance(n, ast.Attribute) and n.attr == "student_reach"
               or isinstance(n, ast.alias) and n.name.split(".")[-1] == "student_reach"
               or isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[-1] == "student_reach"
               for n in ast.walk(function))


def _builds_routes(function):
    """A router factory: the handlers it defines are the functions that count."""
    return any(isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)) and inner.decorator_list
               for inner in ast.walk(function) if inner is not function)


def sites():
    """{(file, function): whether it works out the fence}, for every function that reads either collection."""
    found = {}
    for path in sorted([*(ROOT / "core").rglob("*.py"), *(ROOT / "routes").rglob("*.py")]):
        name = str(path.relative_to(ROOT))

        def walk(node, stack):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk(child, stack + [child])
                    continue
                if _reads(child):
                    own = [f for f in stack if not _builds_routes(f)]
                    key = (name, own[0].name if own else stack[-1].name if stack else "<module>")
                    found[key] = found.get(key, False) or any(_fences(f) for f in own)
                walk(child, stack)
        walk(ast.parse(path.read_text()), [])
    return found


def test_every_read_of_riders_or_student_profiles_works_out_the_fence_or_is_listed():
    found = sites()
    open_sites = {key for key, fenced in found.items() if not fenced}
    assert sorted(open_sites - set(ALLOWED)) == [], "read without the fence: work it out, or list it with a reason"


def test_every_listed_function_still_reads_without_the_fence():
    found = sites()
    stale = sorted(key for key in ALLOWED if key not in found or found[key])
    assert stale == [], "listed but no longer an unfenced read: take it off the list"


def test_every_reason_is_one_of_the_fixed_ones():
    assert sorted({reason for reason in ALLOWED.values()} - REASONS) == []


def test_the_scan_sees_each_way_a_read_is_written():
    source = '''
async def attribute(db): return await db.riders.find_one({})
async def key(db): return await db["student_profiles"].find_one({})
async def constant(db): return await db[STUDENT_PROFILE_COLLECTION].find_one({})
async def named(db): return await read(db, "riders")
async def fenced(db, user):
    from core import student_reach
    return await db.riders.find(await student_reach.riders_read(db, user, {}, unread="x")).to_list(5)
def build_router(db):
    @router.get("/x")
    async def handler(): return await db.riders.find_one({})
    return router
'''
    tree = ast.parse(source)
    seen = {}
    for function in tree.body:
        handlers = [f for f in ast.walk(function) if isinstance(f, ast.AsyncFunctionDef) and f.decorator_list]
        for target in handlers or [function]:
            if any(_reads(n) for n in ast.walk(target)):
                seen[target.name] = _fences(target)
    assert seen == {"attribute": False, "key": False, "constant": False, "named": False, "fenced": True,
                    "handler": False}
    assert _builds_routes(tree.body[-1]) and not _builds_routes(tree.body[0])
