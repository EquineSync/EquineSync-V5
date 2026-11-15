"""Provider visit notes reach a share's recipient only when the owner side issued the share (the lead, 15 Nov 2026).

The founder, 31 Oct 2026: provider notes "should stay guarded and only be shared at owner's approval". A share (the
FD-27 granted view, core/horse_ledger_grants.compose_granted_view) is issued by the owner side, the assigned trainer or
the barn's admin or manager; only the owner side's is the owner's approval. So the view carries the horse's provider
visit notes only when the share's issuer decides as the owner now (horse_ledger_grants.decides_as_owner: an owner or
co-owner, a person on an owner record, or a known minor owner's guardian through a link with
GUARDIAN_GRANT_AUTHORITY_SCOPE; never someone the owner removed). Decided at read time, failing closed. A withheld
section is empty and marked owner_only, on every such share whether or not notes exist. EquineSync support's every-barn
view, a provider's own notes and a successor provider's are unchanged.

Real Mongo through the app's test database; the dormancy suite's barn, people and minor owner."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection

import test_provider_dormancy as dorm
from core import horse_ledger_grants as hlg

TRAINER, CO_OWNER, RECORD_PERSON = "nf-trainer", "nf-co-owner", "nf-record-person"
EMPTY = {"shown": 0, "truncated": False, "cap": 100, "owner_only": True}


def _world(db):
    dorm.seed(db)
    dorm.guardianship(db)   # the kid's guardian, through a link with RELATIONSHIP_ADMINISTRATION
    for uid, role in ((TRAINER, "trainer"), (CO_OWNER, "horse_owner"), (RECORD_PERSON, "horse_owner")):
        db.users.insert_one({"id": uid, "barn_id": dorm.BARN, "role": role, "full_name": uid.title(),
                             "email": f"{uid}@example.invalid", "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.update_one({"id": "do-h1"}, {"$set": {"trainer_id": TRAINER, "secondary_owner_ids": [CO_OWNER]}})
    db.owners.insert_one({"id": "nf-record", "barn_id": dorm.BARN, "name": "Record owner", "user_id": RECORD_PERSON})
    db.horses.insert_one({"id": "nf-h-rec", "barn_id": dorm.BARN, "name": "Recorded", "owner_id": "nf-record"})
    for horse in ("do-h1", "do-h3", "nf-h-rec"):
        db.provider_visit_notes.insert_one({"id": f"note-{horse}", "provider_user_id": dorm.VET, "provider_name": "Vet",
                                            "horse_id": horse, "barn_id": dorm.BARN, "category": "exam",
                                            "title": "Hoof check", "notes": "Typed words", "visit_date": "2026-11-01",
                                            "created_at": "2026-11-01T00:00:00+00:00"})


def _view(db, horse_id, issuer, **kw):
    horse = db.horses.find_one({"id": horse_id}, {"_id": 0})
    grant = {"id": f"g-{horse_id}-{issuer}", "horse_id": horse_id, "category": "buyer", "redactions": [],
             **({"granted_by_user_id": issuer} if issuer else {})}

    async def compose():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(motor[os.environ["DB_NAME"]], horse, grant, **kw)
        finally:
            motor.close()
    return asyncio.run(compose())


def _notes(view):
    return [n["id"] for n in view["provider_visit_notes"]]


@pytest.mark.parametrize("horse_id, issuer", [
    ("do-h1", dorm.OWNER),          # the owner
    ("do-h1", CO_OWNER),            # a co-owner
    ("nf-h-rec", RECORD_PERSON),    # a person on the owner record the horse names
    ("do-h3", dorm.GUARD),          # a minor owner's guardian, through a link with the grant-authority scope
])
def test_a_share_the_owner_side_issued_carries_the_provider_notes(isolated_app_database, horse_id, issuer):
    db = isolated_app_database
    _world(db)
    view = _view(db, horse_id, issuer)
    assert _notes(view) == [f"note-{horse_id}"]
    assert view["sections"]["provider_visit_notes"] == {"shown": 1, "truncated": False, "cap": 100}   # no owner_only


@pytest.mark.parametrize("issuer", [TRAINER, "do-staff", dorm.STRANGER, None, "nf-no-such-user"])
def test_a_share_the_owner_side_did_not_issue_carries_no_provider_notes(isolated_app_database, issuer):
    """The assigned trainer, the barn's admin, someone with no standing, no issuer, an issuer whose account is gone."""
    db = isolated_app_database
    _world(db)
    view = _view(db, "do-h1", issuer)
    assert _notes(view) == []
    assert view["sections"]["provider_visit_notes"] == EMPTY   # empty, and marked as the owner's to share


def test_the_owner_only_marker_is_the_same_whether_or_not_notes_exist(isolated_app_database):
    """A horse with no provider notes: a trainer's share reads exactly as one on a horse with notes (EMPTY, marked), and
    the owner's carries no marker, so the marker says nothing about whether any note exists."""
    db = isolated_app_database
    _world(db)
    db.horses.insert_one({"id": "nf-h-none", "barn_id": dorm.BARN, "name": "Quiet", "owner_id": dorm.OWNER,
                          "trainer_id": TRAINER})
    assert _view(db, "nf-h-none", TRAINER)["sections"]["provider_visit_notes"] == EMPTY
    assert _view(db, "do-h1", TRAINER)["sections"]["provider_visit_notes"] == EMPTY
    assert _view(db, "nf-h-none", dorm.OWNER)["sections"]["provider_visit_notes"] == {"shown": 0, "truncated": False,
                                                                                      "cap": 100}


@pytest.mark.parametrize("issuer", [dorm.KID, dorm.PAYER])
def test_someone_who_reads_as_the_owner_side_but_does_not_act_carries_none(isolated_app_database, issuer):
    """A known minor owner who issued the share themselves, and an adult with only a paying-account
    link: both read the horse's access as the owner side, and neither acts as its owner (owner_standing)."""
    db = isolated_app_database
    _world(db)
    assert _notes(_view(db, "do-h3", issuer)) == []


def test_a_guardian_without_the_grant_authority_scope_does_not_carry_them(isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.guardian_links.update_one({"id": "gl_do"}, {"$set": {"authority_scopes": []}})
    assert _notes(_view(db, "do-h3", dorm.GUARD)) == []


def test_a_guardian_the_owner_removed_no_longer_carries_them(isolated_app_database):
    """A guardian with the grant-authority scope whom the owner side removed from the horse (FD-27's removed list):
    access they gave others stays, but no longer with the provider notes (decides_as_owner)."""
    db = isolated_app_database
    _world(db)
    assert _notes(_view(db, "do-h3", dorm.GUARD)) == ["note-do-h3"]
    db.horses.update_one({"id": "do-h3"}, {"$set": {hlg.REMOVED_FIELD: [dorm.GUARD]}})
    assert _notes(_view(db, "do-h3", dorm.GUARD)) == []


def test_an_issuer_who_has_since_lost_owner_standing_stops_carrying_them(isolated_app_database):
    db = isolated_app_database
    _world(db)
    assert _notes(_view(db, "do-h1", dorm.OWNER)) == ["note-do-h1"]
    db.horses.update_one({"id": "do-h1"}, {"$set": {"owner_id": dorm.STRANGER}})   # the horse changed hands
    assert _notes(_view(db, "do-h1", dorm.OWNER)) == []


def test_an_issuer_who_cannot_be_read_carries_none(isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    real = AsyncIOMotorCollection.find_one

    def find_one(self, filter=None, *args, **kwargs):
        if self.name == "users" and isinstance(filter, dict) and filter.get("id") == dorm.OWNER:
            async def boom():
                raise RuntimeError("synthetic: the users collection is unreachable")
            return boom()
        return real(self, filter, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
    view = _view(db, "do-h1", dorm.OWNER)
    assert _notes(view) == [] and view["sections"]["provider_visit_notes"] == EMPTY


def test_support_reads_the_notes_whoever_issued_the_share(isolated_app_database):
    db = isolated_app_database
    _world(db)
    assert _notes(_view(db, "do-h1", "do-staff", every_barn=True)) == ["note-do-h1"]


def _review(db, issuer):
    horse = db.horses.find_one({"id": "do-h1"}, {"_id": 0})
    checked = {"horse": horse, "issuer_id": issuer, "kind": "share", "category": "buyer", "redactions": [],
               "ends_at": None, "grantee": None, "email": "buyer@example.invalid", "purpose": "Pre-purchase look",
               "note": None}

    async def review():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.review_share(motor[os.environ["DB_NAME"]], checked)
        finally:
            motor.close()
    return asyncio.run(review())


@pytest.mark.parametrize("issuer, shown", [(dorm.OWNER, ["note-do-h1"]), (TRAINER, [])])
def test_the_review_shows_the_notes_the_issued_share_will(isolated_app_database, issuer, shown):
    """Review (FF-07-R003, "the exact projection"): the reviewer is the issuer, so the owner reviews the notes the
    recipient will read, and a trainer's review shows none, as their share will."""
    db = isolated_app_database
    _world(db)
    review = _review(db, issuer)
    assert [n["id"] for n in review["projection"]["provider_visit_notes"]] == shown
    issued = _view(db, "do-h1", issuer)
    assert _notes(issued) == shown


def test_the_owners_and_the_trainers_review_versions_differ(isolated_app_database):
    """The version the issue is checked against is hashed over the issuer's projection, so it differs between an
    owner's review (with the notes) and a trainer's (without them, marked as the owner's to share)."""
    db = isolated_app_database
    _world(db)
    owner, trainer = _review(db, dorm.OWNER), _review(db, TRAINER)
    assert trainer["projection"]["sections"]["provider_visit_notes"].get("owner_only") is True
    assert "owner_only" not in owner["projection"]["sections"]["provider_visit_notes"]
    assert owner["projection_version"] != trainer["projection_version"]


def test_a_recipient_with_several_shares_keeps_the_owner_approved_notes(client, isolated_app_database):
    """The ledger view shows the least-redacted of a recipient's shares. When that one was issued by the barn and
    another by the owner, the owner's approval still carries the notes."""
    db = isolated_app_database
    _world(db)
    db.horse_access_grants.update_one({"id": "do-g1"}, {"$set": {"redactions": ["owner_identity"]}})   # the owner's
    db.horse_access_grants.insert_one({**db.horse_access_grants.find_one({"id": "do-g1"}, {"_id": 0}), "id": "nf-barn-g",
                                       "granted_by_user_id": "do-staff", "granted_by_role": "admin", "redactions": []})
    got = client.get("/api/horses/do-h1/ledger-view", headers=dorm.h(dorm.VET))
    assert got.status_code == 200, got.text
    assert [n["id"] for n in got.json()["provider_visit_notes"]] == ["note-do-h1"]
    db.horse_access_grants.delete_one({"id": "do-g1"})   # only the barn's share left: no notes
    got = client.get("/api/horses/do-h1/ledger-view", headers=dorm.h(dorm.VET))
    assert got.status_code == 200 and got.json()["provider_visit_notes"] == []


# ---- (a) the provider's operating center, (b) a share's preview (the lead, 15 Nov 2026) ------------------------------

def _note(db, nid, horse_id, provider):
    db.provider_visit_notes.insert_one({"id": nid, "provider_user_id": provider, "provider_name": provider.title(),
                                        "horse_id": horse_id, "barn_id": dorm.BARN, "category": "exam",
                                        "title": f"Title {nid}", "visit_date": "2026-11-02",
                                        "created_at": "2026-11-02T00:00:00+00:00"})


def _center_notes(client):
    got = client.get("/api/service-provider/operating-center", headers=dorm.h(dorm.VET))
    assert got.status_code == 200, got.text
    return {n["id"] for n in got.json()["visit_notes"]}


def test_the_operating_center_shows_another_providers_notes_only_under_an_owner_issued_share(client,
                                                                                            isolated_app_database):
    """do-h1: the vet holds the owner's share (do-g1). do-h2: a barn assignment only (do-a2). nf-h-t: a share the
    trainer issued. Another provider's note shows only on do-h1; the vet's own notes show on every horse."""
    db = isolated_app_database
    _world(db)
    db.horse_provider_assignments.update_one({"id": "do-a2"}, {"$set": {"category": "vet"}})   # a vet's assignment
    db.horses.insert_one({"id": "nf-h-t", "barn_id": dorm.BARN, "name": "Trained", "owner_id": dorm.OWNER,
                          "trainer_id": TRAINER})
    db.horse_access_grants.insert_one({**db.horse_access_grants.find_one({"id": "do-g1"}, {"_id": 0}), "id": "nf-g-t",
                                       "horse_id": "nf-h-t", "granted_by_user_id": TRAINER, "granted_by_role": "trainer"})
    _note(db, "other-on-owner-share", "do-h1", dorm.BUSY)
    _note(db, "other-on-assignment", "do-h2", dorm.BUSY)
    _note(db, "other-on-trainer-share", "nf-h-t", dorm.BUSY)
    _note(db, "mine-on-assignment", "do-h2", dorm.VET)
    _note(db, "mine-on-trainer-share", "nf-h-t", dorm.VET)
    shown = _center_notes(client)
    assert {"other-on-owner-share", "mine-on-assignment", "mine-on-trainer-share"} <= shown
    assert not {"other-on-assignment", "other-on-trainer-share"} & shown
    db.horses.update_one({"id": "do-h1"}, {"$set": {"owner_id": dorm.STRANGER}})   # the owner who issued it sold
    assert "other-on-owner-share" not in _center_notes(client)


def _preview(client, uid, grant_id="do-g1"):
    role = dorm.ROLES.get(uid) or ("trainer" if uid == TRAINER else "horse_owner")
    from core.auth import create_token
    headers = {"Authorization": "Bearer " + create_token(uid, role, dorm.BARN), "X-Active-Barn": dorm.BARN}
    return client.get(f"/api/horses/do-h1/ledger-view?grant_id={grant_id}", headers=headers)


def test_a_preview_carries_the_notes_only_for_the_owner_side(client, isolated_app_database):
    """The owner previewing their own share sees what the recipient does, notes included; the barn's admin and the
    assigned trainer may preview the same share but read no provider notes."""
    db = isolated_app_database
    _world(db)
    owner = _preview(client, dorm.OWNER)
    assert owner.status_code == 200, owner.text
    assert [n["id"] for n in owner.json()["provider_visit_notes"]] == ["note-do-h1"]
    assert "preview_notes_withheld" not in owner.json()   # the owner's preview is the whole view
    for uid in ("do-staff", TRAINER):
        seen = _preview(client, uid)
        assert seen.status_code == 200, (uid, seen.text)
        assert seen.json()["provider_visit_notes"] == [], uid
        assert seen.json()["preview_notes_withheld"] is True, uid   # so the banner says the recipient sees more


def test_a_preview_of_a_share_that_carries_no_notes_withholds_nothing(client, isolated_app_database):
    """The barn's admin previewing a share the trainer issued sees what its recipient does: no notes, and no line saying
    the recipient sees any. The recipient reading it sees the same."""
    db = isolated_app_database
    _world(db)
    db.horse_access_grants.insert_one({**db.horse_access_grants.find_one({"id": "do-g1"}, {"_id": 0}), "id": "nf-g-tr",
                                       "granted_by_user_id": TRAINER, "granted_by_role": "trainer"})
    db.horse_access_grants.delete_one({"id": "do-g1"})
    seen = _preview(client, "do-staff", grant_id="nf-g-tr")
    assert seen.status_code == 200, seen.text
    assert seen.json()["provider_visit_notes"] == [] and "preview_notes_withheld" not in seen.json()
    got = client.get("/api/horses/do-h1/ledger-view", headers=dorm.h(dorm.VET))
    assert got.status_code == 200 and got.json()["provider_visit_notes"] == [] and "preview_notes_withheld" not in got.json()


def test_the_operating_center_follows_the_owner_share_onto_a_merged_away_profile(client, isolated_app_database):
    """Another provider's note left on a profile merged into a horse (#1371) shows where that horse's own would: under
    the owner's share (do-h1), and not under the trainer's (nf-h-t)."""
    db = isolated_app_database
    _world(db)
    db.horses.insert_one({"id": "nf-h-t", "barn_id": dorm.BARN, "name": "Trained", "owner_id": dorm.OWNER,
                          "trainer_id": TRAINER})
    db.horse_access_grants.insert_one({**db.horse_access_grants.find_one({"id": "do-g1"}, {"_id": 0}), "id": "nf-g-t",
                                       "horse_id": "nf-h-t", "granted_by_user_id": TRAINER, "granted_by_role": "trainer"})
    for dup, kept in (("nf-dup-owner", "do-h1"), ("nf-dup-trainer", "nf-h-t")):
        db.horses.insert_one({"id": dup, "barn_id": dorm.BARN, "name": dup, "lifecycle_state": "merged",
                              "merged_into_horse_id": kept})
        db.horse_merge_runs.insert_one({"id": f"run-{dup}", "merge_id": f"run-{dup}", "source_horse_id": dup,
                                        "target_horse_id": kept, "barn_id": dorm.BARN, "state": "completed",
                                        "created_at": "2026-10-01T00:00:00+00:00"})
        _note(db, f"other-on-{dup}", dup, dorm.BUSY)
    shown = _center_notes(client)
    assert "other-on-nf-dup-owner" in shown
    assert "other-on-nf-dup-trainer" not in shown


def test_a_withholding_preview_of_an_ended_share_says_both(client, isolated_app_database):
    """The barn's admin previews the owner's share after it ended: the preview gives its state and still says the notes
    were withheld from it, so the page can say the recipient saw them."""
    db = isolated_app_database
    _world(db)
    db.horse_access_grants.update_one({"id": "do-g1"}, {"$set": {"status": "revoked"}})
    seen = _preview(client, "do-staff")
    assert seen.status_code == 200, seen.text
    body = seen.json()
    assert body["share_state"] == "revoked" and body["preview_notes_withheld"] is True
    assert body["provider_visit_notes"] == [] and body["sections"]["provider_visit_notes"] == EMPTY


def test_the_recipient_opening_an_owner_issued_share_by_grant_id_reads_the_notes(client, isolated_app_database):
    """Recipients open a share from their list by ?grant_id= (HorseLedgerAccessPanel's open link): the owner's share
    (do-g1) carries the notes, a trainer's share opened the same way carries none."""
    db = isolated_app_database
    _world(db)
    got = client.get("/api/horses/do-h1/ledger-view?grant_id=do-g1", headers=dorm.h(dorm.VET))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["preview"] is False and [n["id"] for n in body["provider_visit_notes"]] == ["note-do-h1"]
    assert "owner_only" not in body["sections"]["provider_visit_notes"] and "preview_notes_withheld" not in body
    db.horse_access_grants.insert_one({**db.horse_access_grants.find_one({"id": "do-g1"}, {"_id": 0}), "id": "nf-g-tr",
                                       "granted_by_user_id": TRAINER, "granted_by_role": "trainer"})
    got = client.get("/api/horses/do-h1/ledger-view?grant_id=nf-g-tr", headers=dorm.h(dorm.VET))
    assert got.status_code == 200 and got.json()["provider_visit_notes"] == []
    assert got.json()["sections"]["provider_visit_notes"] == EMPTY
