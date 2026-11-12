"""A barn's group visit (Care FF-10 contract (D), lead 1 Nov 2026): on a visit request from a group visit, each horse's
owner side is told when the visit is planned, rescheduled, cancelled or declined; in-app, with none of the
provider's words. core/provider_visit_requests.tell_owner_side. Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "gn-barn"
VET, MANAGER, OWNER1, KID, GUARD, LESSEE, NEWOWNER = ("gn-vet", "gn-mgr", "gn-owner1", "gn-kid", "gn-guard",
                                                      "gn-lessee", "gn-new")
ROLES = {VET: "veterinarian", MANAGER: "barn_manager", OWNER1: "horse_owner", KID: "horse_owner", GUARD: "parent",
         LESSEE: "horse_owner", NEWOWNER: "horse_owner"}
GROUP = {"kind": "care_group_visit", "id": "cgv_gn_1"}
SECRET = "Provider private reason"


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")


def later(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Group Barn", "status": "active", "timezone": "America/Chicago"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17", "student_profile_id": "s_gn"} if uid == KID else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "s_gn", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": KID})
    db.guardian_links.insert_one({"id": "gl_gn", "barn_id": BARN, "guardian_user_id": GUARD,
                                  "student_profile_id": "s_gn", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})
    db.subscriptions.insert_one({"id": "gn-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    db.horses.insert_many([{"id": "gn-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER1,
                            "lessee_user_ids": [LESSEE]},
                           {"id": "gn-h2", "barn_id": BARN, "name": "Pip", "owner_id": KID}])
    db.horse_access_grants.insert_one({"id": "gn-lease", "barn_id": BARN, "horse_id": "gn-h1", "grant_type": "lessee",
                                       "grantee_user_id": LESSEE, "status": "active", "scope": ["read", "request"],
                                       "ends_at": later(days=30)})
    for hid in ("gn-h1", "gn-h2"):
        db.horse_provider_assignments.insert_one({"id": f"gn-a-{hid}", "horse_id": hid, "barn_id": BARN,
                                                  "provider_user_id": VET, "status": "active", "category": "vet"})
    return db


def ask(client, source=GROUP, horses=("gn-h1", "gn-h2")):
    out = client.post("/api/provider-visit-requests", headers=h(MANAGER), json={
        "provider_user_id": VET, "horse_ids": list(horses), "category": "vet", "service": "Spring vaccines",
        "preferred_timing": {"mode": "day", "day": later(days=6)[:10]}, "respond_by": later(days=3),
        **({"source": source} if source else {})})
    assert out.status_code == 201, out.text
    return out.json()["id"]


def accept(client, rid):
    out = client.post(f"/api/service-provider/visit-requests/{rid}/accept", headers=h(VET))
    assert out.status_code == 200, out.text
    return out.json()["visit_id"]


def told(db, event):
    return sorted((n["user_id"], n["subject_horse_ids"][0]) for n in
                  db.notifications.find({"event_type": f"provider_visit.group_{event}"}, {"_id": 0}))


def visit(db, vid):
    return db.provider_visits.find_one({"id": vid}, {"_id": 0})


def test_planned_tells_each_horses_owner_side_once_and_no_one_else(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    accept(client, ask(client))
    # Bella: the owner and the active leasee. Pip: the minor's verified guardian, never the minor.
    assert told(db, "planned") == sorted([(OWNER1, "gn-h1"), (LESSEE, "gn-h1"), (GUARD, "gn-h2")])
    note = db.notifications.find_one({"event_type": "provider_visit.group_planned", "user_id": OWNER1})
    assert "Bella" in note["title"] and "Gn-Vet" in note["title"] and note.get("link") is None
    assert not db.notifications.find_one({"event_type": {"$regex": "^provider_visit.group_"},
                                          "user_id": {"$in": [KID, MANAGER, VET]}})


def test_a_request_not_from_a_group_visit_tells_the_owner_side_nothing(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    accept(client, ask(client, source=None))
    assert db.notifications.count_documents({"event_type": {"$regex": "^provider_visit.group_"}}) == 0


def test_declined_is_told_without_the_providers_reason(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    rid = ask(client)
    out = client.post(f"/api/service-provider/visit-requests/{rid}/decline", headers=h(VET), json={"reason": SECRET})
    assert out.status_code == 200, out.text
    assert told(db, "declined") == sorted([(OWNER1, "gn-h1"), (LESSEE, "gn-h1"), (GUARD, "gn-h2")])
    assert SECRET not in str(list(db.notifications.find({"event_type": "provider_visit.group_declined"})))


def test_each_reschedule_and_a_cancel_are_told_without_the_providers_reason(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    vid = accept(client, ask(client))
    for days in (8, 9):
        out = client.post(f"/api/service-provider/visits/{vid}/reschedule", headers=h(VET), json={
            "timing": {"mode": "day", "day": later(days=days)[:10]}, "reason": SECRET,
            "expected_revision": visit(db, vid)["revision"]})
        assert out.status_code == 200, out.text
    assert len(told(db, "rescheduled")) == 2 * 3                    # every person, once per reschedule
    out = client.post(f"/api/service-provider/visits/{vid}/cancel", headers=h(VET),
                      json={"reason": SECRET, "expected_revision": visit(db, vid)["revision"]})
    assert out.status_code == 200, out.text
    assert told(db, "cancelled") == sorted([(OWNER1, "gn-h1"), (LESSEE, "gn-h1"), (GUARD, "gn-h2")])
    assert SECRET not in str(list(db.notifications.find({"event_type": {"$regex": "^provider_visit.group_"}})))


def test_a_replayed_accept_tells_no_one_twice(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    rid = ask(client)
    accept(client, rid)
    accept(client, rid)                                             # the accept replays
    assert len(told(db, "planned")) == 3


def test_recipients_are_whoever_owns_the_horse_when_the_notice_is_written(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    rid = ask(client, horses=("gn-h1",))
    db.horses.update_one({"id": "gn-h1"}, {"$set": {"owner_id": NEWOWNER, "lessee_user_ids": []}})   # sold
    accept(client, rid)
    assert told(db, "planned") == [(NEWOWNER, "gn-h1")]


def test_the_notice_opens_the_owners_horse_page(client, isolated_app_database, on):
    from core.notification_links import link_for
    db = seed(isolated_app_database)
    accept(client, ask(client, horses=("gn-h1",)))
    note = db.notifications.find_one({"event_type": "provider_visit.group_planned", "user_id": OWNER1}, {"_id": 0})
    assert link_for(note, {"role": "horse_owner"}) == ("/owner/horses/gn-h1", "Open horse")


def test_a_failed_notice_never_fails_the_providers_accept(client, isolated_app_database, on, monkeypatch):
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)

    async def broken(*a, **k):
        raise RuntimeError("database unreachable")
    monkeypatch.setattr(vr, "_owner_side", broken)
    rid = ask(client)
    assert accept(client, rid)
    assert db.provider_visit_requests.find_one({"id": rid})["status"] == "accepted"


def test_a_requester_who_owns_a_horse_on_the_group_hears_changes_they_get_no_other_notice_of(
        client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "gn-h1"}, {"$set": {"owner_id": MANAGER, "lessee_user_ids": []}})
    vid = accept(client, ask(client))                           # the barn's request (Pip is not the manager's)
    assert (MANAGER, "gn-h1") not in told(db, "planned")         # told as the requester instead
    out = client.post(f"/api/service-provider/visits/{vid}/reschedule", headers=h(VET), json={
        "timing": {"mode": "day", "day": later(days=8)[:10]}, "expected_revision": visit(db, vid)["revision"]})
    assert out.status_code == 200, out.text
    assert (MANAGER, "gn-h1") in told(db, "rescheduled")


def test_a_failed_lookup_never_fails_the_providers_reschedule(client, isolated_app_database, on, monkeypatch):
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)
    vid = accept(client, ask(client))
    monkeypatch.setattr(vr, "COLLECTION", None)                 # the request lookup now raises
    out = client.post(f"/api/service-provider/visits/{vid}/reschedule", headers=h(VET), json={
        "timing": {"mode": "day", "day": later(days=8)[:10]}, "expected_revision": visit(db, vid)["revision"]})
    assert out.status_code == 200, out.text


def test_a_retried_accept_tells_the_owner_side_an_earlier_accept_did_not(client, isolated_app_database, on,
                                                                        monkeypatch):
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)
    rid = ask(client)
    real = vr.tell_owner_side

    async def stopped(*a, **k):                                  # the accept stopped before telling anyone
        return 0
    monkeypatch.setattr(vr, "tell_owner_side", stopped)
    accept(client, rid)
    assert told(db, "planned") == []
    monkeypatch.setattr(vr, "tell_owner_side", real)
    accept(client, rid)                                          # the retry
    assert len(told(db, "planned")) == 3
    accept(client, rid)
    assert len(told(db, "planned")) == 3                         # and once only


@pytest.mark.parametrize("since", ["cancelled", "done"])
def test_a_retried_accept_never_tells_planned_about_a_visit_since_cancelled_or_done(client, isolated_app_database, on,
                                                                                   since):
    db = seed(isolated_app_database)
    rid = ask(client, horses=("gn-h1",))
    vid = accept(client, rid)
    if since == "cancelled":
        out = client.post(f"/api/service-provider/visits/{vid}/cancel", headers=h(VET),
                          json={"expected_revision": visit(db, vid)["revision"]})
    else:   # results recorded: the stored status stays "planned"
        out = client.post(f"/api/service-provider/visits/{vid}/results", headers=h(VET), json={
            "horse_id": "gn-h1", "outcome": "completed", "expected_revision": visit(db, vid)["revision"]})
    assert out.status_code == 200, out.text
    db.horses.update_one({"id": "gn-h1"}, {"$set": {"owner_id": NEWOWNER, "lessee_user_ids": []}})   # sold since
    accept(client, rid)                                          # a late retry of the accept
    assert NEWOWNER not in {u for u, _ in told(db, "planned")}
