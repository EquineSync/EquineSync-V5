"""Care source gaps and release boundaries (FF-08/09/10/11-R011).

One row per Care action. A ``current`` row names the mounted route(s) it runs
under today, the existing authority check on that route and the collections
it writes. A ``held`` row names the exact prerequisite that keeps the lane
unavailable and the operator-facing reason. Holding a lane never blocks an
unrelated current action.

This module describes source; it grants nothing. A current row adds no
permission beyond its route's own check, and nothing here enables a held row.
``tests/test_care_capability_matrix.py`` compares the rows with the mounted
app, so a new Care writer cannot ship without being classified here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

CURRENT = "current"
HELD = "held"
FAMILIES = {
    "FF-08": "Horse care plans, care ledger and instruction changes",
    "FF-09": "Daily care, preparation, feed, turnout and exceptions",
    "FF-10": "Clinical orders, medication, provider visits and wellness",
    "FF-11": "Owner care requests, updates and owner-visible care",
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
    Prerequisite("preparation_contract",
                 "A preparation record kept separate from administration, with qualification scope", "Care"),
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
              "POST /api/editor-commands/care_editor_plan_change/save"),
           "horse_ledger._require_mutator (horse in scope, plan editor role)",
           ("care_plan_changes", "horse_care_profiles", "owner_updates")),
    Action("care_profile_edit", "FF-08", ("FF-08-R001", "FF-08-R002"), "Edit the horse care profile", CURRENT,
           _r("PATCH /api/horse-ledger/{horse_id}/care-profile",
              "POST /api/editor-commands/care_editor_profile/save",
              "POST /api/editor-commands/care_editor_passport/save",
              "POST /api/editor-commands/care_editor_emergency/save",
              "POST /api/editor-commands/care_editor_correction/save",
              "POST /api/editor-commands/care_editor_reconcile/merge"),
           "horse_ledger._require_mutator", ("horse_care_profiles", "horse_passports")),
    Action("care_equipment", "FF-08", ("FF-08-R001",), "Record horse equipment and gear", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/equipment",
              "PATCH /api/horse-ledger/{horse_id}/equipment/{equipment_id}",
              "POST /api/editor-commands/care_editor_equipment/create",
              "POST /api/editor-commands/care_editor_equipment/update"),
           "horse_ledger._require_mutator", ("horse_equipment",)),
    Action("legacy_meal_schedule", "FF-08", ("FF-08-R001",), "Put a horse on or off a barn meal", CURRENT,
           _r("PUT /api/horses/{horse_id}/feed/{feed_template_id}"),
           "barn_scope.require_barn_lead", ("task_templates", "tasks")),
    Action("task_template_edit", "FF-08", ("FF-08-R001", "FF-08-R004"), "Create or change a recurring care task",
           CURRENT,
           _r("POST /api/task-templates", "PATCH /api/task-templates/{tpl_id}",
              "DELETE /api/task-templates/{tpl_id}", "POST /api/tasks/materialize"),
           "barn_scope.require_barn_lead", ("task_templates", "tasks")),
    Action("stall_rest", "FF-08", ("FF-08-R004",), "Start or end a temporary stall rest", CURRENT,
           _r("POST /api/horses/{horse_id}/stall-rest", "POST /api/horses/{horse_id}/stall-rest/end",
              "POST /api/editor-commands/care_editor_stall_start/start",
              "POST /api/editor-commands/care_editor_stall_end/end"),
           "require_capability('stall_rest:manage')", ("stall_rest_orders",)),
    Action("versioned_hay_instruction", "FF-08", ("FF-08-R001", "FF-08-R003", "FF-08-R010"),
           "Assign a versioned hay instruction", HELD,
           reason="Not active: it waits for positive Care authority and for every writer that can "
                  "change the same meal to take part in one transaction. Plan changes and the meal schedule "
                  "keep working.",
           prerequisites=("identity_care_authority", "native_transaction_readiness",
                          "producer_source_retirement", "horse_move_participation")),
    Action("instruction_revision", "FF-08", ("FF-08-R003", "FF-08-R004"),
           "Revise, replace or retire a versioned instruction", HELD,
           reason="Not built yet. A new assignment is the only versioned change planned; revision and "
                  "retirement need their own participating writer.",
           prerequisites=("instruction_revision_writer", "identity_care_authority")),
    Action("ai_checklist_lane", "FF-08", ("FF-08-R007",), "Accept an AI-proposed care checklist", HELD,
           reason="Held. AI proposals stay drafts for human review; no AI checklist changes a care plan.",
           prerequisites=("identity_care_authority", "clinical_qualification_policy")),

    # ---------------- FF-09 daily care ----------------
    Action("task_outcome", "FF-09", ("FF-09-R001", "FF-09-R003", "FF-09-R004"),
           "Record a care task outcome", CURRENT,
           _r("POST /api/tasks", "PATCH /api/tasks/{task_id}", "POST /api/tasks/{task_id}/complete",
              "POST /api/tasks/bulk-complete", "POST /api/tasks/{task_id}/skip",
              "POST /api/tasks/{task_id}/void", "POST /api/feed-tasks/{task_id}/complete"),
           "barn_scope.require_barn_staff (legacy feed tasks: barn scope, no provider writes)",
           ("tasks", "task_events", "feed_tasks")),
    Action("task_reassign", "FF-09", ("FF-09-R007",), "Reassign a care task", CURRENT,
           _r("POST /api/tasks/{task_id}/reassign"), "barn_scope.require_barn_lead", ("tasks", "task_events")),
    Action("daily_check", "FF-09", ("FF-09-R003", "FF-09-R005"), "Record or amend a daily check", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/daily-checks",
              "PATCH /api/horse-ledger/{horse_id}/daily-checks/{check_id}",
              "PATCH /api/horse-ledger/{horse_id}/alerts/{alert_id}",
              "POST /api/editor-commands/care_editor_alert_close/close"),
           "horse_ledger._require_check_creator / _require_check_amender",
           ("horse_daily_check_logs", "horse_ledger_alerts", "horse_ledger_alert_events")),
    Action("missed_care", "FF-09", ("FF-09-R007",), "Acknowledge missed care", CURRENT,
           _r("POST /api/care/missed/sweep", "POST /api/care/missed/{miss_id}/acknowledge",
              "POST /api/editor-commands/care_editor_miss/acknowledge"),
           "require_capability('care:acknowledge_miss')", ("care_misses",)),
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
              "POST /api/community-help/editor-commands/care_editor_community_task/report"),
           "community_help: opted-in active member to report or alert; reviewer role to decide; "
           "require_capability('barn:manage') for facility settings and escalation runs",
           ("community_help_settings", "community_help_reports", "community_help_alerts", "tasks")),
    Action("record_preparation", "FF-09", ("FF-09-R002",), "Record a feed or supplement preparation", HELD,
           reason="Not available yet. Preparation will be its own record and never counts as feeding or "
                  "administration; task outcomes keep working.",
           prerequisites=("preparation_contract",)),
    Action("need_help_and_escalation", "FF-09", ("FF-09-R006",),
           "Ask for help or escalate a care exception", HELD,
           reason="Not configured. Need help stays off, and escalation needs a named recipient and channel. "
                  "Record the exception and contact your manager directly.",
           prerequisites=("help_escalation_configuration", "communications_receipt_contract")),
    Action("legacy_detailed_checklists", "FF-09", ("FF-09-R011",),
           "Use the legacy detailed barn checklists", HELD,
           reason="Held. These checklist details come from an older design that the adopted Care design does "
                  "not carry; daily checks and task outcomes cover current work.",
           prerequisites=("legacy_detail_source",)),

    # ---------------- FF-10 clinical ----------------
    Action("medication_order", "FF-10", ("FF-10-R001",), "Record a medication order", CURRENT,
           _r("POST /api/medications"),
           "care._require_horse (horse in scope); barn staff only for barn-wide medication",
           ("medications",)),
    Action("medication_administration", "FF-10", ("FF-10-R002", "FF-10-R003"),
           "Log, amend or void a medication administration", CURRENT,
           _r("POST /api/medication-logs", "PATCH /api/medication-logs/{log_id}",
              "POST /api/medication-logs/{log_id}/void"),
           "care._require_medication; amend/void: care._require_med_log_amender", ("medication_logs",)),
    Action("clinical_records", "FF-10", ("FF-10-R003", "FF-10-R007"), "Record vet visits, injuries and wellness",
           CURRENT,
           _r("POST /api/vet-records", "POST /api/injuries", "POST /api/wellness"),
           "care._require_horse (horse in scope, no provider writes)",
           ("vet_records", "injuries", "wellness")),
    Action("provider_assignment", "FF-10", ("FF-10-R004",), "Assign providers to a horse", CURRENT,
           _r("POST /api/horse-ledger/{horse_id}/service-providers",
              "POST /api/horse-ledger/{horse_id}/provider-assignments",
              "PATCH /api/horse-ledger/{horse_id}/provider-assignments/{assignment_id}",
              "POST /api/editor-commands/care_editor_assignment/create",
              "POST /api/editor-commands/care_editor_assignment/update",
              "POST /api/editor-commands/care_editor_provider/create"),
           "horse_ledger._require_mutator", ("service_providers", "horse_provider_assignments")),
    Action("provider_care_schedule", "FF-10", ("FF-10-R006",), "Provider care schedules and reminders", CURRENT,
           _r("POST /api/service-provider/care-schedules",
              "PATCH /api/service-provider/care-schedules/{schedule_id}",
              "DELETE /api/service-provider/care-schedules/{schedule_id}",
              "POST /api/service-provider/care-schedules/{schedule_id}/serviced",
              "POST /api/me/care-reminders/{schedule_id}/mute",
              "POST /api/me/care-reminders/{schedule_id}/unmute",
              "POST /api/admin/care-reminders/run"),
           "provider_entitlements.require_provider_capability + require_provider_horse_access",
           ("provider_care_schedules",)),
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
           "owner: horse in owner scope; review: barn management", ("service_requests",)),
    Action("owner_update", "FF-11", ("FF-11-R005",), "Human-reviewed owner update", CURRENT,
           _r("POST /api/owner-updates", "PATCH /api/owner-updates/{update_id}",
              "POST /api/owner-updates/{update_id}/submit", "POST /api/owner-updates/{update_id}/approve",
              "POST /api/owner-updates/{update_id}/request-changes",
              "POST /api/owner-updates/{update_id}/publish", "POST /api/owner-updates/{update_id}/archive"),
           "require_capability('owner_update:create|review|publish|archive')", ("owner_updates",)),
    Action("owner_visibility", "FF-11", ("FF-11-R001",), "Set what an owner sees", CURRENT,
           _r("PUT /api/horse-ledger/{horse_id}/owner-visibility-policy",
              "PUT /api/horse-ledger/templates/owner-visibility",
              "POST /api/horse-ledger/templates/owner-visibility/apply",
              "POST /api/editor-commands/care_editor_visibility/save",
              "POST /api/editor-commands/care_editor_visibility_template/save",
              "POST /api/editor-commands/care_editor_visibility_template/apply"),
           "horse_ledger._require_mutator / _require_barn_template_manager",
           ("horse_owner_visibility_policy", "horse_owner_visibility_templates")),
    Action("owner_care_publication", "FF-11", ("FF-11-R007", "FF-11-R011"),
           "Publish care changes to the owner as they happen", HELD,
           reason="Held. Owners see their permitted care view now; automatic publication of care changes "
                  "needs a publication and receipt contract.",
           prerequisites=("owner_publication_contract", "identity_care_authority")),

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
           "require_capability('incident:escalate|evidence|resolve'); report: authenticated barn member",
           ("incidents",)),
    Action("safety_stop", "FF-41", ("FF-41-R002",), "Raise or lift a safety stop", CURRENT,
           _r("POST /api/lessons/{lesson_id}/safety-stop", "POST /api/safety-stops/{stop_id}/lift"),
           "require_capability('safety_stop:raise|lift')", ("safety_stops", "lessons")),
    Action("specialist_incident_reports", "FF-41", ("FF-41-R005",),
           "Biosecurity, fire, weather and evacuation reports", HELD,
           reason="Deferred (G9). Record these as ordinary incidents; the specialist workflows and "
                  "regulatory handoffs are not launched.",
           prerequisites=("specialist_incident_stage", "qualified_incident_policy")),
)

_BY_ID = {a.id: a for a in ACTIONS}


def action(action_id: str) -> Action:
    return _BY_ID[action_id]


def classified_routes() -> Dict[Tuple[str, str], str]:
    """Every (method, path) a current row claims, mapped to its row id."""
    out: Dict[Tuple[str, str], str] = {}
    for row in ACTIONS:
        for route in row.routes:
            out[route] = row.id
    return out


def operator_view(family: Optional[str] = None) -> Dict[str, object]:
    """What an operator may see: each lane, whether it is available, and why not."""
    rows: List[Dict[str, object]] = []
    for row in ACTIONS:
        if family and row.family != family:
            continue
        item: Dict[str, object] = {"id": row.id, "family": row.family, "requirements": list(row.requirements),
                                   "label": row.label, "state": row.state}
        if row.state == HELD:
            item["reason"] = row.reason
            item["prerequisites"] = [{"id": p, "label": PREREQUISITES[p].label, "owner": PREREQUISITES[p].owner}
                                     for p in row.prerequisites]
        rows.append(item)
    return {"families": [{"id": k, "name": v} for k, v in FAMILIES.items() if not family or k == family],
            "actions": rows}
