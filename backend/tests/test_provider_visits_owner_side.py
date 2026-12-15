"""GET /horses/{id}/provider-visits reads as an owner for the whole owner side (founder 31 Oct 2026 15:21Z):
a direct owner, an owner named through a linked owner record, or a minor owner's verified guardian, using
Care's speaks_for_horse; management keeps its barn-scoped access but not what the provider typed (lead, 31 Oct).
PROVIDER_FEATURES=provider_visits. Real app, test DB."""
import pytest

from core.auth import create_token

BARN, OTHER = "os-barn", "os-other"
VET, REC, KID, GUARD, PAYER, MANAGER, STRANGER = ("os-vet", "os-rec", "os-kid", "os-guard", "os-payer", "os-mgr",
                                                  "os-stranger")
ROLES = {VET: "veterinarian", REC: "horse_owner", KID: "horse_owner", GUARD: "parent", PAYER: "parent",
         MANAGER: "barn_manager", STRANGER: "horse_owner"}


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")


def visit(vid, horse, barn):
    return {"id": vid, "operation_id": None, "provider_user_id": VET, "provider_name": "Os-Vet", "barn_id": barn,
            "horse_ids": [horse], "category": "vet", "service": "Check", "timing": {"mode": "day", "day": "2026-10-20"},
            "timing_history": [], "status": "planned", "revision": 1, "created_at": "2026-10-10T00:00:00+00:00",
            "results": [{"horse_id": horse, "version": 1, "corrects_version": None, "outcome": "completed",
                         "service_performed": "Gave EWT", "notes": "Fine", "remaining_work": "Rabies next week",
                         "follow_up_due": None, "performed_on": "2026-10-20",
                         "recorded_at": "2026-10-20T00:00:00+00:00", "recorded_by": VET, "operation_id": None}]}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Barn", "status": "active"},
                          {"id": OTHER, "name": "Other", "status": "active"}])
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17", "student_profile_id": "s_os"} if uid == KID else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "s_os", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": KID})
    db.guardian_links.insert_one({"id": "gl_os", "barn_id": BARN, "guardian_user_id": GUARD,
                                  "student_profile_id": "s_os", "status": "active", "authority_scopes": ["COMMUNICATION"]})
    # Bella is owned through an owner record whose own person is REC; Pip is owned by a minor directly, with a payer
    # (account link) on the minor's record that is not an owner.
    db.owners.insert_many([{"id": "own-rec", "barn_id": BARN, "user_id": REC},
                           {"id": "own-kid", "barn_id": BARN, "user_id": KID, "account_user_id": PAYER}])
    db.horses.insert_many([{"id": "os-h1", "barn_id": BARN, "name": "Bella", "owner_id": "own-rec"},
                           {"id": "os-h2", "barn_id": BARN, "name": "Pip", "owner_id": "own-kid"}])
    db.provider_visits.insert_many([visit("pv-here", "os-h1", BARN), visit("pv-elsewhere", "os-h1", OTHER),
                                    visit("pv-pip", "os-h2", BARN)])
    return db


def read(client, uid, horse):
    return client.get(f"/api/horses/{horse}/provider-visits", headers=h(uid))


def test_an_owner_through_an_owner_record_reads_every_barns_visits(client, isolated_app_database, on):
    seed(isolated_app_database)
    out = read(client, REC, "os-h1")
    assert out.status_code == 200, out.text
    assert sorted(v["id"] for v in out.json()["items"]) == ["pv-elsewhere", "pv-here"]   # the owner view, every barn


def test_a_minor_owners_verified_guardian_reads_as_the_owner(client, isolated_app_database, on):
    seed(isolated_app_database)
    out = read(client, GUARD, "os-h2")
    assert out.status_code == 200, out.text
    assert [v["id"] for v in out.json()["items"]] == ["pv-pip"]


def test_a_payer_on_a_minors_record_and_a_stranger_are_refused(client, isolated_app_database, on):
    seed(isolated_app_database)
    for uid, horse in ((PAYER, "os-h2"), (STRANGER, "os-h1"), (GUARD, "os-h1")):
        assert read(client, uid, horse).status_code in (403, 404)


def test_management_access_stays_barn_scoped(client, isolated_app_database, on):
    seed(isolated_app_database)
    out = read(client, MANAGER, "os-h1")
    assert out.status_code == 200, out.text
    assert [v["id"] for v in out.json()["items"]] == ["pv-here"]          # barn-scoped, as before


def test_a_guardian_and_the_minor_see_every_barns_visits(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.provider_visits.insert_one(visit("pv-pip-away", "os-h2", OTHER))
    for uid in (GUARD, KID):                                              # the minor reads their own horse too
        out = read(client, uid, "os-h2")
        assert out.status_code == 200, out.text
        assert sorted(v["id"] for v in out.json()["items"]) == ["pv-pip", "pv-pip-away"]


def test_an_account_holder_on_an_adults_record_reads_as_the_owner(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.owners.update_one({"id": "own-rec"}, {"$set": {"account_user_id": STRANGER}})
    out = read(client, STRANGER, "os-h1")
    assert out.status_code == 200, out.text
    assert sorted(v["id"] for v in out.json()["items"]) == ["pv-elsewhere", "pv-here"]


def test_a_manager_linked_as_an_owner_gets_the_owner_view(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.owners.update_one({"id": "own-rec"}, {"$set": {"user_ids": [MANAGER]}})
    out = read(client, MANAGER, "os-h1")
    assert out.status_code == 200, out.text
    assert sorted(v["id"] for v in out.json()["items"]) == ["pv-elsewhere", "pv-here"]


def test_a_guardian_sees_the_providers_notes_exactly_as_the_direct_owner_does(client, isolated_app_database, on):
    # Lead decision, 31 Oct 2026: the owner side keeps the provider's notes (the 13:10Z rule guards them from
    # people other than the owner until the owner approves; the owner side is the approver).
    db = seed(isolated_app_database)
    db.horses.insert_one({"id": "os-h4", "barn_id": BARN, "name": "Dot", "owner_id": KID})     # the minor directly
    db.provider_visits.insert_one(visit("pv-dot", "os-h4", BARN))
    owner, guardian = read(client, KID, "os-h4"), read(client, GUARD, "os-h4")
    assert owner.status_code == 200 and guardian.status_code == 200, (owner.text, guardian.text)
    assert owner.json()["items"][0]["result"]["notes"] == "Fine"
    assert guardian.json()["items"] == owner.json()["items"]


def test_a_refused_reader_off_the_owner_side_sees_no_visit_or_notes(client, isolated_app_database, on):
    # Management (barn-scoped, no notes) and an active leasee still read this route; these are readers with no
    # way in at all.
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "os-vet2", "barn_id": BARN, "role": "veterinarian", "full_name": "Os-Vet2",
                         "email": "os-vet2@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})   # no assignment to the horse
    ROLES["os-vet2"] = "veterinarian"
    try:
        for uid in ("os-vet2", STRANGER, PAYER):                  # a vet with no part in the horse, a stranger, a payer
            out = read(client, uid, "os-h2")
            assert out.status_code in (403, 404), (uid, out.text)
            assert "Fine" not in out.text
    finally:
        ROLES.pop("os-vet2", None)


WORDS = {"notes": "Fine", "service_performed": "Gave EWT", "remaining_work": "Rabies next week"}


def test_management_reads_each_result_without_what_the_provider_typed(client, isolated_app_database, on):
    # Lead decision, 31 Oct 2026 (13:10Z rule, as Care's ledger): barn management reads the outcome, the date
    # worked, the follow-up date and the planned service label, never the provider's typed words, until the
    # owner shares them (FF-46-R008-F1).
    db = seed(isolated_app_database)
    # A correction: version 2 with its own typed words and a follow-up date, so the history holds two entries.
    first = db.provider_visits.find_one({"id": "pv-here"})["results"][0]
    db.provider_visits.update_one({"id": "pv-here"}, {"$push": {"results": {
        **first, "version": 2, "corrects_version": 1, "notes": "Corrected note", "service_performed": "Gave rabies",
        "remaining_work": "Coggins next", "follow_up_due": "2026-12-01"}}})
    out = read(client, MANAGER, "os-h1")
    assert out.status_code == 200, out.text
    item = next(v for v in out.json()["items"] if v["id"] == "pv-here")
    assert item["service"] == "Check" and len(item["result_history"]) == 2
    assert item["result"]["outcome"] == "completed" and item["result"]["performed_on"] == "2026-10-20"
    assert item["result"]["follow_up_due"] == "2026-12-01"
    for typed in ("Corrected note", "Gave rabies", "Coggins next"):
        assert typed not in out.text, typed
    for field, typed in WORDS.items():
        assert field not in item["result"] and all(field not in r for r in item["result_history"]), field
        assert typed not in out.text, typed


def test_the_owner_side_keeps_everything_the_provider_typed(client, isolated_app_database, on):
    seed(isolated_app_database)
    for uid, horse in ((REC, "os-h1"), (GUARD, "os-h2"), (KID, "os-h2")):
        out = read(client, uid, horse)
        assert out.status_code == 200, out.text
        items = out.json()["items"]
        assert items and all({k: v["result"][k] for k in WORDS} == WORDS for v in items), uid


def test_the_provider_who_wrote_them_still_reads_their_own_words(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horse_provider_assignments.insert_one({"id": "os-hpa", "horse_id": "os-h1", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    db.subscriptions.insert_one({"id": "os-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    out = client.get("/api/service-provider/visits", headers=h(VET))
    assert out.status_code == 200, out.text
    for typed in WORDS.values():
        assert typed in out.text, typed


# FF-46-R010: each visit says whether this reader can raise a service complaint about it (core/dispute_cases.py
# offer_visit_complaints), and the intake answers the same way.

def complain(client, uid, visit_id, horse):
    return client.post("/api/disputes", headers=h(uid), json={"kind": "service_complaint", "visit_id": visit_id,
                                                              "horse_id": horse, "summary": "The shoe came loose"})


def named_owners(db):
    """Ace is owned by an adult named on the horse itself, Dot by a minor named on it."""
    db.horses.insert_many([{"id": "os-h4", "barn_id": BARN, "name": "Dot", "owner_id": KID},
                           {"id": "os-h5", "barn_id": BARN, "name": "Ace", "owner_id": STRANGER}])
    db.provider_visits.insert_many([
        visit("pv-dot", "os-h4", BARN), visit("pv-ace", "os-h5", BARN), visit("pv-ace-away", "os-h5", OTHER),
        {**visit("pv-ace-own", "os-h5", BARN), "provider_user_id": STRANGER},
        {**visit("pv-ace-none", "os-h5", BARN), "provider_user_id": None}])


def test_each_visit_says_whether_this_reader_can_complain_and_the_intake_agrees(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,disputes")
    db = seed(isolated_app_database)
    named_owners(db)
    expected = {
        (STRANGER, "os-h5"): {"pv-ace": True, "pv-ace-away": True, "pv-ace-own": False, "pv-ace-none": False},
        (KID, "os-h4"): {"pv-dot": False},                                  # a minor
        (GUARD, "os-h4"): {"pv-dot": False},                                # their guardian: not built yet
        (REC, "os-h1"): {"pv-here": False, "pv-elsewhere": False},          # an owner only through an owner record
    }
    for (uid, horse), visits in expected.items():
        out = read(client, uid, horse)
        assert out.status_code == 200, (uid, out.text)
        assert {v["id"]: v["can_complain"] for v in out.json()["items"]} == visits, uid
        for visit_id, may in visits.items():
            sent = complain(client, uid, visit_id, horse)
            assert (sent.status_code == 201) is may, (uid, visit_id, sent.text)


def test_a_visit_says_nothing_about_complaints_while_disputes_are_off_or_off_the_owner_side(
        client, isolated_app_database, monkeypatch):
    db = seed(isolated_app_database)
    named_owners(db)
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")
    for uid in (STRANGER, MANAGER):
        rows = read(client, uid, "os-h5").json()["items"]
        assert rows and not any("can_complain" in row for row in rows), uid
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,disputes")
    rows = read(client, MANAGER, "os-h5").json()["items"]                   # barn management reads, and files nothing
    assert rows and not any("can_complain" in row for row in rows)
    assert all("can_complain" in row for row in read(client, STRANGER, "os-h5").json()["items"])
