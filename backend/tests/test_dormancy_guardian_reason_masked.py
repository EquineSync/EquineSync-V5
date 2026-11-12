"""A guardian's dormancy reason is masked for every other reader (the lead, 11 Nov 2026), and so is the adult owner's
outside the owner side, so that "Removed" can't mark the horse a minor owns.

When a minor owner's verified guardian ends a dormant provider's access, the provider's grants and assignments on that
horse are recorded with ``guardian_revoked_dormant_provider``, which tells whoever reads it that the horse has a minor
owner. Only the guardian who ended it and the minor's other guardians read it as written; every other reader (barn
staff, a co-owner, a share holder) reads "Removed", as the granted view already shows it. The stored records keep what
was written.

Real application, normal JWT, test DB; the provider dormancy world, ended through its real route."""
import asyncio
import os

from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_dormancy
from core.auth import create_token
from core.provider_dormancy import GUARDIAN_REVOKE_REASON
from test_provider_dormancy import BARN, GUARD, MINE, OWNER, STRANGER, VET, enabled, guardianship, run, seed  # noqa: F401
from test_provider_dormancy import h as dormancy_h

GUARD2, STAFF, MANAGER = "do-guard2", "do-staff", "do-manager"
REMOVED = "Removed"


def h(uid):
    """The dormancy world's headers, and the second guardian's (kept here: its role map is shared by its own tests)."""
    if uid in (GUARD2, MANAGER):
        role = "parent" if uid == GUARD2 else "barn_manager"
        return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}
    return dormancy_h(uid)


def _world(db, client, co_owner=False):
    seed(db)
    if co_owner:   # an adult who co-owns the minor's horse (as secondary_owner_ids names one)
        db.horses.update_one({"id": "do-h3"}, {"$set": {"secondary_owner_ids": [OWNER]}})
    guardianship(db)
    # a second verified guardian of the same minor, as the first
    db.users.insert_one({"id": GUARD2, "barn_id": BARN, "role": "parent", "full_name": "Do-Guard2",
                         "email": "do-guard2@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.account_memberships.insert_one({"id": f"m-{GUARD2}", "user_id": GUARD2, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "parent", "role_status": "active",
                                       "membership_status": "active"})
    db.guardian_links.insert_one({"id": "gl_do2", "barn_id": BARN, "guardian_user_id": GUARD2,
                                  "student_profile_id": "s_do", "status": "active",
                                  "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})
    # the dormant vet's own assignment on the minor's horse, which the guardian's revoke ends too
    db.horse_provider_assignments.insert_one({"id": "do-a3", "horse_id": "do-h3", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    assert run(client)["owners_told"] >= 1
    ended = client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD))
    assert ended.status_code == 200, ended.text
    assert db.horse_access_grants.find_one({"id": "do-g3"})["revoke_reason"] == GUARDIAN_REVOKE_REASON
    assert db.horse_provider_assignments.find_one({"id": "do-a3"})["revoked_reason"] == GUARDIAN_REVOKE_REASON


def _grant_reasons(client, uid):
    got = client.get("/api/horses/do-h3/ledger-access", headers=h(uid))
    if got.status_code != 200:
        return None
    grant = next(i for i in got.json()["items"] if i["id"] == "do-g3")
    return grant.get("revoke_reason"), [s.get("reason") for s in grant.get("history") or [] if s.get("event") == "revoked"]


def _assignment_reason(client, uid):
    got = client.get("/api/horse-ledger/do-h3", headers=h(uid))
    if got.status_code != 200:
        return None
    return next(r for r in got.json()["service_providers"] if r["id"] == "do-a3").get("revoked_reason")


def test_barn_staff_read_removed_where_a_guardian_ended_a_dormant_providers_access(client, isolated_app_database,
                                                                                      enabled):
    db = isolated_app_database
    _world(db, client)
    assert _grant_reasons(client, STAFF) == (REMOVED, [REMOVED])
    assert _assignment_reason(client, STAFF) == REMOVED
    # ending it again answers as the list shows it: the repeat is a no-op that names no minor
    again = client.post("/api/horses/do-h3/ledger-access/do-g3/revoke", headers=h(STAFF), json={"reason": "Tidy up"})
    assert again.status_code == 200 and again.json()["noop"] is True, again.text
    assert again.json()["grant"]["revoke_reason"] == REMOVED
    assert {s.get("reason") for s in again.json()["grant"]["history"] if s.get("event") == "revoked"} == {REMOVED}
    # the records keep what was written
    assert db.horse_access_grants.find_one({"id": "do-g3"})["revoke_reason"] == GUARDIAN_REVOKE_REASON


def test_the_guardian_who_ended_it_and_the_minors_other_guardian_read_it_as_written(client, isolated_app_database,
                                                                                       enabled):
    db = isolated_app_database
    _world(db, client)
    # the access list is theirs to read; the barn's care ledger isn't (404), so nothing there to mask or show
    for uid in (GUARD, GUARD2):
        assert _grant_reasons(client, uid) == (GUARDIAN_REVOKE_REASON, [GUARDIAN_REVOKE_REASON]), uid
        assert _assignment_reason(client, uid) is None, uid


def test_an_adult_co_owner_of_the_minors_horse_reads_removed(client, isolated_app_database, enabled):
    db = isolated_app_database
    _world(db, client, co_owner=True)
    assert _grant_reasons(client, OWNER) == (REMOVED, [REMOVED])
    assert _assignment_reason(client, OWNER) == REMOVED
    assert _grant_reasons(client, GUARD) == (GUARDIAN_REVOKE_REASON, [GUARDIAN_REVOKE_REASON])


def _shown(db, uid):
    """provider_dormancy.shown_reasons on the real records, for a reader no screen admits any more."""
    horse = db.horses.find_one({"id": "do-h3"}, {"_id": 0})
    rows = list(db.horse_access_grants.find({"horse_id": "do-h3"}, {"_id": 0}))

    async def shown():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await provider_dormancy.shown_reasons(motor[os.environ["DB_NAME"]], {"id": uid}, horse, rows,
                                                         field="revoke_reason", history=True)
        finally:
            motor.close()
    return next(r for r in asyncio.run(shown()) if r["id"] == "do-g3")["revoke_reason"]


def test_the_guardian_who_ended_it_keeps_reading_it_after_their_link_ends(client, isolated_app_database, enabled):
    """Whoever ended it reads it as written, guardian now or not; the minor's guardian set alone no longer covers them."""
    db = isolated_app_database
    _world(db, client)
    db.guardian_links.update_one({"id": "gl_do"}, {"$set": {"status": "revoked"}})   # their link ends
    assert _shown(db, GUARD) == GUARDIAN_REVOKE_REASON          # they ended it
    assert _shown(db, GUARD2) == GUARDIAN_REVOKE_REASON         # the minor's guardian now
    assert _shown(db, "do-stranger") == REMOVED                 # anyone else


def _manager(db):
    """A barn manager with no platform role (the world's own staff account is also a platform admin)."""
    db.users.insert_one({"id": MANAGER, "barn_id": BARN, "role": "barn_manager", "full_name": "Do-Manager",
                         "email": "do-manager@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.account_memberships.insert_one({"id": f"m-{MANAGER}", "user_id": MANAGER, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "barn_manager", "role_status": "active",
                                       "membership_status": "active"})


def test_an_adult_owners_dormancy_reason_reads_removed_for_staff_too_so_removed_marks_no_minor(
        client, isolated_app_database, enabled):
    """Were only the guardian's code masked, "Removed" on one horse beside the owner's code on the others would mark
    the horse a minor owns. So barn staff read "Removed" for the adult owner's reason too; the owner side reads its own."""
    db = isolated_app_database
    seed(db)
    _manager(db)
    # an adult co-owner of the owner's horse: on the owner side, though not the one who ended it
    db.horses.update_one({"id": "do-h1"}, {"$set": {"secondary_owner_ids": [STRANGER]}})
    assert run(client)["owners_told"] >= 1
    ended = client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER))   # the adult owner ends the vet on their horses
    assert ended.status_code == 200, ended.text
    assert db.horse_access_grants.find_one({"id": "do-g1"})["revoke_reason"] == "owner_revoked_dormant_provider"
    for uid in (STAFF, MANAGER):
        got = client.get("/api/horses/do-h1/ledger-access", headers=h(uid))
        assert got.status_code == 200, (uid, got.text)
        grant = next(i for i in got.json()["items"] if i["id"] == "do-g1")
        assert grant["revoke_reason"] == REMOVED, uid
        assert {s.get("reason") for s in grant["history"] if s.get("event") == "revoked"} == {REMOVED}, uid
    for uid in (OWNER, STRANGER):   # who ended it, and a co-owner on the owner side who didn't
        got = client.get("/api/horses/do-h1/ledger-access", headers=h(uid)).json()
        assert next(i for i in got["items"] if i["id"] == "do-g1")["revoke_reason"] == "owner_revoked_dormant_provider", uid


def test_a_plain_barn_manager_reads_removed_for_the_guardians_reason(client, isolated_app_database, enabled):
    db = isolated_app_database
    _manager(db)
    _world(db, client)
    assert _grant_reasons(client, MANAGER) == (REMOVED, [REMOVED])
    assert _assignment_reason(client, MANAGER) == REMOVED
