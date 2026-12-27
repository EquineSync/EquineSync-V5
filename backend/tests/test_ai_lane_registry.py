"""FF-38-R001, R007-R011: named lane registry and truthful availability.

Offline fake storage; no provider, network or Mongo. The registry is checked
against the constants that enforce each lane so it cannot drift from them.
"""
import json
import typing
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from core import ai_lanes
from routes import ai_assistant as policy
from test_ai_draft_pipeline import FakeDb, app_for

ON = {"AI_FEATURES": "lane_registry", "AI_BILLING_DRAFTS_ENABLED": ""}


def user(role):
    return {"id": f"{role}-1", "barn_id": "barn-r001", "role": role}


async def eligible_issuer(db, user, **kwargs):
    if user.get("role") not in {"admin", "barn_owner", "barn_manager"}:
        raise HTTPException(403, "issuer required")
    return user


def lanes_for(role, *, extractor=None, env=ON, usage_env=None):
    db = FakeDb()
    with patch.dict("os.environ", {**env, **(usage_env or {})}), \
         patch("core.ai_invoice_drafts.current_actor", eligible_issuer), \
         TestClient(app_for(db, user(role), extractor=extractor)) as client:
        response = client.get("/api/ai/lanes")
    return response


def test_registry_matches_the_constants_that_enforce_each_lane():
    by_id = {lane["id"]: lane for lane in ai_lanes.registry()["lanes"]}
    assert set(by_id) == {"draft_extraction", "inventory_supply", "work_task_repair", "billing_invoice_preparation", "care_checklist",
                          "shift_briefing", "day_plan_summary", "lesson_prep_summary", "training_log_draft", "owner_update_draft", "lesson_schedule_proposal",
                          "horse_week_summary", "agreement_explanation", "equipment_comparison", "shift_changes_summary", "incident_report_draft", "owner_message_draft",
                          "lesson_checklist_draft"}
    assert set(by_id["shift_changes_summary"]["roles"]) == {"admin", "barn_manager"}  # B4: barn managers
    # B3: barn staff, the official-save roles
    assert set(by_id["incident_report_draft"]["roles"]) == {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}
    assert set(by_id["horse_week_summary"]["roles"]) == {"horse_owner"}  # O1: owners with paid coverage (B26c)
    assert set(by_id["owner_message_draft"]["roles"]) == {"horse_owner"}  # O2: owners with O1's paid coverage (FD 31 Oct 13:40Z)
    assert set(by_id["lesson_prep_summary"]["roles"]) == {"trainer"}  # T1: the lesson's own trainer only
    assert set(by_id["lesson_checklist_draft"]["roles"]) == {"trainer"}  # FF-16-R003: the lesson's own trainer
    assert set(by_id["training_log_draft"]["roles"]) == {"trainer"}  # T2: trainers, for horses they may read
    assert set(by_id["owner_update_draft"]["roles"]) == {"trainer"}  # T3: trainers who write owner updates
    assert set(by_id["lesson_schedule_proposal"]["roles"]) == {"trainer"}  # T4: the lesson's own trainer applies
    # FF-38-R011 B1 (founder B23): barn owners and managers, and grooms for their own tasks.
    assert set(by_id["day_plan_summary"]["roles"]) == {"admin", "barn_owner", "barn_manager", "groom"}
    for lane in ("inventory_supply", "work_task_repair"):
        assert set(by_id[lane]["roles"]) == set(policy.AI_OFFICIAL_SAVE_LANE_ROLES[lane])
        assert set(by_id[lane]["source_types"]) == set(policy.AI_OFFICIAL_SAVE_SOURCE_TYPES[lane])
    assert set(by_id["draft_extraction"]["roles"]) == set(policy.AI_DRAFT_ALLOWED_ROLES)
    # The official-save API accepts exactly the two registered save lanes.
    lane_type = policy.OfficialSaveIn.model_fields["lane"].annotation
    assert set(typing.get_args(lane_type)) == {"inventory_supply", "work_task_repair"} == set(policy.AI_OFFICIAL_SAVE_COLLECTIONS)
    for lane in by_id.values():
        for key in ("task", "source_types", "output_schema", "reviewer", "effect", "release_stage"):
            assert lane[key], (lane["id"], key)
        assert lane["tools"] == []  # No lane gives the model a tool.


def test_no_admitted_effect_is_a_reserved_decision_and_retained_designs_have_no_effect():
    registry = ai_lanes.registry()
    reserved = set(registry["reserved_decisions"])
    for needed in ("diagnosis", "treatment_or_dose_change", "safeguarding_adjudication",
                   "identity_or_ownership_resolution", "legal_act", "liability_decision",
                   "payment_or_debt_decision", "health_score"):
        assert needed in reserved
    admitted = {lane["id"] for lane in registry["lanes"]}
    for lane in registry["lanes"]:
        assert lane["effect"] not in reserved
    for row in registry["not_admitted"]:
        assert row["id"] not in admitted and row["effects"] == [] and row["tools"] == []
        assert row["state"] == "not_materialized" and row["missing"]
    names = {row["id"] for row in registry["not_admitted"]}
    for family in ("scheduling_assistance", "anomaly_signals", "financial_explanation", "health_score",
                   "trainer_assistant", "barn_operations_assistant", "rider_assistant", "document_intelligence_assistant",
                   "staff_barn_walk_assistant", "horse_intelligence", "owner_assistant", "provider_assistant",
                   "guardian_assistant", "business_assistant", "marketplace_assistant", "support_assistant",
                   "platform_assistant", "founder_executive", "search_assistant", "safety_assistant"):
        assert family in names
    assert registry["role_experiences"] == {
        # A trainer may ask about an agreement they are party to (founder 28 Oct 2026).
        "trainer": ["draft_extraction", "inventory_supply", "work_task_repair", "lesson_prep_summary", "lesson_checklist_draft", "training_log_draft", "owner_update_draft",
                    "lesson_schedule_proposal", "incident_report_draft", "agreement_explanation", "equipment_comparison"],
        "barn": ["draft_extraction", "inventory_supply", "work_task_repair", "billing_invoice_preparation", "care_checklist",
                 "shift_briefing", "day_plan_summary", "shift_changes_summary", "incident_report_draft", "agreement_explanation",
                 "equipment_comparison"],
        "rider": [], "document": [],
    }


@pytest.mark.parametrize("decision", ["settlement_decision", "adverse_action"])
def test_ai_decides_no_settlement_and_no_adverse_action(decision):
    """FF-38-R008: AI does not decide a settlement or an adverse action. Each is reserved under its own
    name, no lane has it as an effect, reaches it or has an exception for it, and every lane lists it in the
    answer a person is given."""
    registry = ai_lanes.registry()
    assert decision in registry["reserved_decisions"]
    for lane in registry["lanes"]:
        assert lane["effect"] != decision, lane["id"]
        assert decision not in lane["reaches_reserved"], lane["id"]
    assert [lane for lane, rules in registry["reserved_exceptions"].items() if decision in rules] == []
    offered = [lane for role in ("barn_manager", "trainer", "horse_owner") for lane in lanes_for(role).json()["lanes"]]
    assert {lane["id"] for lane in offered} == {lane["id"] for lane in registry["lanes"]}   # together, every lane
    for lane in offered:
        assert decision in lane["reserved_decisions"], lane["id"]


def test_no_route_exists_for_a_retained_design_or_assistant_chat():
    from server import app
    ai_paths = [getattr(route, "path", "") for route in app.routes if getattr(route, "path", "").startswith("/api/ai")]
    assert any(p.startswith("/api/ai/draft-jobs") for p in ai_paths)
    paths = " ".join(ai_paths).lower()
    for word in ("chat", "assistant", "schedul", "anomal", "health-score", "health_score", "recommend"):
        assert word not in paths, word


def test_switch_off_answers_not_found():
    response = lanes_for("barn_manager", env={"AI_FEATURES": ""})
    assert response.status_code == 404


def test_each_role_sees_only_its_eligible_lanes_with_truthful_states():
    manager = lanes_for("barn_manager")
    assert manager.status_code == 200 and manager.headers["cache-control"] == "no-store, private"
    states = {lane["id"]: lane["state"] for lane in manager.json()["lanes"]}
    assert states == {"draft_extraction": "available", "inventory_supply": "available", "work_task_repair": "available",
                      "billing_invoice_preparation": "not_activated", "care_checklist": "available",
                      "shift_briefing": "not_activated", "day_plan_summary": "not_activated", "agreement_explanation": "not_activated",
                      "equipment_comparison": "not_activated", "shift_changes_summary": "not_activated",
                      "incident_report_draft": "not_activated"}
    groom = {lane["id"] for lane in lanes_for("groom").json()["lanes"]}
    # Agreement explanations follow AI-drafting admission for any party (founder 28 Oct 2026).
    assert groom == {"draft_extraction", "inventory_supply", "work_task_repair", "day_plan_summary", "agreement_explanation",
                     "incident_report_draft"}  # B3: grooms file incidents too
    on = {lane["id"]: lane["state"] for lane in lanes_for("groom", env={**ON, "AI_FEATURES": "lane_registry,assistant_day_plan"}).json()["lanes"]}
    assert on["day_plan_summary"] == "available"
    owner = {lane["id"] for lane in lanes_for("horse_owner").json()["lanes"]}
    # The backend refuses official saves for horse owners. An owner may ask for an
    # agreement explanation only of a version a request of theirs carried.
    # FF-25-R007: an owner compares equipment for their own horse's setups.
    assert owner == {"draft_extraction", "agreement_explanation", "horse_week_summary", "equipment_comparison",
                     "owner_message_draft"}
    assert lanes_for("rider").json()["lanes"] == []
    text = manager.text.lower()
    for historical in ("trainer assistant", "horse intelligence", "founder executive", "guardian assistant", "scheduling"):
        assert historical not in text


def test_lane_rows_carry_provider_model_budget_reviewer_and_effect():
    lane = next(l for l in lanes_for("trainer").json()["lanes"] if l["id"] == "draft_extraction")
    assert lane["provider"]["name"] == "openai"
    assert lane["budget"] and lane["reviewer"] and lane["effect"] == "private_draft_only"
    assert "roles" not in lane and "activation" not in lane


def test_unconfigured_provider_blocks_generation_lanes_but_not_saving_reviewed_drafts():
    from services.ai_draft_extractor import OpenAIDraftExtractor
    with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
        states = {l["id"]: l["state"] for l in lanes_for("barn_manager", extractor=OpenAIDraftExtractor(api_key="")).json()["lanes"]}
    assert states["draft_extraction"] == "not_configured" and states["care_checklist"] == "not_configured"
    assert states["inventory_supply"] == "available" and states["work_task_repair"] == "available"


def test_spent_enforced_job_allowance_is_reported_before_any_request():
    db = FakeDb()
    with patch.dict("os.environ", {**ON, "AI_BUDGET_ENFORCEMENT_ENABLED": "true", "AI_DAILY_JOB_LIMIT": "1"}), \
         patch("core.ai_invoice_drafts.current_actor", eligible_issuer), \
         TestClient(app_for(db, user("barn_manager"))) as client:
        assert client.post("/api/ai/draft-jobs", json={"source_type": "invoice", "source_text": "Hay"}).status_code == 201
        lanes = {l["id"]: l for l in client.get("/api/ai/lanes").json()["lanes"]}
    assert lanes["draft_extraction"]["state"] == "budget_exhausted"
    assert lanes["inventory_supply"]["state"] == "available"


def test_billing_lane_reports_activation_and_recovery_separately():
    with patch.dict("os.environ", {"AI_FEATURES": "lane_registry,billing_recovery", "AI_BILLING_DRAFTS_ENABLED": ""}):
        response = lanes_for("barn_owner", env={"AI_FEATURES": "lane_registry,billing_recovery", "AI_BILLING_DRAFTS_ENABLED": ""})
    billing = next(l for l in response.json()["lanes"] if l["id"] == "billing_invoice_preparation")
    assert billing["label"] == "AI Invoice Drafts"  # the name its panel on Billing shows (routes/ai_invoice_drafts.py)
    assert billing["state"] == "not_activated" and billing["recovery_available"] is True
    assert billing["manual_path"] == "/billing" and "Manual Billing" in billing["reason"]
    on = lanes_for("barn_owner", env={"AI_FEATURES": "lane_registry", "AI_BILLING_DRAFTS_ENABLED": "true"})
    assert next(l for l in on.json()["lanes"] if l["id"] == "billing_invoice_preparation")["state"] == "available"


def test_device_capabilities_are_independent_records_and_match_the_native_shells():
    from pathlib import Path
    rows = ai_lanes.registry()["device_capabilities"]
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids))
    assert {row["requirement"] for row in rows} >= {f"FF-48-R00{i}" for i in range(1, 7)}
    built = [row["id"] for row in rows if row["state"] not in {"not_built", "built_unverified", "boundary_enforced"}]
    assert [row["id"] for row in rows if row["state"] == "built_unverified"] == ["foreground_voice_capture", "watch_glance_acknowledgment", "siri_app_intents"]
    # Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch. Nothing captures from them yet.
    states = {row["id"]: row["state"] for row in rows}
    for device in ("android_health_connection", "other_smartwatch", "external_health_sensor", "horse_sensor_connection"):
        assert states[device] == "not_built", device
    assert built == ["pasted_transcript_review"]
    assert [row["id"] for row in rows if row["state"] == "boundary_enforced"] == [
        "background_capture_continuation", "lock_screen_projection"]  # FF-48-R003
    for row in rows:
        assert row["missing"]
    # If a shell starts requesting one of these permissions, this record is stale.
    root = Path(__file__).resolve().parents[2] / "frontend"
    plist = (root / "ios/App/App/Info.plist").read_text()
    entitlements = (root / "ios/App/App/App.entitlements").read_text()
    manifest = (root / "android/app/src/main/AndroidManifest.xml").read_text()
    for key in ("healthkit", "NSBluetooth"):
        assert key.lower() not in (plist + entitlements).lower(), key
    assert not list((root / "android").glob("**/wear*"))
    # The Apple Watch target (FF-48-R004, founder A27) is embedded in the iPhone app since
    # its app id com.equinesync.app.watchkitapp was registered (2 Nov 2026, team D9UV2ZSFR5):
    # the App target depends on it and copies it into Watch/, and App Store validation needs
    # the watch's own icon and the same version and build number as the iPhone app.
    project = (root / "ios/App/App.xcodeproj/project.pbxproj").read_text()
    assert "/* EquineSyncWatch */ = {" in project and "com.equinesync.app.watchkitapp" in project
    app_target = project[project.index("504EC3031FED79650016851F /* App */ = {"):]
    app_target = app_target[:app_target.index("};")]
    assert "/* Embed Watch Content */," in app_target and "/* PBXTargetDependency */," in app_target
    embed = project[project.index("/* Embed Watch Content */ = {"):]
    embed = embed[:embed.index("};")]
    assert 'dstPath = "$(CONTENTS_FOLDER_PATH)/Watch";' in embed and "dstSubfolderSpec = 16;" in embed
    assert "EquineSyncWatch.app in Embed Watch Content" in embed
    dependency = project[project.index("/* Begin PBXTargetDependency section */"):project.index("/* End PBXTargetDependency section */")]
    assert "target = FDA5E31C922E34C2A7B32D2C /* EquineSyncWatch */;" in dependency
    import re
    for setting in ("MARKETING_VERSION", "CURRENT_PROJECT_VERSION"):
        values = re.findall(rf"{setting} = ([^;]+);", project)
        # set in all four configurations (iPhone and watch, Debug and Release), to one value: the watch matches
        assert len(values) == 4 and len(set(values)) == 1, (setting, values)
    # -sdk would force the embedded watch onto the iOS SDK and fail its icon catalog: the repo's builds use -destination.
    repo = root.parent
    for path in (".github/workflows/native-builds.yml", "docs/MOBILE_BUILD_RUNBOOK.md", ".github/workflows/ios-testflight.yml"):
        text = (repo / path).read_text()
        assert "-scheme App" in text and "generic/platform=iOS" in text, path
        assert not re.search(r"(?<!`)-sdk\s+\S*iphone", text), path  # a backticked mention in prose is fine
    assert project.count("INFOPLIST_KEY_WKCompanionAppBundleIdentifier = com.equinesync.app;") == 2
    assert project.count("ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon;") == 4  # iPhone and watch, Debug and Release
    icon = json.loads((root / "ios/App/EquineSyncWatch/Assets.xcassets/AppIcon.appiconset/Contents.json").read_text())
    assert [(i["platform"], i["size"]) for i in icon["images"]] == [("watchos", "1024x1024")]
    assert (root / "ios/App/EquineSyncWatch/Assets.xcassets/AppIcon.appiconset" / icon["images"][0]["filename"]).exists()
    # Foreground dictation (FF-48-R002, founder A21) is the only capture the iOS shell
    # asks for: the microphone and on-device speech, never in the background.
    by_id = {row["id"]: row for row in rows}
    assert by_id["foreground_voice_capture"]["state"] == "built_unverified"
    for key in ("NSMicrophoneUsageDescription", "NSSpeechRecognitionUsageDescription"):
        assert key in plist, key
    import plistlib
    assert "audio" not in plistlib.loads((root / "ios/App/App/Info.plist").read_bytes()).get("UIBackgroundModes", [])
    for key in ("NSLocationWhenInUseUsageDescription", "NSLocationAlwaysAndWhenInUseUsageDescription",
                "NSHealthShareUsageDescription", "NSHealthUpdateUsageDescription"):
        assert key not in plist, key
    # FF-48-R003: capture stops, and says why, when the phone locks or the app leaves the screen; nothing is
    # drawn on the lock screen but a push's generic preview (no widget, Live Activity or notification extension).
    dictation = (root / "ios/App/App/Voice/DictationPlugin.swift").read_text()
    assert "UIApplication.willResignActiveNotification" in dictation and 'interrupt(reason: "left_screen")' in dictation
    assert "UIApplication.shared.applicationState != .active" in dictation  # a lock during start is caught too
    assert "NSSupportsLiveActivities" not in plist and "NSExtension" not in plist
    for kit in ("WidgetKit", "ActivityKit", "UNNotificationContentExtension", "UNNotificationServiceExtension",
                ".appex", "com.apple.product-type.app-extension"):
        assert kit not in project, kit  # the watch app is its own .app target, not an extension
    for permission in ("RECORD_AUDIO", "ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION", "ACCESS_BACKGROUND_LOCATION",
                       "BODY_SENSORS", "ACTIVITY_RECOGNITION", "health.", "BLUETOOTH", "FOREGROUND_SERVICE"):
        assert permission not in manifest, permission


def test_exhausted_token_or_byte_allowance_is_reported_like_the_server_refuses():
    base = {"enforcement_enabled": True, "daily_job_limit": 50, "remaining_jobs": 10,
            "daily_estimated_token_limit": 1000, "remaining_estimated_tokens": 500,
            "daily_source_byte_limit": 100, "remaining_source_bytes": 50}
    assert not ai_lanes.budget_spent(base)
    for remaining in ("remaining_jobs", "remaining_estimated_tokens", "remaining_source_bytes"):
        assert ai_lanes.budget_spent({**base, remaining: 0}), remaining
    assert not ai_lanes.budget_spent({**base, "remaining_estimated_tokens": 0, "enforcement_enabled": False})
    assert not ai_lanes.budget_spent({**base, "daily_estimated_token_limit": 0, "remaining_estimated_tokens": None})
    db = FakeDb()
    with patch.dict("os.environ", {**ON, "AI_BUDGET_ENFORCEMENT_ENABLED": "true", "AI_DAILY_ESTIMATED_TOKEN_LIMIT": "1"}), \
         patch("core.ai_invoice_drafts.current_actor", eligible_issuer), \
         TestClient(app_for(db, user("barn_manager"))) as client:
        blocked = client.post("/api/ai/draft-jobs", json={"source_type": "invoice", "source_text": "Hay"})
        assert blocked.status_code == 429
        lanes = {l["id"]: l["state"] for l in client.get("/api/ai/lanes").json()["lanes"]}
    # Nothing was used, so the token allowance is not "spent"; it is simply too small.
    assert lanes["draft_extraction"] == "available"


def test_the_lesson_schedule_lane_follows_its_switch_for_trainers_only():
    def state(role, env):
        lanes = {l["id"]: l["state"] for l in lanes_for(role, env=env).json()["lanes"]}
        return lanes.get("lesson_schedule_proposal")
    assert state("trainer", ON) == "not_activated"
    assert state("trainer", {**ON, "AI_FEATURES": "lane_registry,assistant_lesson_schedule"}) == "available"
    assert state("barn_manager", {**ON, "AI_FEATURES": "lane_registry,assistant_lesson_schedule"}) is None



def test_only_the_lesson_schedule_lane_may_reach_a_reserved_decision_and_only_a_schedule_change():
    """A schedule change is reserved (FF-38-R009). The one exception is T4: the lesson's own trainer
    applies an AI proposal with confirm_apply after the full recheck (founder A23). Widening this
    table, or any lane declaring a reserved decision outside it, fails here."""
    registry = ai_lanes.registry()
    reserved = set(registry["reserved_decisions"])
    assert "schedule_change" in reserved
    assert {lane: set(rules) for lane, rules in registry["reserved_exceptions"].items()} == {
        "lesson_schedule_proposal": {"schedule_change"}}
    assert "confirm_apply" in registry["reserved_exceptions"]["lesson_schedule_proposal"]["schedule_change"]
    for lane in registry["lanes"]:
        reaches = set(lane["reaches_reserved"])
        assert reaches <= reserved, lane["id"]
        assert reaches == set(registry["reserved_exceptions"].get(lane["id"], {})), lane["id"]
    by_id = {lane["id"]: lane for lane in registry["lanes"]}
    assert by_id["lesson_schedule_proposal"]["reaches_reserved"] == ["schedule_change"]
    assert by_id["lesson_schedule_proposal"]["roles"] == ["trainer"]
