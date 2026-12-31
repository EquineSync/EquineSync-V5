"""Care source gaps and release boundaries (FF-08/09/10/11-R011).

One row per Care action. A ``current`` row names the mounted route(s) it runs
under today, the existing authority check on that route and the primary
records it writes (not every audit or notice row). A ``held`` row names the
exact prerequisite that keeps the lane unavailable and the operator-facing
reason. Holding a lane never blocks an
unrelated current action.

This module describes source; it grants nothing. A current row adds no
permission beyond its route's own check, and nothing here enables a held row.
``tests/test_care_capability_matrix.py`` compares the rows with the mounted
app, so a new Care writer cannot ship without being classified here.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple

CURRENT = "current"
HELD = "held"
FAMILIES = {
    "FF-08": "Horse care plans, care ledger and instruction changes",
    "FF-09": "Daily care, preparation, feed, turnout and exceptions",
    "FF-10": "Clinical orders, medication, provider visits and wellness",
    "FF-11": "Owner care requests, updates and owner-visible care",
    "FF-21": "Care tasks, recurrence and capture",
    "FF-41": "Incidents, emergencies, welfare and biosecurity",
}


@dataclass(frozen=True)
class Prerequisite:
    id: str
    label: str
    owner: str


@dataclass(frozen=True)
class Action:
    id: str
    family: str
    requirements: Tuple[str, ...]
    label: str
    state: str
    routes: Tuple[Tuple[str, str], ...] = ()
    authority: str = ""
    writers: Tuple[str, ...] = ()
    reason: str = ""
    prerequisites: Tuple[str, ...] = ()
    # A built lane behind an environment switch: ``switch`` names the module
    # whose ``enabled()`` decides it. Held while off; current while on, with
    # these routes, authority and writers.
    switch: str = ""
    switched_routes: Tuple[Tuple[str, str], ...] = ()
    switched_authority: str = ""
    switched_writers: Tuple[str, ...] = ()
    # Shown with a switched lane while it is on: what still limits it.
    on_note: str = ""


PREREQUISITES: Dict[str, Prerequisite] = {p.id: p for p in (
    Prerequisite("identity_care_authority",
                 "Positive Care act/read authority (A1/R1) bound to the current actor and source", "Identity"),
    Prerequisite("native_transaction_readiness",
                 "Every competing writer participates in one verified replica-set transaction and unique index",
                 "Care"),
    Prerequisite("instruction_revision_writer",
                 "A participating writer for revising, replacing and retiring a versioned instruction", "Care"),
    Prerequisite("producer_source_retirement",
                 "Producer save receipts and meal retirement participate in the instruction's conflict boundary",
                 "Horse lifecycle"),
    Prerequisite("horse_move_participation",
                 "Horse moves release a versioned instruction through its participating writer, not directly",
                 "Horse lifecycle"),
    Prerequisite("environment_switch",
                 "The lane is built and is turned on per environment by a deployment setting", "Release"),
    Prerequisite("help_escalation_configuration",
                 "Named trigger, recipient, channel and enabled state for reminders, help and escalation",
                 "Care with Communications"),
    Prerequisite("communications_receipt_contract",
                 "Delivery and acknowledgement recorded separately from sending", "Communications"),
    Prerequisite("clinical_qualification_policy",
                 "Named qualified clinical role and effective-version rules for clinical instructions",
                 "Qualified clinical policy owner"),
    Prerequisite("legacy_detail_source",
                 "The controlling source for a legacy checklist detail that the adopted design does not carry",
                 "Governance source review"),
    Prerequisite("owner_publication_contract",
                 "Care-to-owner producer, publication event and recipient receipt for owner-visible care",
                 "Care with Communications"),
    Prerequisite("specialist_incident_stage",
                 "An explicit stage decision for the G9-deferred specialist incident workflows",
                 "Release governance"),
    Prerequisite("qualified_incident_policy",
                 "Named policy for clinical, regulatory and evacuation instructions", "Qualified policy owner"),
)}


def _r(*pairs: str) -> Tuple[Tuple[str, str], ...]:
    out = []
    for pair in pairs:
        method, path = pair.split(" ", 1)
        out.append((method, path))
    return tuple(out)


ACTIONS: Tuple[Action, ...] = (
    # ---------------- FF-08 care plans and instructions ----------------
    Action("care_plan_change", "FF-08", ("FF-08-R002", "FF-08-R003"), "Record a care plan change", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/care-plan-changes",
              "POST /api/editor-commands/care_editor_plan_change/save",
              "POST /api/horse-ledger/{horse_id}/care-plan-changes/owner-preview"),
           "horse_ledger._require_profile_writer: admin or barn_manager, horse in the barn; with FACILITY_FEATURES=turnout_plans, core.care_plan_authority (turnout_plans authority) may change only the turnout group and turnout location (FF-08-R002, QR-094 of 7 Oct 2026); telling the owner (FF-11-R005) needs the owner preview's copy, version and readers, unchanged, and only a full writer may (the owner preview writes nothing and refuses a plan-only writer)",
           ("care_plan_changes", "horse_care_profiles", "owner_updates", "horse_ledger_audit")),
    Action("care_profile_edit", "FF-08", ("FF-08-R001", "FF-08-R002"), "Edit the horse care profile", CURRENT,
           _r("PATCH /api/horse-ledger/{horse_id}/care-profile",
              "POST /api/editor-commands/care_editor_profile/save",
              "POST /api/horse-ledger/{horse_id}/ledger-had/dismiss"),
           "horse_ledger._require_profile_writer: admin or barn_manager, horse in the barn; with FACILITY_FEATURES=turnout_plans, core.care_plan_authority (turnout_plans authority) may change only the turnout group and turnout location (FF-08-R002, QR-094 of 7 Oct 2026); dismissing a C72 \"Care Ledger had\" note: barn_scope.is_barn_management, horse in the barn, C72 on (404 otherwise)",
           ("horse_care_profiles", "horse_ledger_audit")),
    Action("care_equipment", "FF-08", ("FF-08-R001",), "Record horse equipment and gear", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/equipment",
              "PATCH /api/horse-ledger/{horse_id}/equipment/{equipment_id}",
              "POST /api/editor-commands/care_editor_equipment/create",
              "POST /api/editor-commands/care_editor_equipment/update"),
           "horse_ledger._require_mutator: admin or barn_manager, horse in the barn",
           ("horse_equipment", "horse_ledger_audit")),
    Action("legacy_meal_schedule", "FF-08", ("FF-08-R001",), "Put a horse on or off a barn meal", CURRENT,
           _r("PUT /api/horses/{horse_id}/feed/{feed_template_id}"),
           "barn_scope.require_barn_lead: admin, barn_manager or trainer", ("task_templates", "tasks")),
    Action("stall_rest", "FF-08", ("FF-08-R004",), "Start or end a temporary stall rest", CURRENT,
           _r("POST /api/horses/{horse_id}/stall-rest", "POST /api/horses/{horse_id}/stall-rest/end",
              "POST /api/editor-commands/care_editor_stall_start/start",
              "POST /api/editor-commands/care_editor_stall_end/end",
              "GET /api/editor-commands/care_editor_stall_start/start/{request_id}",
              "GET /api/editor-commands/care_editor_stall_end/end/{request_id}"),
           "require_capability('stall_rest:manage'); with IDENTITY_FEATURES=delegated_reach, for that horse "
           "(core.delegation.require_for_horse: by role, or from a delegator who holds it for the horse now), "
           "the same for the care editor's source, receipts and private recovery drafts",
           ("stall_rest_orders", "horses")),
    Action("ai_checklist_draft", "FF-08", ("FF-08-R007",), "Prepare and review a private AI care checklist draft",
           CURRENT,
           _r("POST /api/ai/care-checklists/{horse_id}/prepare",
              "POST /api/ai/care-checklists/{horse_id}/jobs/{job_id}/review"),
           "ai_care_checklists.current_care_actor: the actor's current care-profile editor authority",
           ("ai_draft_jobs", "ai_draft_sources")),
    Action("versioned_hay_instruction", "FF-08", ("FF-08-R001", "FF-08-R003", "FF-08-R010"),
           "Assign a versioned hay instruction", HELD,
           reason="New versioned hay instructions are closed until one can also be changed, ended and planned "
                  "past 14 days. After that it turns on only when its switch is on and every readiness contract "
                  "holds (GET /api/care/w1/readiness lists each one). Plan changes and the meal schedule keep "
                  "working.",
           prerequisites=("identity_care_authority", "native_transaction_readiness", "environment_switch"),
           switch="core.care_w1_activation",
           switched_routes=_r("POST /api/editor-commands/care_hay_assignment/assign",
                              "GET /api/editor-commands/care_hay_assignment/assign/{request_id}",
                              "POST /api/editor-commands/care_hay_assignment/change",
                              "GET /api/editor-commands/care_hay_assignment/change/{request_id}",
                              "GET /api/care/w1/horses/{horse_id}/instructions",
                              "GET /api/care/w1/horses/{horse_id}/instructions/{meal_id}/preview",
                              "GET /api/care/w1/horses/{horse_id}/instructions/{meal_id}/change-preview",
                              "GET /api/care/w1/readiness"),
           switched_authority="assign and change: barn_scope.require_barn_lead before the claim, then Identity's A1 "
                              "policy in the transaction; change also needs a trainer, or the owner side's standing "
                              "care permission, read at both; receipt: Identity's R1 policy, and only its sender "
                              "settles a save that wrote nothing; instructions and the previews: "
                              "barn_scope.require_barn_lead and the horse read filter; readiness: platform roles "
                              "on a privileged session",
           switched_writers=("registered_editor_command_receipts", "care_instruction_bindings",
                             "care_instruction_versions", "care_instruction_selections", "task_templates", "tasks",
                             "task_events", "care_assignment_proofs", "audit_log", "notifications",
                             "care_hay_owner_notices"),
           on_note="Test horses only: a change or an end is refused before its claim until new saves open, and an "
                   "ended assignment still holds moves, ownership transfers and meal retirement for that horse and "
                   "barn. It plans at most 14 days without extension."),
    Action("instruction_revision", "FF-08", ("FF-08-R003", "FF-08-R004"),
           "Revise, replace or retire a versioned instruction", HELD,
           reason="Changing and ending a hay assignment are built and closed (versioned_hay_instruction). Starting an "
                  "ended one again, retiring its feed task and every other kind of instruction are not built.",
           prerequisites=("instruction_revision_writer", "identity_care_authority")),
    Action("instruction_review", "FF-08", ("FF-08-R005",), "Review a changed care instruction", HELD,
           reason="Off here. A care-plan change is recorded and audited; workers are not asked to review it.",
           prerequisites=("environment_switch",), switch="core.care_instruction_reviews",
           switched_routes=_r("GET /api/care/instruction-reviews/mine",
                              "GET /api/care/instruction-reviews/horses/{horse_id}",
                              "POST /api/care/instruction-reviews/horses/{horse_id}/review"),
           switched_authority="mine and review: barn staff (barn_scope.require_barn_staff), only their own need; "
                              "a horse's status: barn management or a trainer (barn_scope.require_barn_lead)",
           switched_writers=("care_instruction_heads", "care_instruction_changes", "care_instruction_reviews",
                             "notifications", "audit_log"),
           on_note="A material change (a staff-executed care-profile field changed through a care-plan change or "
                   "the care-profile edit, or stall rest started or ended) takes the horse's next version and asks "
                   "each current worker on its open tasks due in the next 7 days, never the author, to review that "
                   "version, shown every change since they last reviewed. A newer change supersedes open needs; "
                   "reviewing an older version is refused. A shift handoff, task completion or other acknowledgement "
                   "never closes a need. Founder C65 (3 Nov): while a worker has an open need for an urgent version, "
                   "task completion refuses to record that horse's tasks as done or partly done for them "
                   "(409 instruction_review_required); a routine need never blocks. In-app only: an urgent change "
                   "also tells barn management; no SMS (FD-53) and no response time. Kept per horse and barn; a "
                   "removed custodian is never asked or shown."),
    Action("ai_checklist_apply", "FF-08", ("FF-08-R007",), "Apply an AI checklist to the care plan", HELD,
           reason="Held. AI checklist drafts stay private for human review; applying one to a care plan "
                  "is not available.",
           prerequisites=("identity_care_authority", "clinical_qualification_policy")),

    # ---------------- FF-09 daily care ----------------
    Action("task_outcome", "FF-09", ("FF-09-R001", "FF-09-R003", "FF-09-R004"),
           "Record a care task outcome", CURRENT,
           _r("POST /api/tasks/{task_id}/complete", "POST /api/tasks/bulk-complete",
              "POST /api/tasks/{task_id}/skip", "POST /api/tasks/{task_id}/void",
              "POST /api/feed-tasks/{task_id}/complete"),
           "barn_scope.require_barn_staff (legacy feed tasks: barn staff, no provider writes); voiding a medication "
           "task's dose: dose_corrections.require_corrector (C59: the recorder within 24 hours or barn management, "
           "reason always)",
           ("tasks", "task_events", "task_completions", "task_evidence", "vet_records", "farrier_history",
            "feed_tasks")),
    Action("daily_check", "FF-09", ("FF-09-R003", "FF-09-R005"), "Record or amend a daily check", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/daily-checks",
              "PATCH /api/horse-ledger/{horse_id}/daily-checks/{check_id}",
              "PATCH /api/horse-ledger/{horse_id}/alerts/{alert_id}",
              "POST /api/editor-commands/care_editor_alert_close/close"),
           "horse_ledger._require_check_creator (barn_scope.DAILY_CHECK_ROLES); amend: the author or "
           "barn_scope.is_barn_management; reopen an alert: barn_scope.is_barn_management",
           ("horse_daily_check_logs", "horse_ledger_alerts", "horse_ledger_alert_events", "horse_ledger_audit")),
    Action("missed_care", "FF-09", ("FF-09-R007",), "Sweep and acknowledge missed care", CURRENT,
           _r("POST /api/care/missed/sweep", "POST /api/care/missed/{miss_id}/acknowledge",
              "POST /api/editor-commands/care_editor_miss/acknowledge",
              "GET /api/editor-commands/care_editor_miss/acknowledge/{request_id}"),
           "require_capability('care:acknowledge_miss'); with IDENTITY_FEATURES=delegated_reach, acknowledging needs "
           "it for every horse the miss names, or for a miss naming none from a source that holds it now "
           "(core.delegation.require_for_horse_ids: by role, or from a delegator who holds it for that horse now), "
           "the same for the care editor's source, receipt and private recovery drafts; the sweep, which names no "
           "horse and which the task loop also runs every fifteen minutes (unless DISABLE_TASK_MATERIALIZER is set), "
           "is unchanged",
           ("care_misses", "care_miss_notices_owed", "tasks", "notifications")),
    Action("community_help", "FF-09", ("FF-09-R008",), "Community help reports, review and alerts", CURRENT,
           _r("PUT /api/community-help/settings/facility", "PUT /api/community-help/settings/trainer",
              "PUT /api/community-help/membership", "POST /api/community-help/tasks/{task_id}/report",
              "POST /api/community-help/alerts", "POST /api/community-help/alerts/{alert_id}/acknowledge",
              "POST /api/community-help/reports/{report_id}/recuse",
              "POST /api/community-help/reports/{report_id}/appeal",
              "POST /api/community-help/reports/{report_id}/approve",
              "POST /api/community-help/reports/{report_id}/reject",
              "POST /api/community-help/escalations/run",
              "POST /api/community-help/editor-commands/care_editor_community_alert/alert",
              "POST /api/community-help/editor-commands/care_editor_community_review/acknowledge",
              "POST /api/community-help/editor-commands/care_editor_community_review/approve",
              "POST /api/community-help/editor-commands/care_editor_community_review/recuse",
              "POST /api/community-help/editor-commands/care_editor_community_review/reject",
              "POST /api/community-help/editor-commands/care_editor_community_task/report",
              "PUT /api/community-help/programs/rules", "POST /api/community-help/programs/admissions"),
           "community_help: opted-in active member to report or alert; admin, barn_manager or trainer to "
           "review (approval completes the task as the reviewer); require_capability('barn:manage') for "
           "facility settings and escalation runs; program rules (FF-23-R001): the program's operator "
           "(admin, barn_owner or barn_manager, or for a trainer program that trainer); admissions: the "
           "operator to invite, approve, decline, revoke or qualify, the member themselves to request, "
           "accept or withdraw; both 404 unless FACILITY_FEATURES has help_programs",
           ("community_help_settings", "community_help_members", "community_help_reports",
            "community_help_alerts", "community_help_task_slots", "notifications", "tasks", "task_completions",
            "task_events", "community_help_program_rules", "community_help_admissions")),
    Action("queued_write_resolution", "FF-09", ("FF-09-R010",), "Resolve a queued care write held as a duplicate",
           CURRENT,
           _r("POST /api/sync-conflicts/{conflict_id}/resolve"),
           "sync_conflicts: barn_scope.is_barn_management",
           ("sync_conflicts", "horse_daily_check_logs", "medication_logs")),
    Action("record_preparation", "FF-09", ("FF-09-R002",), "Record a feed or supplement preparation", HELD,
           reason="Off here. Preparation is its own record and never counts as feeding or administration; "
                  "task outcomes keep working.",
           prerequisites=("environment_switch",), switch="core.care_preparations",
           switched_routes=_r("POST /api/care-preparations", "GET /api/horses/{horse_id}/care-preparations"),
           switched_authority="barn_scope.require_barn_staff, providers refused; medication preparation held",
           switched_writers=("care_preparations",),
           on_note="Medication preparation stays held. A preparation never counts as feeding."),
    Action("staff_need_help", "FF-09", ("FF-09-R006",),
           "Ask for help with a care task, or record a direct contact", HELD,
           reason="Off here. Record the exception on the task and contact your manager directly. Where it is "
                  "on, each barn still keeps Need Help off until a barn manager turns it on.",
           prerequisites=("environment_switch",), switch="core.care_help",
           switched_routes=_r("GET /api/care-help/settings", "PUT /api/care-help/settings",
                              "POST /api/care-help/requests", "GET /api/care-help/requests",
                              "POST /api/care-help/requests/{request_id}/acknowledge",
                              "POST /api/care-help/requests/{request_id}/take",
                              "POST /api/care-help/requests/{request_id}/close",
                              "POST /api/care-help/contacts"),
           switched_authority="settings: barn management saves, barn leads read; requests: barn staff create, "
                              "barn leads list; contacts: barn staff; acknowledge and take: a named recipient "
                              "only; close: the person who asked, the person who took it, or "
                              "barn_scope.is_barn_management; providers refused",
           switched_writers=("care_help_settings", "care_help_requests", "care_direct_contacts", "notifications"),
           on_note="Each barn keeps Need Help off until a barn manager turns it on and names its recipients. "
                   "Delivery attempts, acknowledgment, responsibility and closure are kept as separate facts "
                   "(FF-41-R003); an urgent request nobody has taken lists who to call."),
    Action("legacy_detailed_checklists", "FF-09", ("FF-09-R011",),
           "Use the legacy detailed barn checklists", HELD,
           reason="Held. These checklist details come from an older design that the adopted Care design does "
                  "not carry; daily checks and task outcomes cover current work.",
           prerequisites=("legacy_detail_source",)),

    # ---------------- FF-10 clinical ----------------
    Action("medication_order", "FF-10", ("FF-10-R001",), "Record a medication order", CURRENT,
           _r("POST /api/medications"),
           "medication_orders.require_order_writer: barn staff only, no provider writes (with CARE_ORDER_AUTHORS_ENABLED, "
           "founder C55: medication_orders.order_author_basis, the horse's barn management, its trainer, a vet with a "
           "grant on it, or its owner side); horse in scope "
           "(one path for the route and an accepted provider recommendation, 20b)",
           ("medications",)),
    Action("medication_administration", "FF-10", ("FF-10-R002", "FF-10-R003"),
           "Log, amend or void a medication administration", CURRENT,
           _r("POST /api/medication-logs", "PATCH /api/medication-logs/{log_id}",
              "POST /api/medication-logs/{log_id}/void", "POST /api/care/giver-holds/{log_id}/review"),
           "care._reject_provider_care_write (barn staff); amend or void: dose_corrections.require_corrector (C59: the "
           "recorder within 24 hours or barn management, reason always; the Health Care Logs store and medication task "
           "corrections and voids follow the same rule); with CARE_ORDER_GIVERS_ENABLED (C56), a dose by someone "
           "outside the order's givers is recorded and held, and its review is barn_scope.require_barn_management "
           "(404 while off)",
           ("medication_logs", "notifications", "audit_log")),
    Action("clinical_records", "FF-10", ("FF-10-R003", "FF-10-R007"), "Record vet visits, injuries and wellness",
           CURRENT,
           _r("POST /api/vet-records", "POST /api/injuries", "POST /api/wellness"),
           "care._reject_provider_care_write: barn staff only, no provider writes; horse in scope",
           ("vet_records", "injuries", "wellness", "horses")),
    Action("provider_assignment", "FF-10", ("FF-10-R004",), "Assign providers to a horse", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/service-providers",
              "POST /api/horse-ledger/{horse_id}/provider-assignments",
              "PATCH /api/horse-ledger/{horse_id}/provider-assignments/{assignment_id}",
              "POST /api/editor-commands/care_editor_assignment/create",
              "POST /api/editor-commands/care_editor_assignment/update",
              "POST /api/editor-commands/care_editor_provider/create"),
           "horse_ledger._require_mutator: admin or barn_manager, horse in the barn",
           ("service_providers", "horse_provider_assignments", "horse_ledger_audit")),
    Action("service_request", "FF-10", ("FF-10-R005",), "Request, approve or decline a service", CURRENT,
           _r("POST /api/service-requests", "POST /api/service-requests/{sr_id}/approve",
              "POST /api/service-requests/{sr_id}/decline",
              "POST /api/editor-commands/service_request_editor/create",
              "POST /api/editor-commands/service_request_editor/create_owner_request"),
           "request: barn staff, or the horse's owner, guardian, lessee or rider; decide: each action's own "
           "capability (service_request:approve or :decline), the decision editor too; with "
           "IDENTITY_FEATURES=delegated_reach, for the request's horse (service_request_fence.require_decision_reach: "
           "by role, from a delegator who holds it for the horse now, or as its owner), the same for an arena "
           "decision's notice",
           ("service_requests",)),
    Action("provider_care_schedule", "FF-10", ("FF-10-R006",), "Provider care schedules", CURRENT,
           _r("POST /api/service-provider/care-schedules",
              "PATCH /api/service-provider/care-schedules/{schedule_id}",
              "DELETE /api/service-provider/care-schedules/{schedule_id}",
              "POST /api/service-provider/care-schedules/{schedule_id}/serviced",
              "POST /api/editor-commands/provider_reminder_editor/create"),
           "provider_entitlements.require_provider_capability + require_provider_horse_access",
           ("provider_care_schedules",)),
    Action("provider_care_reminder_delivery", "FF-10", ("FF-10-R006",),
           "Mute provider care reminders or run the reminder pass", CURRENT,
           _r("POST /api/me/care-reminders/{schedule_id}/mute",
              "POST /api/me/care-reminders/{schedule_id}/unmute",
              "POST /api/admin/care-reminders/run"),
           "mute: an owner the schedule names; run: platform role with step-up",
           ("provider_care_schedules", "notifications")),
    Action("group_provider_visit", "FF-10", ("FF-10-R004", "FF-10-R005", "FF-10-R006"),
           "Organise a grouped provider visit and sign a horse up", HELD,
           reason="Off here. A provider visit is requested horse by horse from the provider visits page.",
           prerequisites=("environment_switch",), switch="core.care_group_visits",
           switched_routes=_r("POST /api/care/group-visits", "GET /api/care/group-visits",
                              "GET /api/care/group-visits/providers",
                              "GET /api/care/group-visits/{gid}", "PATCH /api/care/group-visits/{gid}",
                              "PUT /api/care/group-visits/{gid}/roster/{horse_id}",
                              "DELETE /api/care/group-visits/{gid}/roster/{horse_id}",
                              "POST /api/care/group-visits/{gid}/sign-up/{horse_id}",
                              "POST /api/care/group-visits/{gid}/send", "POST /api/care/group-visits/{gid}/cancel",
                              "POST /api/care/group-visits/{gid}/open-sign-up",
                              "GET /api/care/group-visits/{gid}/prep"),
           switched_authority="create, edit, roster, open sign-up, send and cancel: barn management of the "
                              "barn (barn_scope.is_barn_management); preparation: management with health:read; "
                              "sign-up: the horse's owner side for its own horse "
                              "(care_item_instructions._require_owner_side, never the minor); read: management "
                              "all, the owner side only its own horses' rows and the visit's arrangements",
           switched_writers=("care_group_visits",),
           on_note="Sending is one Providers visit request (provider_visit_requests.create as the organiser, "
                   "operation cgv-<id>-v<n>) for the checked horses the provider holds a grant on; any other is "
                   "shown as without access and not sent. A change while it is open waits for a new send, which is "
                   "made before the open request is withdrawn. Care never writes the visit, the request or a prep "
                   "list. A late sign-up stays unchecked until management reviews it; nothing is charged. "
                   "Preparation is the provider's visit-prep list for the visit's day, read through "
                   "provider_visit_prep.list_for_horse, with missing arrangements shown. Care's own notices are "
                   "in-app only: sign-up opening to the owner side of roster horses, a late sign-up to "
                   "management; every notice about the visit itself is Providers'."),
    Action("rehab_limits", "FF-10", ("FF-10-R007",),
           "Revise stall-rest restrictions and review rehab steps over their limits", HELD,
           reason="Off here. Stall-rest restrictions are set when the order starts; a rehab step is recorded "
                  "without being checked against them.",
           prerequisites=("environment_switch",), switch="core.care_rehab_limits",
           switched_routes=_r("PATCH /api/horses/{horse_id}/stall-rest/restrictions",
                              "GET /api/care/rehab-flags", "POST /api/care/rehab-flags/{flag_id}/resolve"),
           switched_authority="restrictions: require_capability('stall_rest:manage'), horse in the barn, never a "
                              "horse whose owner removed the caller, and with IDENTITY_FEATURES=delegated_reach for "
                              "that horse (core.delegation.require_for_horse); review items: barn management or a "
                              "trainer (barn_scope.require_barn_lead), fenced the same way",
           switched_writers=("stall_rest_orders", "horses", "care_rehab_flags", "task_completions", "notifications",
                             "audit_log"),
           on_note="A revision is a new version of the order's restrictions, written only over the version read, "
                   "with who, when and why kept, and is a material change for review (FF-08-R005). A rehab task's "
                   "own limits (activity, minutes, surface, notes) are set only by whoever manages stall rest. A "
                   "rehab or turnout task shows the limits in force when it is read. A rehab step recorded over its "
                   "limits, or against an older version, is recorded and flagged for barn management, never "
                   "refused; nothing clears a restriction or certifies fitness. While an order is open the horse "
                   "edit does not change the horse's status."),
    Action("document_review", "FF-10", ("FF-10-R007",), "Review an uploaded horse document", HELD,
           reason="Off here. A horse document is listed as soon as it is uploaded; its dates are optional and no one "
                  "is asked to review it.",
           prerequisites=("environment_switch",), switch="core.care_document_review",
           switched_routes=_r("GET /api/documents/review-queue",
                              "POST /api/editor-commands/document_editor_review/accept",
                              "GET /api/editor-commands/document_editor_review/accept/{request_id}",
                              "GET /api/horses/{horse_id}/health-review-grant",
                              "PUT /api/horses/{horse_id}/health-review-grant",
                              "GET /api/care/review-delegates",
                              "PUT /api/care/review-delegates/{delegate_id}"),
           switched_authority="care_document_review.may_review, per horse, in the barn now: the barn owner and admin "
                              "while the owner's grant is in force, a manager or trainer they delegated to under the same "
                              "grant, a trainer on a horse enrolled with them, and, with FACILITY_FEATURES=trainer_authority on, a "
                              "trainer the horse's owner or a minor owner's guardian authorized directly as their client; "
                              "never a provider, never the horse's owner, never a "
                              "horse whose owner removed the reader. The health-records review grant: given and withdrawn "
                              "under leasee_grants.owner_standing or by a minor owner's verified guardian, never by a "
                              "minor, read by the owner side and barn management.",
           switched_writers=("horse_documents", "horse_health_review_grants", "horse_health_review_delegations",
                             "trainer_horse_grants", "audit_log"),
           on_note="An upload gives the date the document was issued, and its expiry date or that the expiry is unknown. "
                   "A new upload waits for review in the barn's queue. Accepting records who reviewed it, when, and the "
                   "version accepted; it never changes the document's status, and decline and revoke work as before. "
                   "Accepting means the document was received and its dates are recorded, not a clinical conclusion. "
                   "Documents uploaded before the switch read \"not reviewed\" and are not queued."),
    Action("emergency_authorization", "FF-10", ("FF-10-R008",), "Save the owner's Authorization Record",
           CURRENT,
           _r("POST /api/editor-commands/care_editor_emergency/save"),
           "safeguarding: the horse's owner only", ("horses",)),
    Action("specialist_clinical_lanes", "FF-10", ("FF-10-R011",),
           "Dental, nutrition and AI clinical lanes", HELD,
           reason="Held. These specialist lanes need a named qualified clinical policy; medication, vet "
                  "records and provider visits keep working.",
           prerequisites=("clinical_qualification_policy", "identity_care_authority")),
    Action("clinical_instruction_versions", "FF-10", ("FF-10-R001", "FF-10-R003"),
           "Effective-version corrections of clinical instructions", HELD,
           reason="Held. Clinical instruction versions need the qualified role and effective-version rules.",
           prerequisites=("clinical_qualification_policy", "native_transaction_readiness")),

    # ---------------- FF-11 owner care ----------------
    Action("owner_service_request", "FF-11", ("FF-11-R002", "FF-11-R003", "FF-11-R008"),
           "Owner care request and its review", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/owner-service-requests",
              "PATCH /api/horse-ledger/{horse_id}/owner-service-requests/{rid}",
              "POST /api/editor-commands/care_editor_owner_status/update"),
           "request: the horse's owner or current custodian; review: admin or barn_manager",
           ("service_requests", "horse_ledger_audit")),
    Action("care_views", "FF-09", ("FF-09-R001",),
           "See one day's care work by horse, by location or by assignee", HELD,
           reason="Off here. The task board lists the day's care work; group it by horse or person by hand.",
           prerequisites=("environment_switch",), switch="core.care_views",
           switched_routes=_r("GET /api/care/views", "GET /api/care/views/preference",
                              "PUT /api/care/views/preference"),
           switched_authority="barn_scope.require_barn_staff; the preference is the reader's own and grants nothing",
           switched_writers=("care_view_preferences",),
           on_note="All three views list the same occurrences from one read (also FF-21-R010's views). A horse's "
                   "location is its stall or active turnout; a planned turnout is shown as a plan, and no stall is "
                   "made up."),
    Action("typed_owner_requests", "FF-11", ("FF-11-R002", "FF-11-R004", "FF-11-R007", "FF-11-R008"),
           "Ask the barn for a care change, a service or a visibility change", HELD,
           reason="Off here. Owners send a simple care request from the horse's care page.",
           prerequisites=("environment_switch",), switch="core.care_owner_requests",
           switched_routes=_r("POST /api/horses/{horse_id}/care-requests", "GET /api/horses/{horse_id}/care-requests",
                              "GET /api/horses/{horse_id}/care-requests/services",
                              "GET /api/horses/{horse_id}/care-requests/receipts/{request_id}",
                              "POST /api/horses/{horse_id}/care-requests/{rid}/withdraw",
                              "POST /api/horses/{horse_id}/care-requests/{rid}/cancel",
                              "GET /api/horses/{horse_id}/care-requests/{rid}/messages",
                              "GET /api/horses/{horse_id}/care-requests/{rid}/messages/draft",
                              "POST /api/horses/{horse_id}/care-requests/{rid}/messages",
                              "POST /api/horses/{horse_id}/care-requests/{rid}/end-review",
                              "GET /api/care-requests/review-required"),
           switched_authority="submit, receipts and withdraw: the horse's owner, linked owner record or a minor "
                              "owner's verified guardian (never the minor), on their own requests; with "
                              "CARE_LESSEE_CARE_REQUESTS_ENABLED, also a lessee whose lease in effect grants "
                              "care requests (lease_terms.permits care_request; care change and service only, "
                              "the owner told of each); read: that "
                              "owner side's own requests (and a lessee's request relayed to them), "
                              "barn_scope.is_barn_management, or the horse's "
                              "assigned trainer (leasee_grants.is_assigned_trainer); cancel and messages: "
                              "management or the assigned trainer (the owner side starting a message is held, and "
                              "messages about a lessee's request are held); "
                              "end review of a temporary change and the review-required list: management or "
                              "the assigned trainer",
           switched_writers=("care_owner_requests", "notifications", "messages"),
           on_note="A request records what was asked and nothing else: no plan change, booking or charge. "
                   "A custom service is shown as not quoted. State notices are in-app only. The barn writes to "
                   "the requester through the shared message path; the owner side starting a message waits "
                   "on Communications. A temporary change shows its phase by its own dates; at the end nothing "
                   "goes back or is marked done, and the barn records a review (the care plan changes only "
                   "through its own workflow)."),
    Action("owner_wellness_pulse", "FF-11", ("FF-11-R006",),
           "A dated account of what was recorded about a horse over recent days", HELD,
           reason="Off here. Owners read their horse's recorded care activity on its care page.",
           prerequisites=("environment_switch",), switch="core.care_wellness_pulse",
           switched_routes=_r("GET /api/horses/{horse_id}/wellness-pulse"),
           switched_authority="barn_scope.is_barn_management, the horse's assigned trainer "
                              "(leasee_grants.is_assigned_trainer), or the owner timeline's owner view "
                              "(barn_scope.own_horse_ids: owner, co-owner, guardian, rider or lessee)",
           switched_writers=(),
           on_note="Counts of recorded care, daily checks (by check and recorded status) and provider visits by "
                   "barn day, with the window, the dates and coverage. Never a score, a conclusion from missing "
                   "records, or a record's text."),
    Action("staff_notes", "FF-11", ("FF-11-R005",),
           "Staff notes on a horse, kept outside care notes", HELD,
           reason="Off here. Every care note is the owner's to read; there is no staff-only note yet.",
           prerequisites=("environment_switch",), switch="core.care_staff_notes",
           switched_routes=_r("GET /api/horses/{horse_id}/staff-notes", "POST /api/horses/{horse_id}/staff-notes",
                              "PATCH /api/horses/{horse_id}/staff-notes/{note_id}",
                              "POST /api/horses/{horse_id}/staff-notes/{note_id}/archive"),
           switched_authority="barn_scope.is_barn_staff in the horse's barn (a trainer only on horses assigned to "
                              "them, leasee_grants.is_assigned_trainer), never staff who speak for the horse "
                              "(care_item_instructions.speaks_for_horse) or are listed as its lessee, unless barn "
                              "management; edit and archive: the note's author or barn_scope.is_barn_management",
           switched_writers=("horse_staff_notes",),
           on_note="Founder, 31 Oct 2026 15:21Z: notes held from the owner are written outside care notes. No "
                   "owner, AI, digest, export or provider path reads them. Each note keeps its history."),
    Action("legacy_note_review", "FF-11", ("FF-11-R005",),
           "The barn reviews notes written before owners could read them", HELD,
           reason="Off here. Notes written before the release instant stay under review for the owner side.",
           prerequisites=("environment_switch",), switch="core.care_note_review",
           switched_routes=_r("GET /api/care/legacy-notes", "POST /api/care/legacy-notes/release-all",
                              "POST /api/care/legacy-notes/{kind}/{item_id}/release",
                              "POST /api/care/legacy-notes/{kind}/{item_id}/move",
                              "POST /api/care/legacy-notes/{kind}/{item_id}/resume-move",
                              "POST /api/care/legacy-notes/{kind}/{item_id}/release-claim"),
           switched_authority="barn_scope.is_barn_management in the barn; every action audited before it applies",
           switched_writers=("care_legacy_note_reviews", "horse_staff_notes"),
           on_note="Founder Q4, 31 Oct 2026 18:21Z: release one, release all (the confirmed count is checked "
                   "again), or move a task event's note to a staff note without telling the owner (founder, 1 Nov "
                   "2026 05:14Z); check and alert notes the owner already "
                   "reads are released, never moved. Unreviewed notes release on their own 14 days after "
                   "CARE_NOTES_RELEASE_FROM, which must be set too."),
    Action("recommended_item_instructions", "FF-11", ("FF-11-R003",),
           "Care instructions from a recommended supplement, medication or feed", HELD,
           reason="Off here. A recommendation's care instructions stay on the recommendation; barn staff "
                  "update the horse's care themselves.",
           prerequisites=("environment_switch",), switch="core.care_item_instructions",
           switched_routes=_r("GET /api/horses/{horse_id}/care-item-instructions",
                              "POST /api/care-item-instructions/{instruction_id}/confirm-medication"),
           switched_authority="read: barn staff or the horse's owner or guardian; medication confirmation: "
                              "barn_scope.is_barn_lead; recommendation, purchase and delivery arrive only "
                              "through core.care_item_instructions from Facilities",
           switched_writers=("care_item_instructions",),
           on_note="A supplement or feed takes effect on confirmed delivery; a medication only when management "
                   "or the care lead confirms it. Nothing schedules tasks or writes a dose."),
    Action("owner_update", "FF-11", ("FF-11-R005",), "Human-reviewed owner update", CURRENT,
           _r("POST /api/owner-updates", "PATCH /api/owner-updates/{update_id}",
              "POST /api/owner-updates/{update_id}/submit", "POST /api/owner-updates/{update_id}/approve",
              "POST /api/owner-updates/{update_id}/request-changes",
              "POST /api/owner-updates/{update_id}/publish", "POST /api/owner-updates/{update_id}/archive"),
           "require_capability('owner_update:create|review|publish|archive')", ("owner_updates",)),
    Action("transfer_snapshot_policy", "FF-11", ("FF-11-R001",),
           "Set which care sections a passport transfer hands to a new owner", CURRENT,
           _r("PUT /api/horse-ledger/{horse_id}/owner-visibility-policy",
              "PUT /api/horse-ledger/templates/owner-visibility",
              "POST /api/horse-ledger/templates/owner-visibility/apply",
              "POST /api/editor-commands/care_editor_visibility/save",
              "POST /api/editor-commands/care_editor_visibility_template/save",
              "POST /api/editor-commands/care_editor_visibility_template/apply"),
           "horse_ledger._require_mutator / _require_barn_template_manager: admin or barn_manager",
           ("horse_owner_visibility_policy", "horse_owner_visibility_templates", "horse_ledger_audit")),
    Action("owner_care_publication", "FF-11", ("FF-11-R007", "FF-11-R011"),
           "Publish care changes to the owner as they happen", HELD,
           reason="Held. Owners read their horse's care ledger now; automatic publication of each care "
                  "change needs a publication and receipt contract.",
           prerequisites=("owner_publication_contract", "identity_care_authority")),

    # ---------------- FF-21 tasks ----------------
    Action("task_board_edit", "FF-21", ("FF-21-R001", "FF-21-R003"), "Create or edit a one-off care task", CURRENT,
           _r("POST /api/tasks", "PATCH /api/tasks/{task_id}"),
           "barn_scope.require_barn_staff; with CARE_REASSIGNMENT_ENABLED, PATCH refuses an assignee change "
           "(409 care_reassign_use_route)", ("tasks", "task_events")),
    Action("task_reassign", "FF-21", ("FF-21-R003",), "Reassign a care task", CURRENT,
           _r("POST /api/tasks/{task_id}/reassign"), "barn_scope.require_barn_lead: admin, barn_manager or trainer; "
           "with CARE_REASSIGNMENT_ENABLED, a reason, a current staff assignee and an open task, compare-and-set "
           "and recorded in task_reassignments",
           ("tasks", "task_events", "task_reassignments")),
    Action("task_template_edit", "FF-21", ("FF-21-R002",), "Create or change a recurring care task", CURRENT,
           _r("POST /api/task-templates", "PATCH /api/task-templates/{tpl_id}",
              "DELETE /api/task-templates/{tpl_id}", "POST /api/tasks/materialize"),
           "barn_scope.require_barn_lead: admin, barn_manager or trainer", ("task_templates", "tasks")),
    Action("preview_recurrence", "FF-21", ("FF-21-R002",), "Preview a recurring care task before saving it", HELD,
           reason="Off here. A recurring task is saved as written; check its first occurrences on the board.",
           prerequisites=("environment_switch",), switch="core.care_recurrence",
           switched_routes=_r("POST /api/task-templates/preview"),
           switched_authority="barn_scope.require_barn_lead: admin, barn_manager or trainer; the preview "
                              "writes nothing, and the lane stamps occurrence slots and template revisions",
           switched_writers=("tasks", "task_templates"),
           on_note="A moved occurrence keeps its own date through later template edits."),
    Action("correct_task_outcome", "FF-21", ("FF-21-R005",), "Correct a recorded care task outcome", HELD,
           reason="Off here. A recorded outcome stands as written; void it and record it again if it was wrong.",
           prerequisites=("environment_switch",), switch="core.care_task_outcomes",
           switched_routes=_r("POST /api/tasks/{task_id}/outcome-corrections",
                              "GET /api/tasks/{task_id}/outcome-corrections"),
           switched_authority="barn_scope.require_barn_staff to read; to correct, the person who recorded the "
                              "outcome or barn_scope.is_barn_lead; a medication task's dose: "
                              "dose_corrections.require_corrector (C59: the recorder within 24 hours or barn "
                              "management, reason always)",
           switched_writers=("task_outcome_corrections", "task_completions", "tasks", "task_events"),
           on_note="A correction appends to the record: the original outcome and evidence stay, and no side "
                   "effect runs again."),
    Action("ai_care_handoff", "FF-21", ("FF-21-R010",), "Record a reviewed AI capture into the daily-care log",
           CURRENT,
           _r("POST /api/editor-commands/ai_care_handoff/record"),
           "ai_care_handoffs: the reviewing actor's current authority over the AI draft and horse",
           ("horse_daily_check_logs", "horse_ledger_audit", "horse_ledger_alerts", "horse_ledger_alert_events")),
    Action("ai_barn_walk_care_observation", "FF-21", ("FF-21-R010",),
           "Record or dismiss a care observation proposed from barn walk notes (FF-38-R011 B2)", HELD,
           reason="Off here. Daily checks are recorded on the horse's care page as usual.",
           prerequisites=("environment_switch",), switch="core.ai_barn_walk",
           switched_routes=_r("GET /api/ai/barn-walk/capabilities", "GET /api/ai/barn-walk/jobs/{job_id}/observations",
                              "POST /api/ai/barn-walk/proposals", "GET /api/ai/barn-walk/proposals",
                              "POST /api/ai/barn-walk/proposals/{proposal}/record",
                              "POST /api/ai/barn-walk/proposals/{proposal}/dismiss"),
           switched_authority="ai_barn_walk: barn staff propose from their own walk notes for a horse they may read; "
                              "only a care editor (recovery_care_editors.MANAGERS: admin or barn manager, the ledger's "
                              "mutator gate) records it, choosing ok or needs attention, through the horse ledger's "
                              "daily-check writer, or dismisses it with a reason. Barn owners are deliberately out: "
                              "the ledger's daily-check creator roles exclude them",
           switched_writers=("ai_barn_walk_care_proposals", "horse_daily_check_logs", "horse_ledger_audit",
                             "horse_ledger_alerts", "horse_ledger_alert_events"),
           on_note="A proposal is not a care record: no owner view, digest, alert or AI context sees it until a care "
                   "editor records it. A dismissed proposal stays, for staff only, with who dismissed it and why."),

    # ---------------- FF-41 incidents ----------------
    Action("incident", "FF-41", ("FF-41-R001", "FF-41-R003", "FF-41-R006"),
           "Report, escalate, preserve and resolve an incident", CURRENT,
           _r("POST /api/incidents", "POST /api/incidents/{incident_id}/escalate",
              "POST /api/incidents/{incident_id}/evidence", "POST /api/incidents/{incident_id}/preserve",
              "POST /api/incidents/{incident_id}/resolve",
              "POST /api/editor-commands/care_editor_incident/escalate",
              "POST /api/editor-commands/care_editor_incident/evidence",
              "POST /api/editor-commands/care_editor_incident/preserve",
              "POST /api/editor-commands/care_editor_incident/resolve"),
           "report: any signed-in barn member; escalate and evidence: staff (incident:escalate, "
           "incident:evidence); resolve and preserve: admin, barn_manager or trainer (incident:resolve). "
           "Someone a horse's owner removed reads and acts on none of that horse's incidents, and may still "
           "report one (FD-27)",
           ("incidents", "incident_evidence", "notifications")),
    Action("incident_care_exception", "FF-41", ("FF-41-R002",),
           "Record the care an incident stopped as not done, with the reason", CURRENT,
           _r("POST /api/incidents/{incident_id}/care-exceptions",
              "POST /api/editor-commands/care_editor_incident/care_exception"),
           "barn staff, under their own task authority, on an incident they may read (FD-27); never records the "
           "care as done or changes a plan",
           ("incident_care_exceptions", "task_completions", "tasks", "task_events")),
    Action("safety_stop", "FF-41", ("FF-41-R002",), "Raise or lift a safety stop", CURRENT,
           _r("POST /api/lessons/{lesson_id}/safety-stop", "POST /api/safety-stops/{stop_id}/lift",
              "POST /api/editor-commands/safety_stop_lift/lift"),
           "require_capability('safety_stop:raise|lift')", ("safety_stops", "lessons")),
    Action("specialist_incident_reports", "FF-41", ("FF-41-R005",),
           "Biosecurity, fire, weather and evacuation reports", HELD,
           reason="Deferred (G9). Record these as ordinary incidents; the specialist workflows and "
                  "regulatory handoffs are not launched here.",
           prerequisites=("specialist_incident_stage", "qualified_incident_policy", "environment_switch"),
           switch="core.specialist_incidents",
           switched_routes=_r("POST /api/specialist-incidents", "GET /api/specialist-incidents/{report_id}",
                              "GET /api/incidents/{incident_id}/specialist-reports",
                              "POST /api/specialist-incidents/{report_id}/observations",
                              "POST /api/specialist-incidents/{report_id}/performed-moves",
                              "POST /api/specialist-incidents/{report_id}/instructions",
                              "POST /api/specialist-incidents/{report_id}/planned-moves",
                              "POST /api/specialist-incidents/{report_id}/handoff"),
           switched_authority="require_capability('incident:evidence') to report, observe and record moves; "
                              "'incident:resolve' for instructions, planned moves and handoffs; providers refused",
           switched_writers=("specialist_incident_reports",),
           on_note="Turned on here for testing. The G9 stage decision and a named qualified incident policy are "
                   "still not recorded; nothing here is a clearance or a filing."),
)

_BY_ID = {a.id: a for a in ACTIONS}


def action(action_id: str) -> Action:
    return _BY_ID[action_id]


def state(row: Action, env: Optional[Mapping[str, str]] = None) -> str:
    """The row's state in this environment: a switched lane is current while on."""
    if row.switch and importlib.import_module(row.switch).enabled(env):
        return CURRENT
    return row.state


def classified_routes(env: Optional[Mapping[str, str]] = None) -> Dict[Tuple[str, str], str]:
    """Every (method, path) a current row claims here, mapped to its row id."""
    out: Dict[Tuple[str, str], str] = {}
    for row in ACTIONS:
        routes = row.switched_routes if row.switch and state(row, env) == CURRENT else row.routes
        for route in routes:
            out[route] = row.id
    return out


def operator_view(family: Optional[str] = None, env: Optional[Mapping[str, str]] = None) -> Dict[str, object]:
    """What an operator may see: each lane, whether it is available, and why not."""
    rows: List[Dict[str, object]] = []
    for row in ACTIONS:
        if family and row.family != family:
            continue
        live = state(row, env)
        item: Dict[str, object] = {"id": row.id, "family": row.family, "requirements": list(row.requirements),
                                   "label": row.label, "state": live}
        if live == CURRENT and row.on_note:
            item["note"] = row.on_note
        if live == HELD:
            item["reason"] = row.reason
            item["prerequisites"] = [{"id": p, "label": PREREQUISITES[p].label, "owner": PREREQUISITES[p].owner}
                                     for p in row.prerequisites]
        rows.append(item)
    return {"families": [{"id": k, "name": v} for k, v in FAMILIES.items() if not family or k == family],
            "note": "Available means the lane is in service. Each action still checks the person's own "
                    "role and the horse before it saves anything.",
            "actions": rows}
