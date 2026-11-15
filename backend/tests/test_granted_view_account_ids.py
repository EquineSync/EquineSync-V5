"""Lead ruling, 9 Nov 2026 (no switch): a share (the FD-27 granted view) never hands its recipient anyone's account id.
After #1309 removed providers' ids from notes and assignments, these sections still carried ids: a daily check's
checker, an alert's acknowledger and closer (barn staff), and a removed provider assignment's remover and the person it
was removed for, possibly a minor, even when the share hides the owner's identity. Every *_user_id / *_user_ids key is
now left out of daily checks, alerts and provider assignments; EquineSync support's horse view (every_barn) keeps them
for case work. Changing what a share shows asks a share reviewed before to be reviewed again (projection_version)."""
import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from test_provider_visits_screen_contract import BARN, MANAGER, OWNER, VET, seed

MINOR = "pvs-minor"
# Issued by the horse's owner: only an owner-issued share carries provider visit notes (the lead, 15 Nov 2026).
GRANT = {"id": "g-buyer", "category": "buyer", "redactions": ["owner_identity"], "granted_by_user_id": OWNER}


def _world(db):
    seed(db)
    db.horse_daily_check_logs.insert_one({"id": "dc-1", "horse_id": "pvs-h1", "barn_id": BARN, "check_type": "water",
                                          "status": "ok", "checked_at": "2026-11-09T08:00:00+00:00",
                                          "checked_by_user_id": MANAGER})
    db.horse_ledger_alerts.insert_one({"id": "al-1", "horse_id": "pvs-h1", "barn_id": BARN, "alert_type": "missed_feed",
                                       "severity": "medium", "status": "acknowledged",
                                       "last_seen_at": "2026-11-09T08:00:00+00:00",
                                       "acknowledged_by_user_id": MANAGER, "closed_by_user_id": None})
    db.horse_provider_assignments.insert_one({"id": "pvs-hpa-gone", "horse_id": "pvs-h1", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "revoked", "category": "vet",
                                              "revoked_by_user_id": OWNER, "revoked_for_user_id": MINOR,
                                              "revoked_reason": "guardian_revoked_dormant_provider"})
    # A medication order made from a provider's recommendation (core/medication_orders, #1304) names the provider in its
    # source; whoever listed the horse is on the listing (set_listing).
    db.medications.insert_one({"id": "med-1", "horse_id": "pvs-h1", "barn_id": BARN, "name": "Bute", "dosage": "1 g",
                               "frequency": "twice daily", "source": {"kind": "provider_recommendation", "id": "prec_1",
                                                                      "provider_user_id": VET}})
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"listing": {"state": "for_sale", "set_by_user_id": OWNER,
                                                                 "set_by_role": "owner"},
                                                     "trainer_id": "pvs-trainer", "primary_owner_id": OWNER,
                                                     "secondary_owner_ids": [MINOR], "owner_user_ids": [OWNER, MINOR]}})


def _view(db, **kw):
    horse = db.horses.find_one({"id": "pvs-h1"}, {"_id": 0})

    async def compose():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(motor[os.environ["DB_NAME"]], horse, GRANT, **kw)
        finally:
            motor.close()
    return asyncio.run(compose())


def _ids(rows):
    return {k for r in rows for k in r if k.endswith("_user_id") or k.endswith("_user_ids")}


def test_a_share_hands_its_recipient_no_account_id_from_checks_alerts_or_assignments(isolated_app_database):
    db = isolated_app_database
    _world(db)
    view = _view(db)
    assert [c["id"] for c in view["daily_checks"]] == ["dc-1"] and [a["id"] for a in view["alerts"]] == ["al-1"]
    assert "pvs-hpa-gone" in {r["id"] for r in view["service_providers"]}          # the history still shows
    for section in ("daily_checks", "alerts", "service_providers"):
        assert _ids(view[section]) == set(), section
    [med] = view["health"]["medications"]
    assert med["source"] == {"kind": "provider_recommendation", "id": "prec_1"}       # nested: the provider id goes too
    assert view["identity"]["listing"]["state"] == "for_sale" and "set_by_user_id" not in view["identity"]["listing"]
    flat = str({k: view[k] for k in ("daily_checks", "alerts", "service_providers", "health")}) + str(view["identity"]["listing"])
    for person in (MANAGER, OWNER, MINOR, VET):
        assert person not in flat, person                                          # never a minor's, staff's or owner's
    assert view["daily_checks"][0]["check_type"] == "water" and view["alerts"][0]["status"] == "acknowledged"


def test_support_keeps_the_account_ids_for_case_work(isolated_app_database):
    db = isolated_app_database
    _world(db)
    view = _view(db, every_barn=True)
    assert view["daily_checks"][0]["checked_by_user_id"] == MANAGER
    assert view["alerts"][0]["acknowledged_by_user_id"] == MANAGER
    gone = next(r for r in view["service_providers"] if r["id"] == "pvs-hpa-gone")
    assert (gone["revoked_by_user_id"], gone["revoked_for_user_id"], gone["provider_user_id"]) == (OWNER, MINOR, VET)
    assert gone["revoked_reason"] == "guardian_revoked_dormant_provider"            # support reads why
    assert view["identity"]["trainer_id"] == "pvs-trainer"   # (owner ids follow the grant's owner_identity redaction there)
    assert view["health"]["medications"][0]["source"]["provider_user_id"] == VET
    assert view["identity"]["listing"]["set_by_user_id"] == OWNER


@pytest.mark.parametrize("collection,section", [("horse_ledger_alerts", "alerts"), ("horse_daily_check_logs", "daily_checks")])
def test_a_field_added_later_is_left_out_too_even_nested(isolated_app_database, collection, section):
    db = isolated_app_database
    _world(db)
    db[collection].update_one({}, {"$set": {"some_future_user_ids": [MANAGER], "payload": {"seen": {"by_user_id": MANAGER}}}})
    [row] = _view(db)[section]
    assert "some_future_user_ids" not in row and MANAGER not in str(row)


@pytest.mark.parametrize("redactions", [[], ["owner_identity"]])
def test_the_horses_identity_carries_no_account_id_whatever_the_redaction(isolated_app_database, redactions):
    # Lead, 9 Nov 2026: not the trainer's, not the owners' (their names still follow owner_identity), nor the lister's.
    db = isolated_app_database
    _world(db)
    horse = db.horses.find_one({"id": "pvs-h1"}, {"_id": 0})

    async def compose():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(motor[os.environ["DB_NAME"]], horse, {**GRANT, "redactions": redactions})
        finally:
            motor.close()
    identity = asyncio.run(compose())["identity"]
    assert not {"trainer_id", "owner_id", "primary_owner_id", "secondary_owner_ids", "owner_user_ids"} & set(identity)
    assert identity["name"] == "Bella" and identity["listing"]["state"] == "for_sale"
    for person in (OWNER, MINOR, "pvs-trainer"):
        assert person not in str(identity), person


def test_a_removed_assignment_says_only_removed_never_why(isolated_app_database):
    db = isolated_app_database
    _world(db)
    gone = next(r for r in _view(db)["service_providers"] if r["id"] == "pvs-hpa-gone")
    assert gone["revoked_reason"] == "Removed" and "guardian" not in str(gone)
    still = next(r for r in _view(db)["service_providers"] if r["id"] != "pvs-hpa-gone")
    assert "revoked_reason" not in still                                            # an active one has none to show


def test_a_key_named_just_user_id_is_left_out_too(isolated_app_database):
    # A marker like Care's note review holds {"by": {"user_id": ...}}: the bare name is an account id too.
    db = isolated_app_database
    _world(db)
    db.horse_ledger_alerts.update_one({"id": "al-1"}, {"$set": {"seen": {"by": {"user_id": MANAGER}, "user_ids": [MANAGER]}}})
    [alert] = _view(db)["alerts"]
    assert MANAGER not in str(alert) and alert["seen"] == {"by": {}}


def test_a_reactivated_assignment_shows_no_old_removal_reason(isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.horse_provider_assignments.update_one({"id": "pvs-hpa-gone"}, {"$set": {"status": "active"}})   # PATCH back on
    row = next(r for r in _view(db)["service_providers"] if r["id"] == "pvs-hpa-gone")
    assert "revoked_reason" not in row


def test_supports_real_call_keeps_the_owner_ids_too(isolated_app_database):
    # platform_assist calls with the horse's own view (no redactions): support keeps the owner and trainer ids.
    db = isolated_app_database
    _world(db)
    horse = db.horses.find_one({"id": "pvs-h1"}, {"_id": 0})

    async def compose():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(motor[os.environ["DB_NAME"]], horse, {**GRANT, "redactions": []},
                                                  every_barn=True)
        finally:
            motor.close()
    identity = asyncio.run(compose())["identity"]
    assert (identity["primary_owner_id"], identity["owner_user_ids"], identity["trainer_id"]) == \
        (OWNER, [OWNER, MINOR], "pvs-trainer")


SECTIONS = [  # collection, the view's rows, an extra field the row needs to be read into that section
    ("vet_records", lambda v: v["health"]["vet_records"], {"date": "2026-11-01", "title": "Exam"}),
    ("injuries", lambda v: v["health"]["injuries"], {"title": "Cut"}),
    ("wellness", lambda v: v["health"]["wellness"], {"created_at": "2026-11-01T00:00:00+00:00"}),
    ("farrier_history", lambda v: v["farrier_history"], {"date": "2026-11-01"}),
    ("horse_equipment", lambda v: v["equipment"], {"status": "in_use", "name": "Saddle"}),
    ("provider_visit_notes", lambda v: v["provider_visit_notes"], {"title": "Note", "created_at": "2026-11-01T00:00:00+00:00"}),
]


@pytest.mark.parametrize("collection,rows,extra", SECTIONS, ids=[s[0] for s in SECTIONS])
def test_every_section_leaves_out_account_ids_top_level_and_nested(isolated_app_database, collection, rows, extra):
    db = isolated_app_database
    _world(db)
    db[collection].insert_one({"id": f"x-{collection}", "horse_id": "pvs-h1", "barn_id": BARN, **extra,
                               "reviewed_by_user_id": MANAGER, "detail": {"user_id": MANAGER, "kept": "yes"}})
    [row] = [r for r in rows(_view(db)) if r.get("id") == f"x-{collection}"]
    assert MANAGER not in str(row) and row["detail"] == {"kept": "yes"}
    [kept] = [r for r in rows(_view(db, every_barn=True)) if r.get("id") == f"x-{collection}"]
    assert kept["reviewed_by_user_id"] == MANAGER                                    # support keeps it


def test_the_care_profile_leaves_out_account_ids_too(isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.horse_care_profiles.insert_one({"horse_id": "pvs-h1", "barn_id": BARN,
                                       "handling_behavior": {"notes": "Calm", "noted_by_user_id": MANAGER}})
    profile = _view(db)["care_profile"]
    assert profile["handling_behavior"]["notes"] == "Calm" and MANAGER not in str(profile)
