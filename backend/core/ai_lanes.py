"""Named AI lane registry and truthful availability (FF-38-R001, R007-R011).

Every admitted lane binds its task, source/data classes, tools, output schema,
reviewer, permitted effect, provider/model, budget and release stage. Role
and source sets are read from the modules that enforce them, so this registry
cannot claim more than the server allows.

Lanes that are only retained design (scheduling, anomaly and financial
explanation, health score, and the historical assistant families) are listed
in NOT_ADMITTED with the component each one is missing. They have no route,
no tool and no effect, and the availability read never returns them.
Switch: ``AI_FEATURES`` must name ``lane_registry`` for ``GET /ai/lanes``.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

# FF-38-R009: decisions no AI lane may make or record; settlement and adverse
# action are FF-38-R008's. Each admitted lane's effect is checked against this
# list by tests.
RESERVED_DECISIONS = (
    "diagnosis", "treatment_or_dose_change", "safeguarding_adjudication",
    "identity_or_ownership_resolution", "legal_act", "liability_decision",
    "payment_or_debt_decision", "settlement_decision", "adverse_action",
    "message_send", "access_control_change", "schedule_change", "health_score",
)
# The only lanes that may reach a reserved decision, and how. Each lane declares what it
# reaches in "reaches_reserved"; tests pin this table exactly, so widening it is a reviewed
# change here, never a new effect name that happens not to match.
RESERVED_EXCEPTIONS = {
    "lesson_schedule_proposal": {
        "schedule_change": ("Only through the lesson's own teaching trainer's one confirmation (confirm_apply) after the full "
                            "guardian, arena and participant recheck, with no override; the move is the scheduling route's "
                            "own write, recorded as AI-proposed and trainer-applied (founder A23, 27 Oct 2026; FF-38-R007)."),
    },
}

PROVIDER = "openai"
SHARED_DAILY_BUDGET = "ai_usage_daily (per barn): jobs, estimated tokens, source bytes"


def _admitted() -> List[Dict[str, Any]]:
    from routes import ai_assistant as policy
    from services.ai_draft_extractor import AI_SOURCE_TYPES
    from core import billing_responsibility as br
    from core.recovery_care_editors import MANAGERS
    from core.permissions import CAPABILITIES
    from core import ai_day_plan, ai_horse_week, ai_lesson_prep, ai_owner_update_draft, ai_shift_changes
    from core import ai_barn_walk, ai_equipment_comparison, ai_incident_draft, ai_owner_message, ai_practice_checklist, ai_training_log

    draft_types = sorted(AI_SOURCE_TYPES - {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}
                         - (set() if ai_barn_walk.enabled() else {ai_barn_walk.SOURCE_TYPE}))  # B2 walk notes only while switched on
    return [
        {"id": "draft_extraction", "label": "Draft extraction",
         "task": "Read one pasted text or uploaded source and propose draft fields with review questions.",
         "source_types": draft_types, "tools": [], "output_schema": "draft-only JSON per source type",
         "reviewer": "the person who created the draft", "roles": sorted(policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_draft_only", "release_stage": "pilot", "activation": "provider",
         "manual_path": None, "entry": "/ai-automation"},
        {"id": "inventory_supply", "label": "Reviewed inventory save",
         "task": "Save reviewed inventory candidates as new inventory records. Quantity stays unknown unless the reviewer verified it.",
         "source_types": sorted(policy.AI_OFFICIAL_SAVE_SOURCE_TYPES["inventory_supply"]), "tools": [],
         "output_schema": "OfficialSaveIn items", "reviewer": "the drafting staff member, item by item",
         "roles": sorted(policy.AI_OFFICIAL_SAVE_LANE_ROLES["inventory_supply"]),
         "effect": "create_reviewed_inventory_records", "release_stage": "pilot", "activation": "review_only",
         "manual_path": "/inventory", "entry": "/ai-automation"},
        {"id": "work_task_repair", "label": "Reviewed work ticket save",
         "task": "Save reviewed work, task and repair candidates as open tickets. A ticket never records that work was done.",
         "source_types": sorted(policy.AI_OFFICIAL_SAVE_SOURCE_TYPES["work_task_repair"]), "tools": [],
         "output_schema": "OfficialSaveIn items", "reviewer": "the drafting staff member, item by item",
         "roles": sorted(policy.AI_OFFICIAL_SAVE_LANE_ROLES["work_task_repair"]),
         "effect": "create_open_work_tickets", "release_stage": "pilot", "activation": "review_only",
         "manual_path": "/today", "entry": "/ai-automation"},
        {"id": "billing_invoice_preparation", "label": "AI Invoice Drafts",
         "task": "Suggest descriptions and questions for selected recorded services; the issuer reviews rates and billability.",
         "source_types": ["billing_context"], "tools": [], "output_schema": "draft_billing_lines",
         "reviewer": "an adult facility invoice issuer", "roles": sorted(br.ISSUER_ROLES),
         "effect": "unsent_invoice_drafts_only", "release_stage": "staging", "activation": "AI_BILLING_DRAFTS_ENABLED",
         "manual_path": "/billing", "entry": "/billing"},
        {"id": "care_checklist", "label": "Care checklist proposal",
         "task": "Propose a private checklist from a horse's recorded care sources and photos.",
         "source_types": ["care_checklist", "care_evidence"], "tools": [], "output_schema": "care checklist proposal",
         "reviewer": "a care editor for that horse", "roles": sorted(MANAGERS & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "pilot", "activation": "provider",
         "manual_path": "/horses", "entry": "horse Care tab"},
        {"id": "shift_briefing", "label": "Shift briefing draft",
         "task": "Summarize selected recorded shift handoffs and their open tasks into short points, each citing its sources.",
         "source_types": ["shift_briefing"], "tools": [], "output_schema": "shift briefing points with source IDs",
         "reviewer": "the manager who asked, privately", "roles": sorted(CAPABILITIES["staff:read"] & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "FACILITY_FEATURES=shift_briefing",
         "manual_path": "/handoff-reports", "entry": "/handoff-reports"},
        # FF-38-R011, Barn Operations package B1 (founder B20/B23, 27 Oct 2026).
        {"id": "day_plan_summary", "label": "Today's day plan",
         "task": "Summarize today's open tasks, missed care, stall rest and handoffs into short points, each citing its records. Grooms get their own assigned tasks only.",
         "source_types": ["cited_summary"], "tools": [], "output_schema": "summary points with source IDs",
         "reviewer": "the reader, privately", "roles": sorted(ai_day_plan.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_day_plan.FEATURE,
         "manual_path": "/today", "entry": "/today"},
        # FF-38-R011, Barn Operations package B4 (founder B20, 27 Oct 2026).
        {"id": "shift_changes_summary", "label": "Feed and turnout changes since yesterday",
         "task": "Summarize the recorded feed, hay and turnout changes since the start of yesterday (care-plan versions, profile edits, meal switches, turnout and stall plan changes) into short points, each citing its record. No feeding advice.",
         "source_types": ["cited_summary"], "tools": [], "output_schema": "summary points with source IDs",
         "reviewer": "the reader, privately", "roles": sorted(ai_shift_changes.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_shift_changes.FEATURE,
         "manual_path": "/today", "entry": "/today"},
        # FF-38-R011, Trainer package T1 (founder B20/B21, 27 Oct 2026).
        {"id": "lesson_prep_summary", "label": "Lesson prep note",
         "task": "Summarize one lesson's records (the lesson, the horse's care flags and recent work, the rider's goals and earlier lessons) into short points, each citing its records. A minor rider's name is withheld.",
         "source_types": ["cited_summary"], "tools": [], "output_schema": "summary points with source IDs",
         "reviewer": "the trainer who asked, privately", "roles": sorted(ai_lesson_prep.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_lesson_prep.FEATURE,
         "manual_path": "/lessons", "entry": "/lessons"},
        # FF-16-R003 (founder C88, 4 Nov 2026).
        {"id": "lesson_checklist_draft", "label": "Practice checklist draft",
         "task": "Draft up to eight practice checklist items for one lesson's rider from the recorded lesson and the notes or goals the trainer picks, each citing its records. A young rider's name is withheld. No safety, suitability, readiness or workload judgement.",
         "source_types": ["cited_summary"], "tools": [], "output_schema": "summary points with source IDs",
         "reviewer": "the trainer, who edits and confirms each item", "roles": sorted(ai_practice_checklist.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_practice_checklist.FEATURE,
         "manual_path": "/lessons", "entry": "/lessons"},
        # FF-38-R011, Trainer package T2 (founder B20, 27 Oct 2026).
        {"id": "training_log_draft", "label": "Training log from your words",
         "task": "Turn the trainer's typed or dictated words about one session into the training form's text fields (date, discipline, exercises, notes, homework). A young rider's name is withheld. Never a rating, safety stop, suitability or owner sharing.",
         "source_types": ["training_log"], "tools": [], "output_schema": "training form text fields",
         "reviewer": "the trainer, who saves the form", "roles": sorted(ai_training_log.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "form_prefill_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_training_log.FEATURE,
         "manual_path": "/training", "entry": "/training"},
        # FF-38-R011, Trainer package T3 (founder B20, 27 Oct 2026).
        {"id": "owner_update_draft", "label": "Owner update draft",
         "task": "Draft a plain-language owner update from the trainer's owner-visible training this week for one horse, each point citing its logs, using only what the owner already sees. A young rider's name is withheld.",
         "source_types": ["cited_summary"], "tools": [], "output_schema": "summary points with source IDs",
         "reviewer": "the trainer, who saves a draft in the owner update composer", "roles": sorted(ai_owner_update_draft.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_owner_update_draft.FEATURE,
         "manual_path": "/horses", "entry": "/horses"},
        # FF-38-R007, Trainer package T4 (founder A23, lead 31 Oct 2026): the AI proposes, the lesson's own trainer applies.
        {"id": "lesson_schedule_proposal", "label": "Lesson schedule proposal",
         "task": "Turn a schedule note into a proposed new time for one lesson, offer up to three other clear times from the trainer's own openings, and let the lesson's own trainer apply one after a full guardian, arena and participant recheck. Nothing is sent.",
         "source_types": ["lesson_schedule"], "tools": [], "output_schema": "schedule candidates; options as reviewed selections",
         "reviewer": "the lesson's own trainer, who applies with one confirmation", "roles": ["trainer"],
         "effect": "proposal_applied_by_trainer_after_recheck", "reaches_reserved": ["schedule_change"], "release_stage": "staging",
         "activation": "AI_FEATURES=assistant_lesson_schedule", "manual_path": "/lessons", "entry": "/lessons"},
        # FF-38-R011, Barn Operations package B3 (founder B20, 27 Oct 2026).
        {"id": "incident_report_draft", "label": "Incident report from your description",
         "task": "Turn the person's description of an incident into the incident form (type, title, when, and what happened, where and who). A young rider's name is withheld. Never severity, blame, follow-up or escalation.",
         "source_types": ["incident_report"], "tools": [], "output_schema": "incident form fields",
         "reviewer": "the person filing, who submits the form", "roles": sorted(policy.AI_OFFICIAL_SAVE_ALLOWED_ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "form_prefill_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_incident_draft.FEATURE,
         "manual_path": "/incidents", "entry": "/incidents"},
        # FF-38-R011, Owner package O1 (founder B20/B25/B26c, 27 Oct 2026).
        {"id": "horse_week_summary", "label": "Your horse's week",
         "task": "Summarize the last seven days of what the owner already sees about their horse (shared training, published updates, owner-safe health sections, document titles) into short points, each citing its records, with a not-medical-advice notice.",
         "source_types": ["cited_summary"], "tools": [], "output_schema": "summary points with source IDs and health-record marks",
         "reviewer": "the owner who asked, privately", "roles": sorted(ai_horse_week.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_horse_week.FEATURE,
         "manual_path": "/owner", "entry": "owner horse care ledger"},
        # FF-38-R011, Owner package O2 (founder B20, 27 Oct 2026); coverage = O1's (founder, 31 Oct 2026 13:40Z).
        {"id": "owner_message_draft", "label": "Message draft from your words",
         "task": "Turn the owner's own words into a message draft (subject and body) to their trainer or barn, in their voice. A young rider's name is withheld. Never recipients, a send, a payment promise or consent.",
         "source_types": ["owner_message"], "tools": [], "output_schema": "message subject and body",
         "reviewer": "the owner, who edits and sends from the compose box", "roles": sorted(ai_owner_message.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "form_prefill_only", "release_stage": "staging", "activation": "AI_FEATURES=" + ai_owner_message.FEATURE,
         "manual_path": "/messaging", "entry": "/messaging"},
        {"id": "agreement_explanation", "label": "Agreement explanation (a review aid, not legal advice)",
         "task": "Explain one stored agreement text version in plain language; every point cites its paragraphs and the version's id and hash.",
         "source_types": ["agreement_explanation"], "tools": [], "output_schema": "explanation points with paragraph IDs",
         "reviewer": "the reader who asked, privately; the stored text stays the agreement",
         # Managers, and any AI-drafting role as a party to a request (founder 28 Oct 2026).
         "roles": sorted(policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "AI_FEATURES=agreement_explanation",
         "manual_path": "/forms-signatures", "entry": "/forms-signatures"},
        {"id": "equipment_comparison", "label": "Equipment comparison for a tack setup",
         "task": "Compare equipment the person may use for a stated need while building a horse's setup; every point cites the items, with their location, condition and loan status. A person checks fit.",
         "source_types": ["equipment_comparison"], "tools": [], "output_schema": "comparison points with item source IDs",
         "reviewer": "the person building the setup, privately", "roles": sorted(ai_equipment_comparison.ROLES & policy.AI_DRAFT_ALLOWED_ROLES),
         "effect": "private_review_only", "release_stage": "staging", "activation": "FACILITY_FEATURES=equipment_comparison,tack_setups",
         "manual_path": "/equipment", "entry": "/horses"},
    ]


def _family(id_, label, missing, *, scope="historical_assistant_family"):
    return {"id": id_, "label": label, "scope": scope, "state": "not_materialized",
            "missing": missing, "effects": [], "tools": []}


_NO_PACKAGE = "named use-case package: task, data, tools, output, reviewer and effect contract"

# FF-38-R007/R008/R009/R011: retained design, not lanes. Nothing here has a
# route, a tool or an effect; a provider key or a shared chat surface enables
# none of them.
NOT_ADMITTED = (
    _family("scheduling_assistance", "Scheduling assistance",
            "proposal-to-participant-acceptance and resource-conflict flow", scope="governed_design_g9"),
    _family("anomaly_signals", "Anomaly signals", "review-signal contract with an owning domain reviewer", scope="governed_design_g9"),
    _family("financial_explanation", "Financial summary explanation",
            "estimate/liability/invoice/payment evidence binding from Finance", scope="governed_design_g9"),
    _family("health_score", "Health score proposal", "separately scoped review-only lane; no clinical save tool", scope="future_review_only"),
    # FF-38-R011: the Trainer, Barn Operations and Owner packages are approved
    # (founder B20, 27 Oct 2026, docs/AI_ASSISTANT_PACKAGES.md). Each use case
    # becomes its own lane above as it is built; the family itself never does.
    _family("trainer_assistant", "Trainer Assistant", "every approved use case is built (T1 is lesson_prep_summary, T2 is training_log_draft, T3 is owner_update_draft, T4 is lesson_schedule_proposal)"),
    _family("barn_operations_assistant", "Barn Operations Assistant", "every approved use case is built (B1 is day_plan_summary, B2 is barn_walk notes on draft_extraction, B3 is incident_report_draft, B4 is shift_changes_summary)"),
    _family("staff_barn_walk_assistant", "Staff Barn Walk Assistant",
            "replaced by Barn Operations B2 (founder B24, 27 Oct 2026): barn_walk notes on draft_extraction, work_task_repair and inventory_supply, with care observations proposed to a care editor (core/ai_barn_walk.py); native voice capture (FF-48-R002)"),
    _family("rider_assistant", "Rider Assistant", _NO_PACKAGE),
    _family("document_intelligence_assistant", "Document Intelligence Assistant", _NO_PACKAGE),
    _family("horse_intelligence", "Horse Intelligence", _NO_PACKAGE),
    _family("owner_assistant", "Owner Assistant", "every approved use case is built (O1 is horse_week_summary, O2 is owner_message_draft); O3 stays out (G9)"),
    _family("provider_assistant", "Provider Assistant", _NO_PACKAGE),
    _family("guardian_assistant", "Guardian Assistant", _NO_PACKAGE),
    _family("business_assistant", "Business Assistant", _NO_PACKAGE),
    _family("marketplace_assistant", "Marketplace Assistant", _NO_PACKAGE),
    _family("support_assistant", "Support Assistant", _NO_PACKAGE),
    _family("platform_assistant", "Platform Assistant", _NO_PACKAGE),
    _family("founder_executive", "Founder Executive", _NO_PACKAGE),
    _family("search_assistant", "Search Assistant", _NO_PACKAGE),
    _family("safety_assistant", "Safety Assistant", _NO_PACKAGE),
)

# FF-38-R010: role labels route only to admitted lanes (role_experiences()).
# Named actions that are not built (equipment comparison, lesson prep,
# schedule proposals) are absent, not shown. The shift briefing (FF-22-R006)
# and the agreement explanation (FF-30-R012) are admitted above, each behind
# its own switch.


def _device(id_, requirement, missing, *, state="not_built"):
    return {"id": id_, "requirement": requirement, "state": state, "missing": missing}


# FF-48-R001: one independent record per device capability, never a single
# device flag. Approving one capability activates none of the others. The iOS
# shell asks only for the microphone and on-device speech, for foreground
# dictation; it ships no location, health or watch code, and the Android
# shell requests none of these (a test checks the manifests against this list).
DEVICE_CAPABILITIES = (
    _device("pasted_transcript_review", "FF-48-R006",
            "destinations beyond inventory and work tickets; iOS dictation records its capture origin "
            "(capture_origin, AI_FEATURES=voice_capture)",
            state="available_via_draft_extraction"),
    # Founder decision A21 (27 Oct 2026): Apple SpeechAnalyzer on the iPhone only;
    # no audio leaves the phone and no vendor key. Web and Android keep keyboards.
    _device("foreground_voice_capture", "FF-48-R002",
            "iOS 26 on-device dictation (Voice/DictationPlugin.swift: deliberate start, listening indicator, "
            "stop/cancel, numbered segments, interruption returns a private draft, 5-minute limit) is written "
            "but not yet built or run on a device; dormant behind AI_FEATURES=voice_capture; "
            "always-listening and wake words stay rejected",
            state="built_unverified"),
    # FF-48-R003: the boundaries are enforced, so nothing protected continues or shows while the phone is locked.
    _device("background_capture_continuation", "FF-48-R003",
            "not admitted on any platform: iOS dictation has no background audio mode and stops when the phone "
            "locks or EquineSync leaves the screen, returning what it heard and saying why; web and Android have "
            "no native capture; continuing in the background would need its own decision",
            state="boundary_enforced"),
    _device("lock_screen_projection", "FF-48-R003",
            "generic previews only (core/lock_screen): every push carries one fixed text and no record content, "
            "refused before sending otherwise; no lock-screen widget, Live Activity or notification extension "
            "exists; details are read after unlock, sign-in and the current authority check",
            state="boundary_enforced"),
    _device("headset_interaction", "FF-48-R001", "headset control binding; depends on foreground capture"),
    # Founder decision 26 Oct 2026: Apple Watch and iOS HealthKit are the
    # initial-launch focus; other smartwatches and health sensors were deferred then.
    # Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch.
    # Founder decision A27 (27 Oct 2026): build the watch target, bridge, glance and
    # acknowledgement record now, dormant; the founder registers the watch app id.
    _device("watch_glance_acknowledgment", "FF-48-R004",
            "watchOS target EquineSyncWatch (GlanceView, PhoneLink) asks the iPhone (Voice/WatchBridge.swift), which calls "
            "GET /api/watch/glance and POST /api/watch/acknowledgements behind AI_FEATURES=watch; an acknowledgement records "
            "'seen on the watch', never completion, approval, signing, consent or a message; written but not yet built or "
            "run on a device; embedded in the iPhone app since the watch app id com.equinesync.app.watchkitapp was registered (2 Nov 2026)",
            state="built_unverified"),
    _device("watch_drafts", "FF-48-R004", "Apple Watch app target and private draft capture"),
    _device("other_smartwatch", "FF-48-R004",
            "Wear OS and other smartwatch apps; deferred 26 Oct 2026, then "
            "Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch"),
    _device("ride_session_capture", "FF-48-R005",
            "sensor/session producer with start/stop, pauses, missing segments, corrections and units; "
            "observations are never clinical judgment or proof a ride happened"),
    # Founder approval 27 Oct 2026 (siri-build-plan.md): App Intents in the
    # iOS app; server switch VOICE_FEATURES=siri. Not yet built or run on a device.
    _device("siri_app_intents", "FF-48-R001",
            "read intents and the session bridge are in frontend/ios/App/App/Voice but not yet built or run "
            "on a device; write intents (tier B/C) not built; server side dormant behind VOICE_FEATURES=siri",
            state="built_unverified"),
    _device("gps_location", "FF-48-R005", "location permission and capture plugin; RideGps.jsx is manual entry"),
    _device("health_connection", "FF-48-R005",
            "rider health (the person's own data, possibly a minor's) through iOS HealthKit and an Apple Watch "
            "workout session, behind its own consent, guardian consent for minors; initial-launch focus per "
            "founder decision 26 Oct 2026"),
    _device("android_health_connection", "FF-48-R005",
            "Android Health Connect permissions and capture; deferred 26 Oct 2026, then "
            "Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch"),
    # Decided 26 Oct 2026: no horse health data from sensors at that time.
    # Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch.
    _device("horse_sensor_connection", "FF-48-R005",
            "equine BLE heart-rate or motion sensor capture; deferred 26 Oct 2026, then "
            "Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch"),
    _device("external_health_sensor", "FF-48-R005",
            "rider chest strap and other external health sensor capture; deferred 26 Oct 2026, then "
            "Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch"),
)


def budget_spent(usage: Dict[str, Any] | None) -> bool:
    """Any enforced daily limit that is fully used refuses new generation
    (routes/ai_assistant._check_ai_budget_capacity checks all three)."""
    if not usage or not usage.get("enforcement_enabled"):
        return False
    return any(usage.get(limit) and usage.get(remaining) == 0 for limit, remaining in (
        ("daily_job_limit", "remaining_jobs"),
        ("daily_estimated_token_limit", "remaining_estimated_tokens"),
        ("daily_source_byte_limit", "remaining_source_bytes"),
    ))


def role_experiences() -> Dict[str, List[str]]:
    """FF-38-R010: each role label maps to exactly the lanes its roles get."""
    lanes = _admitted()
    groups = {"trainer": {"trainer"}, "barn": {"barn_owner", "barn_manager"}, "rider": {"rider"}, "document": set()}
    return {label: [lane["id"] for lane in lanes if roles & set(lane["roles"])] for label, roles in groups.items()}


def registry() -> Dict[str, Any]:
    lanes = [{"reaches_reserved": [], **lane} for lane in _admitted()]
    return {"lanes": lanes, "not_admitted": [dict(row) for row in NOT_ADMITTED],
            "reserved_decisions": list(RESERVED_DECISIONS),
            "reserved_exceptions": {lane: dict(rules) for lane, rules in RESERVED_EXCEPTIONS.items()},
            "role_experiences": role_experiences(),
            "device_capabilities": [dict(row) for row in DEVICE_CAPABILITIES]}


async def availability(db, user, *, provider_configured: bool, model: str | None, usage: Dict[str, Any] | None) -> Dict[str, Any]:
    """Eligible lanes only, each with its actual state for this person now."""
    from core import ai_invoice_drafts

    role = (user or {}).get("role")
    spent = budget_spent(usage)
    lanes = []
    for lane in _admitted():
        if role not in lane["roles"]:
            continue  # Ineligible lanes are not shown.
        state, reason = "available", None
        if lane["id"] == "billing_invoice_preparation":
            try:
                await ai_invoice_drafts.current_actor(db, user, require_activation=False)
            except HTTPException:
                continue  # Same answer as the lane's own capabilities read.
            if not ai_invoice_drafts.enabled():
                state, reason = "not_activated", "This optional lane is off here. Manual Billing remains available."
        if lane["id"] == "shift_briefing":
            from core import ai_shift_briefings
            if not ai_shift_briefings.enabled():
                state, reason = "not_activated", "This optional lane is off here. The handoff reports remain available."
        if lane["id"] == "horse_week_summary":
            from core import ai_features, ai_horse_week
            if not ai_features.enabled(ai_horse_week.FEATURE):
                state, reason = "not_activated", "This optional lane is off here. Your horse's records remain available."
        if lane["id"] == "lesson_prep_summary":
            from core import ai_features, ai_lesson_prep
            if not ai_features.enabled(ai_lesson_prep.FEATURE):
                state, reason = "not_activated", "This optional lane is off here. The lesson list remains available."
        if lane["id"] == "lesson_checklist_draft":
            from core import ai_features, ai_practice_checklist, training_features
            if not (ai_features.enabled(ai_practice_checklist.FEATURE) and training_features.enabled(training_features.PRACTICE)):
                state, reason = "not_activated", "This optional lane is off here. The lesson list remains available."
        if lane["id"] == "training_log_draft":
            from core import ai_training_log
            if not ai_training_log.enabled():
                state, reason = "not_activated", "This optional lane is off here. The training form remains available."
        if lane["id"] == "owner_update_draft":
            from core import ai_features, ai_owner_update_draft
            if not ai_features.enabled(ai_owner_update_draft.FEATURE):
                state, reason = "not_activated", "This optional lane is off here. The owner update composer remains available."
        if lane["id"] == "lesson_schedule_proposal":
            from core import schedule_change_proposals
            if not schedule_change_proposals.apply_enabled():
                state, reason = "not_activated", "This optional lane is off here. Rescheduling from the lesson list remains available."
        if lane["id"] == "shift_changes_summary":
            from core import ai_features, ai_shift_changes
            if not ai_features.enabled(ai_shift_changes.FEATURE):
                state, reason = "not_activated", "This optional lane is off here. The horse care pages remain available."
        if lane["id"] == "incident_report_draft":
            from core import ai_incident_draft
            if not ai_incident_draft.enabled():
                state, reason = "not_activated", "This optional lane is off here. The incident form remains available."
        if lane["id"] == "owner_message_draft":
            from core import ai_owner_message
            if not ai_owner_message.enabled():
                state, reason = "not_activated", "This optional lane is off here. Messaging remains available."
        if lane["id"] == "day_plan_summary":
            from core import ai_day_plan, ai_features
            if not ai_features.enabled(ai_day_plan.FEATURE):
                state, reason = "not_activated", "This optional lane is off here. Today's Tasks remains available."
        if lane["id"] == "equipment_comparison":
            from core import ai_equipment_comparison
            if not ai_equipment_comparison.enabled():
                state, reason = "not_activated", "This optional lane is off here. Setups and the equipment list remain available."
        if lane["id"] == "agreement_explanation":
            from core import agreement_explanations
            if not agreement_explanations.enabled():
                state, reason = "not_activated", "This optional lane is off here. The stored agreement text remains the record."
        # Saving an existing reviewed draft calls no provider and uses no budget.
        generates = lane["activation"] != "review_only"
        if generates and state == "available" and not provider_configured:
            state, reason = "not_configured", "AI extraction is not configured here. Enter details manually."
        if generates and state == "available" and spent:
            state, reason = "budget_exhausted", "Today's AI draft limit is used. Enter details manually."
        public = {k: v for k, v in lane.items() if k not in {"roles", "activation"}}
        public.update(state=state, reason=reason, provider={"name": PROVIDER, "model": model},
                      budget=SHARED_DAILY_BUDGET, reserved_decisions=list(RESERVED_DECISIONS))
        if lane["id"] == "billing_invoice_preparation":
            public["recovery_available"] = ai_invoice_drafts.recovery_enabled()
        lanes.append(public)
    return {"lanes": lanes, "usage": usage}
