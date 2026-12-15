"""FU-HLC-01 slice 1: the horse profile photo (core/horse_photo.py, routes/horse_photos.py), behind
``HLC_FEATURES=horse_profile_photo``.

Against the real application and a real MongoDB replica set, with an in-memory object store. The people, horses and
merge are PR 0's (test_horse_profile_edit_rule), so "the same rule as PATCH /horses/{id}" is asked of the same cases:

- the three photo routes give every person PATCH's answer, refusal sentence included; the API admits the owner, a
  co-owner and a minor owner's guardian as PATCH does, though no slice 1 screen names them;
- the guards before the rule (session, facility, limited trial, a horse the person can read) and the merged refusal,
  including a merge that lands between an upload and its confirmation;
- ``may_edit_profile``, the rule as yes or no: equal to PATCH for everyone, and no for another barn, a removed
  custodian, an expired limited trial, a disabled facility and a read-only barn; any other failure is raised;
- the reads: the list gives the thumbnail link, the single the display link and a ``photo`` block whose ``can_edit``
  is ``may_edit_profile``; a typed address shows until a photo is confirmed and is cleared then; a fellow member gets
  ``photo_url`` and no block; a provider gets it under its redactions with ``can_edit`` false;
- with the switch off: the routes answer 404 to anyone, and both reads equal the stored rows though media rows exist;
- the audit rows, a change of owner, the statement, and the source pins (seeds, horse deletion, the browser's limits).
"""
from __future__ import annotations

import ast
import asyncio
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_photo, horse_profile_writes
from core import media_attachments as ma
from core.mongo import mongo_client_kwargs
from test_horse_profile_edit_rule import BARN, MANAGEMENT, MERGED, PEOPLE, REFUSED, _edit, _headers, _merge, _seed
from test_media_attachments import DISPLAY, THUMB, Store

ROOT = Path(__file__).resolve().parents[2]
TYPED = "https://typed.example/rio-at-the-show.jpg"
NO_PERSON = {"key": "no_person_v1", "text": "No person can be recognised in this photo."}
BODY = {"display": {"mime_type": "image/jpeg", "byte_size": len(DISPLAY), "width": 1600, "height": 1200},
        "thumb": {"mime_type": "image/jpeg", "byte_size": len(THUMB), "width": 640, "height": 480},
        "statement_key": NO_PERSON["key"]}

# Everyone of PR 0's matrix on the horse that matters to them.
EVERYONE = [(uid, "er_h_owned") for uid in PEOPLE if uid not in ("er_minor", "er_stranger", "er_removed")] + [
    ("er_minor", "er_h_minor"), ("er_guardian", "er_h_minor"), ("er_stranger", "er_h_minor"),
    ("er_removed", "er_h_fenced"), ("er_manager", "er_h_fenced"), ("er_vet", "er_h_of_er_vet")]


@pytest.fixture
def store(monkeypatch):
    fake = Store()
    monkeypatch.setattr("storage.get_provider", lambda: fake)
    monkeypatch.setenv("HLC_FEATURES", "horse_profile_photo")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    ma.reset_link_cache()
    return fake


def _intent(client, uid, horse="er_h_owned", **over):
    return client.post(f"/api/horses/{horse}/photo/upload-intent", headers=_headers(uid), json={**BODY, **over})


def _confirm(client, uid, horse, media_id):
    return client.post(f"/api/horses/{horse}/photo/{media_id}/confirm", headers=_headers(uid))


def _remove(client, uid, horse="er_h_owned"):
    return client.delete(f"/api/horses/{horse}/photo", headers=_headers(uid))


def _save(client, store, uid="er_manager", horse="er_h_owned"):
    started = _intent(client, uid, horse)
    assert started.status_code == 201, started.text
    intent = started.json()
    store.put(intent, "display", DISPLAY)
    store.put(intent, "thumb", THUMB)
    done = _confirm(client, uid, horse, intent["media_id"])
    assert done.status_code == 200, done.text
    return intent["media_id"]


def _one(client, uid, horse="er_h_owned"):
    return client.get(f"/api/horses/{horse}", headers=_headers(uid))


def _listed(client, uid, horse="er_h_owned"):
    got = client.get("/api/horses", headers=_headers(uid))
    assert got.status_code == 200, got.text
    return next(h for h in got.json() if h["id"] == horse)


def _media(db, **query):
    return list(db[ma.COLLECTION].find(query, {"_id": 0}))


def _answer(response):
    return response.status_code, response.json().get("detail")


# ---- the rule: the same answer as PATCH ----

@pytest.mark.parametrize("uid, horse", EVERYONE, ids=[f"{uid} on {horse}" for uid, horse in EVERYONE])
def test_starting_an_upload_gives_everyone_the_answer_patch_gives(client, isolated_app_database, store, uid, horse):
    db = isolated_app_database
    _seed(db, client)
    started = _intent(client, uid, horse)
    edited = _edit(client, uid, horse)
    if edited.status_code == 200:
        assert started.status_code == 201, started.text
    else:
        assert _answer(started) == _answer(edited), (started.text, edited.text)
        assert _media(db, subject_id=horse) == []


@pytest.mark.parametrize("uid, horse, status, detail", [
    ("er_groom", "er_h_owned", 403, REFUSED), ("er_student", "er_h_owned", 403, REFUSED),
    ("er_other_owner", "er_h_owned", 403, REFUSED), ("er_vet", "er_h_owned", 403, REFUSED),
    ("er_minor", "er_h_minor", 403, None), ("er_outsider", "er_h_owned", 404, "Horse not found"),
    ("er_removed", "er_h_fenced", 404, "Horse not found"),
], ids=["a groom", "a working student", "another owner", "a vet", "a minor owner", "another barn", "a removed custodian"])
def test_confirm_and_remove_refuse_the_same_people_with_the_same_words(client, isolated_app_database, store, uid, horse,
                                                                      status, detail):
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store, "er_manager", horse)
    edited = _edit(client, uid, horse)
    assert edited.status_code == status
    # The rule comes before the upload is looked up: an unknown upload gets the same answer as a real one.
    for answer in (_confirm(client, uid, horse, media_id), _confirm(client, uid, horse, "med_unknown"),
                   _remove(client, uid, horse)):
        assert _answer(answer) == _answer(edited), answer.text
    if detail:
        assert edited.json()["detail"] == detail
    assert {r["status"] for r in _media(db, subject_id=horse)} == {ma.STATUS_CURRENT}


@pytest.mark.parametrize("uid, horse", [("er_owner", "er_h_owned"), ("er_co_owner", "er_h_owned"),
                                        ("er_guardian", "er_h_minor"), ("er_trainer", "er_h_owned")]
                         + [(uid, "er_h_owned") for uid in MANAGEMENT])
def test_someone_who_may_edit_the_profile_saves_replaces_and_removes_its_photo(client, isolated_app_database, store,
                                                                                uid, horse):
    db = isolated_app_database
    _seed(db, client)
    version = db.horses.find_one({"id": horse}).get(horse_profile_writes.VERSION_FIELD, 0)
    first = _save(client, store, uid, horse)
    # A confirmed photo moves the profile's version on, with no typed address to clear too.
    assert db.horses.find_one({"id": horse})[horse_profile_writes.VERSION_FIELD] == version + 1
    second = _save(client, store, uid, horse)
    assert {r["media_id"] for r in _media(db, subject_id=horse, status=ma.STATUS_CURRENT)} == {second}
    assert {r["status"] for r in _media(db, media_id=first)} == {ma.STATUS_REPLACED}
    removed = _remove(client, uid, horse)
    assert removed.status_code == 200, removed.text
    assert removed.json()["removed"] is True and removed.json()["photo"]["source"] == "none"
    assert _media(db, subject_id=horse, status=ma.STATUS_CURRENT) == []


# ---- before the rule, and a merged profile ----

def test_no_session_is_refused(client, isolated_app_database, store):
    _seed(isolated_app_database, client)
    assert client.post("/api/horses/er_h_owned/photo/upload-intent", json=BODY).status_code == 401
    assert client.delete("/api/horses/er_h_owned/photo").status_code == 401


def test_a_disabled_facility_refuses_an_upload(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    refused = _intent(client, "er_manager")
    assert _answer(refused) == (403, "Facility unavailable")
    assert _media(db) == []


def _trial_owner(client):
    signed = client.post("/api/auth/signup", json={
        "email": f"photo_{uuid.uuid4().hex[:10]}@example.com", "password": "longenough1", "full_name": "Pat Prospect",
        "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True,
        "profile_type": "prospective_horse_owner", "profile": {"ownership_interest": "A schoolmaster"}})
    assert signed.status_code == 200, signed.text
    auth = {"Authorization": f"Bearer {signed.json()['token']}"}
    made = client.post("/api/horses", headers=auth, json={"name": "Bella"})
    assert made.status_code == 200, made.text
    return auth, made.json()["id"], signed.json()["user"]["id"]


def test_a_limited_trial_owner_is_refused_once_the_window_closes_before_the_horse_is_looked_for(
        client, isolated_app_database, store, monkeypatch):
    db = isolated_app_database
    auth, horse_id, _ = _trial_owner(client)
    assert client.post(f"/api/horses/{horse_id}/photo/upload-intent", headers=auth, json=BODY).status_code == 201
    monkeypatch.setattr("core.limited_trial.now_utc", lambda: datetime.now(timezone.utc) + timedelta(days=8))
    for target in (horse_id, "no_such_horse"):
        refused = client.post(f"/api/horses/{target}/photo/upload-intent", headers=auth, json=BODY)
        assert refused.status_code == 402, refused.text
        assert refused.json()["detail"]["code"] == "limited_trial_expired"
    assert len(_media(db, subject_id=horse_id)) == 2


@pytest.mark.parametrize("uid", ["er_manager", "er_trainer", "er_owner"])
def test_a_merged_profile_refuses_a_photo_in_patchs_words(client, isolated_app_database, store, uid):
    db = isolated_app_database
    _seed(db, client)
    _merge(client, db)
    assert _answer(_intent(client, uid, "er_h_gone")) == (409, MERGED)
    assert _answer(_remove(client, uid, "er_h_gone")) == (409, MERGED)
    assert _answer(_intent(client, "er_groom", "er_h_gone")) == (403, REFUSED)


def test_a_merge_between_the_upload_and_its_confirmation_leaves_no_photo(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "er_h_gone"}, {"$set": {"photo_url": TYPED}})
    intent = _intent(client, "er_manager", "er_h_gone").json()
    store.put(intent, "display", DISPLAY)
    store.put(intent, "thumb", THUMB)
    _merge(client, db)
    assert _answer(_confirm(client, "er_manager", "er_h_gone", intent["media_id"])) == (409, MERGED)
    assert {r["status"] for r in _media(db, subject_id="er_h_gone")} == {ma.STATUS_PENDING}
    assert db.horses.find_one({"id": "er_h_gone"})["photo_url"] == TYPED


def test_a_merge_after_the_rule_and_before_the_transaction_is_refused_inside_it(client, isolated_app_database, store,
                                                                                 monkeypatch):
    """The rule passes, then the merge lands while the stored copies are checked: the transaction refuses it."""
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "er_h_gone"}, {"$set": {"photo_url": TYPED}})
    intent = _intent(client, "er_manager", "er_h_gone").json()
    store.put(intent, "display", DISPLAY)
    store.put(intent, "thumb", THUMB)
    checked, merged = ma._check_stored, []

    async def check_then_merge(provider, row, rendition):
        if not merged:
            merged.append(True)
            await asyncio.to_thread(_merge, client, db)       # off the app's loop, which serves the merge meanwhile
        return await checked(provider, row, rendition)
    monkeypatch.setattr(ma, "_check_stored", check_then_merge)
    assert _answer(_confirm(client, "er_manager", "er_h_gone", intent["media_id"])) == (409, MERGED)
    assert merged == [True]
    assert {r["status"] for r in _media(db, subject_id="er_h_gone")} == {ma.STATUS_PENDING}
    assert db.horses.find_one({"id": "er_h_gone"})["photo_url"] == TYPED


def test_a_merge_does_not_move_the_photo(client, isolated_app_database, store):
    """D8: STAYS. The merged-away profile keeps its photo rows; the kept horse does not show them."""
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store, "er_manager", "er_h_gone")
    _merge(client, db)
    assert {r["subject_id"] for r in _media(db, media_id=media_id)} == {"er_h_gone"}
    assert _one(client, "er_manager", "er_h_kept").json()["photo"]["source"] == "none"


# ---- may_edit_profile: the rule as yes or no ----

def _may(user_or_uid, horse_id):
    async def ask():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"], **mongo_client_kwargs(os.environ["MONGO_URL"]))
        try:
            db = mongo[os.environ["DB_NAME"]]
            user = user_or_uid if isinstance(user_or_uid, dict) else await db.users.find_one({"id": user_or_uid},
                                                                                            {"_id": 0})
            return await horse_profile_writes.may_edit_profile(db, user, horse_id)
        finally:
            mongo.close()
    return asyncio.run(ask())


@pytest.mark.parametrize("uid, horse", EVERYONE, ids=[f"{uid} on {horse}" for uid, horse in EVERYONE])
def test_the_yes_or_no_form_gives_patchs_answer(client, isolated_app_database, uid, horse):
    _seed(isolated_app_database, client)
    may = _may(uid, horse)
    assert may is (_edit(client, uid, horse).status_code == 200)


def test_the_yes_or_no_form_says_no_for_another_barn(client, isolated_app_database):
    _seed(isolated_app_database, client)
    assert _may("er_outsider", "er_h_owned") is False
    assert _may("er_far_groom", "er_h_owned") is False


def test_the_yes_or_no_form_says_no_for_a_removed_custodian(client, isolated_app_database):
    _seed(isolated_app_database, client)
    assert _may("er_removed", "er_h_fenced") is False
    assert _may("er_removed", "er_h_owned") is True        # the same manager, on a horse they were not removed from
    assert _may("er_manager", "er_h_fenced") is True


def test_the_yes_or_no_form_says_no_once_a_limited_trial_ends(client, isolated_app_database, monkeypatch):
    auth, horse_id, user_id = _trial_owner(client)
    assert _may(user_id, horse_id) is True
    monkeypatch.setattr("core.limited_trial.now_utc", lambda: datetime.now(timezone.utc) + timedelta(days=8))
    assert _may(user_id, horse_id) is False


def test_the_yes_or_no_form_says_no_in_a_disabled_facility(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _may("er_manager", "er_h_owned") is True
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    assert _may("er_manager", "er_h_owned") is False
    assert _may("er_owner", "er_h_owned") is False


def test_the_yes_or_no_form_asks_the_facility_gate_about_a_write(client, isolated_app_database, monkeypatch):
    """A read-only barn (FF-35-R006) still reads; PATCH, a write, is refused there, so the answer is no."""
    db = isolated_app_database
    _seed(db, client)
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    db.barns.update_one({"id": BARN}, {"$set": {"dunning_read_only": True}})
    assert _edit(client, "er_manager").status_code == 403
    assert _may("er_manager", "er_h_owned") is False
    assert _one(client, "er_manager").status_code == 200


def test_the_yes_or_no_form_says_no_on_a_merged_profile(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _may("er_manager", "er_h_gone") is True
    _merge(client, db)
    assert _may("er_manager", "er_h_gone") is False


def test_a_failure_that_is_not_a_guards_own_refusal_is_not_read_as_no(client, isolated_app_database, monkeypatch):
    _seed(isolated_app_database, client)

    async def unavailable(*_args, **_kwargs):
        raise HTTPException(503, "The owner check could not be read")
    monkeypatch.setattr("core.leasee_grants.require_owner_write", unavailable)
    with pytest.raises(HTTPException) as raised:
        _may("er_owner", "er_h_owned")
    assert raised.value.status_code == 503
    assert _may("er_manager", "er_h_owned") is True   # management is decided by role, without that check


# ---- the reads ----

def test_the_single_read_gives_the_display_link_and_the_block_and_the_list_the_thumbnail(client, isolated_app_database,
                                                                                          store):
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store)
    rows = {r["rendition"]: r for r in _media(db, media_id=media_id)}
    one = _one(client, "er_manager").json()
    assert one["photo_url"].startswith("https://store.test/get/") and rows["display"]["storage_key"] in one["photo_url"]
    assert one["photo"] == {"source": "uploaded", "kind": "image", "media_id": media_id, "width": 1600, "height": 1200,
                            "uploaded_at": rows["display"]["confirmed_at"], "can_edit": True, "statement": NO_PERSON}
    listed = _listed(client, "er_manager")
    assert rows["thumb"]["storage_key"] in listed["photo_url"] and "photo" not in listed
    assert "public.test" not in str(one) + str(listed)


@pytest.mark.parametrize("uid, can_edit", [("er_manager", True), ("er_trainer", True), ("er_groom", False),
                                           ("er_student", False), ("er_owner", True), ("er_co_owner", True)])
def test_the_block_says_whether_the_reader_may_change_the_photo(client, isolated_app_database, store, uid, can_edit):
    _seed(isolated_app_database, client)
    got = _one(client, uid)
    assert got.status_code == 200, got.text
    assert got.json()["photo"]["can_edit"] is can_edit
    assert got.json()["photo"]["source"] == "none"


def test_a_typed_address_shows_until_a_photo_is_confirmed_and_is_cleared_then(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "er_h_owned"}, {"$set": {"photo_url": TYPED}})
    one = _one(client, "er_manager").json()
    assert one["photo_url"] == TYPED and one["photo"]["source"] == "typed" and one["photo"]["media_id"] is None
    assert _listed(client, "er_manager")["photo_url"] == TYPED
    version = db.horses.find_one({"id": "er_h_owned"}).get(horse_profile_writes.VERSION_FIELD, 0)
    _save(client, store)
    stored = db.horses.find_one({"id": "er_h_owned"})
    assert stored["photo_url"] is None and stored[horse_profile_writes.VERSION_FIELD] == version + 1
    assert _one(client, "er_manager").json()["photo"]["source"] == "uploaded"


def test_removing_with_only_a_typed_address_clears_it(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "er_h_owned"}, {"$set": {"photo_url": TYPED}})
    removed = _remove(client, "er_manager")
    assert removed.status_code == 200 and removed.json()["removed"] is True
    assert db.horses.find_one({"id": "er_h_owned"})["photo_url"] is None
    one = _one(client, "er_manager").json()
    assert one["photo_url"] is None and one["photo"]["source"] == "none"
    again = _remove(client, "er_manager")
    assert again.status_code == 200 and again.json()["removed"] is False


def test_a_fellow_member_gets_the_photo_and_no_block(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store)
    rows = {r["rendition"]: r for r in _media(db, media_id=media_id)}
    one = _one(client, "er_other_owner")
    assert one.status_code == 200, one.text
    assert rows["display"]["storage_key"] in one.json()["photo_url"] and "photo" not in one.json()
    listed = _listed(client, "er_other_owner")
    assert rows["thumb"]["storage_key"] in listed["photo_url"] and "photo" not in listed


def _grant_a_vet(db):
    db.users.insert_one({"id": "ph_vet", "email": "ph_vet@example.test", "full_name": "Dr Vet", "role": "veterinarian",
                         "barn_id": "acct_ph_vet", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.horse_provider_assignments.insert_one({"id": "ph_assign", "horse_id": "er_h_owned", "barn_id": BARN,
                                              "provider_user_id": "ph_vet", "category": "vet", "status": "active"})
    from core.auth import create_token
    return {"Authorization": f"Bearer {create_token('ph_vet', 'veterinarian', 'acct_ph_vet')}"}


def test_a_provider_gets_the_photo_under_its_redactions_and_may_not_change_it(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store)
    vet = _grant_a_vet(db)
    rows = {r["rendition"]: r for r in _media(db, media_id=media_id)}
    one = client.get("/api/horses/er_h_owned", headers=vet)
    assert one.status_code == 200, one.text
    assert rows["display"]["storage_key"] in one.json()["photo_url"]
    assert one.json()["photo"]["can_edit"] is False and "owner_id" not in one.json()
    listed = client.get("/api/horses", headers=vet).json()
    assert rows["thumb"]["storage_key"] in next(h for h in listed if h["id"] == "er_h_owned")["photo_url"]
    assert client.post("/api/horses/er_h_owned/photo/upload-intent", headers=vet, json=BODY).status_code in (403, 404)


# ---- the switch ----

def test_with_the_switch_off_the_routes_answer_404_to_anyone(client, isolated_app_database, store, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store)
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    for answer in (_intent(client, "er_manager"), _confirm(client, "er_manager", "er_h_owned", media_id),
                   _remove(client, "er_manager"), client.post("/api/horses/er_h_owned/photo/upload-intent", json={}),
                   client.delete("/api/horses/er_h_owned/photo")):
        assert answer.status_code == 404, answer.text
    assert len(_media(db)) == 2


def test_with_the_switch_off_both_reads_equal_the_stored_rows_though_media_rows_exist(client, isolated_app_database,
                                                                                       store, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _save(client, store)
    db.horses.update_one({"id": "er_h_other"}, {"$set": {"photo_url": TYPED}})
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    reads = len(store.reads)
    for horse in ("er_h_owned", "er_h_other"):
        stored = db.horses.find_one({"id": horse}, {"_id": 0})
        assert _one(client, "er_manager", horse).json() == stored
        assert _listed(client, "er_manager", horse) == stored
    assert len(store.reads) == reads


# ---- the audit rows ----

def test_the_four_audit_rows_and_what_they_never_hold(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "er_h_owned"}, {"$set": {"photo_url": TYPED}})
    first = _save(client, store)
    second = _save(client, store, "er_trainer")
    assert _remove(client, "er_owner").status_code == 200
    rows = list(db.audit_log.find({"action": {"$regex": r"^horse\.photo\."}}, {"_id": 0}))
    assert sorted(r["action"] for r in rows) == sorted(["horse.photo.upload_intent"] * 2 + ["horse.photo.set"] * 2 +
                                                       ["horse.photo.replaced", "horse.photo.removed"])
    keys = [r["storage_key"] for r in _media(db)]
    for row in rows:
        assert row["resource_type"] == "horse_photo" and row["barn_id"] == BARN
        assert row["metadata"]["subject_id"] == "er_h_owned"
        text = str(row)
        assert TYPED not in text and "http" not in text and not any(key in text for key in keys)
    first_set = next(r for r in rows if r["action"] == "horse.photo.set" and r["resource_id"] == first)
    assert first_set["metadata"]["had_typed_address"] is True and first_set["metadata"]["uploader_role"] == "barn_manager"
    second_set = next(r for r in rows if r["action"] == "horse.photo.set" and r["resource_id"] == second)
    assert second_set["metadata"]["had_typed_address"] is False and second_set["metadata"]["replaced_media_ids"] == [first]


# ---- a change of owner, and the statement ----

def test_a_change_of_owner_leaves_the_photo_and_moves_who_may_change_it(client, isolated_app_database, store):
    """A transfer changes the horse row in place (routes/horse_transfers.py): the photo is keyed by the horse's id."""
    db = isolated_app_database
    _seed(db, client)
    media_id = _save(client, store, "er_owner")
    db.horses.update_one({"id": "er_h_owned"}, {"$set": {"owner_id": "er_other_owner", "secondary_owner_ids": []}})
    assert {r["status"] for r in _media(db, media_id=media_id)} == {ma.STATUS_CURRENT}
    assert _answer(_intent(client, "er_owner")) == (403, REFUSED)
    assert _intent(client, "er_other_owner").status_code == 201
    assert _one(client, "er_other_owner").json()["photo"]["media_id"] == media_id


@pytest.mark.parametrize("over", [{"statement_key": None}, {"statement_key": "no_person_v0"}], ids=["none", "an old one"])
def test_an_upload_without_the_no_person_statement_is_refused(client, isolated_app_database, store, over):
    db = isolated_app_database
    _seed(db, client)
    refused = _intent(client, "er_manager", **over)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "statement_required"
    assert refused.json()["detail"]["statement"] == NO_PERSON
    assert _media(db) == [] and store.uploads == []


MISSHAPEN = {
    "an extra key": {"no_person": True}, "no statement": {"statement_key": None}, "a statement that is a number": {"statement_key": 7},
    "a width of 0": {"display": {**BODY["display"], "width": 0}}, "a copy that is a sentence": {"display": "a photo"},
}


@pytest.mark.parametrize("uid", ["er_groom", "er_outsider", "er_manager"])
def test_the_rule_answers_before_the_body_is_read(client, isolated_app_database, store, uid):
    """As PATCH, a JSON object is read only after the rule: someone it refuses gets its answer whatever the object
    holds; someone it lets through hears what is wrong with it (each of these is a 422), and nothing is written."""
    db = isolated_app_database
    _seed(db, client)
    edited = _edit(client, uid)
    for name, over in MISSHAPEN.items():
        started = _intent(client, uid, **over)
        if edited.status_code == 200:
            assert started.status_code == 422, (name, started.text)
        else:
            assert _answer(started) == _answer(edited), (name, started.text)
    assert _media(db) == [] and store.uploads == []


def test_the_statement_is_one_constant_and_the_row_keeps_which_wording_was_agreed(client, isolated_app_database, store):
    db = isolated_app_database
    _seed(db, client)
    assert (horse_photo.NO_PERSON.key, horse_photo.NO_PERSON.text) == (NO_PERSON["key"], NO_PERSON["text"])
    media_id = _save(client, store)
    assert {(r["statement_key"], r["uploaded_by_user_id"]) for r in _media(db, media_id=media_id)} == {
        ("no_person_v1", "er_manager")}


# ---- source pins ----

def _backend_sources():
    for path in sorted((ROOT / "backend").rglob("*.py")):
        parts = path.relative_to(ROOT / "backend").parts
        if parts[0] in ("tests", ".venv", "venv") or "__pycache__" in parts:
            continue
        yield path


def test_no_seed_names_the_photo_collection_or_its_modules():
    for path in _backend_sources():
        if "seed" not in path.name and "seed" not in path.parent.name:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for name in ("media_attachments", "horse_photo"):
            assert name not in text, f"{path.relative_to(ROOT)} names {name}"


# Scripts that delete horse rows through a collection name they loop over, without purge_subject. With the switch on,
# a photo on a horse one of them deletes would stay current and its objects would stay in the store; archiving those
# rows there belongs before the switch goes on. For seed_data.py and seed_demo_account.py that also means narrowing
# test_no_seed_names_the_photo_collection_or_its_modules above.
DELETES_HORSES_WITHOUT_PURGE = {
    "backend/seed_data.py", "backend/scripts/sample_barn/teardown.py", "backend/scripts/seed_demo_account.py",
    "backend/scripts/apg_p01a_staging_specimens.py",
}
# Modules that name "horses" and delete through a subscripted handle or through a helper given a collection's name in
# a variable, but only ever of their own collections.
DELETES_ONLY_OTHER_COLLECTIONS = {
    "backend/core/account_lifecycle.py": "connection candidates and the personal list steps' collections",
    "backend/core/attio_barns.py": "ROWS (attio_barns)",
    "backend/core/care_note_review.py": "REVIEWS (care_legacy_note_reviews)",
    "backend/core/facility_maintenance.py": "RESPONSIBILITIES (maintenance_routes)",
    "backend/core/horse_moves.py": "RETAINED_COLLECTIONS, medication_logs, tasks and training, through "
                                   "transition_editor_commands.delete_many",
    "backend/core/quick_add_commands.py": "COLLECTION (quick_add_command_receipts)",
    "backend/core/setup_step_assignments.py": "COLLECTION (setup_step_assignments)",
}


def _calls_purge_subject(text, where):
    """Whether the module's code (not a comment, a docstring or the definition) calls purge_subject."""
    return any(isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "purge_subject"
               for node in ast.walk(ast.parse(text, filename=where)))


def test_no_code_deletes_a_horse_without_archiving_its_photo_first():
    # A static check. It reads: a delete on the horses collection by name, whatever the handle is called, or through
    # a helper given the name (transition_editor_commands.delete_many(db, "horses", ...)); and, in a module that names
    # "horses", a delete through a subscripted handle or through a helper given a collection's name in a variable,
    # either of which may be a loop over collection names. Each module of the second kind is read and listed above,
    # so a new one fails here until someone has looked at it. It does not read a variable that holds a collection
    # handle, getattr, bulk_write or drop; none of them deletes horse rows today. A module is passed only if its code
    # calls purge_subject (none does today: nothing deletes horse rows outside the four scripts).
    direct = re.compile(r"""(?:\.horses|\[\s*["']horses["']\s*\])\s*\.\s*(?:delete_one|delete_many|find_one_and_delete)"""
                        r"""|(?:delete_one|delete_many|find_one_and_delete)\(\s*[\w.]+\s*,\s*["']horses["']""")
    named = re.compile(r"""["']horses["']""")
    by_handle = re.compile(r"""\]\s*\.\s*(?:delete_one|delete_many|find_one_and_delete)\b"""
                           r"""|(?:delete_one|delete_many|find_one_and_delete)\(\s*[\w.]+\s*,\s*[A-Za-z_]\w*\s*,""")
    flagged = set()
    for path in _backend_sources():
        text = path.read_text(encoding="utf-8", errors="ignore")
        where = path.relative_to(ROOT).as_posix()
        if _calls_purge_subject(text, where):
            continue
        assert not direct.search(text), f"{where} deletes horses without media_attachments.purge_subject"
        if named.search(text) and by_handle.search(text):
            flagged.add(where)
    assert flagged == DELETES_HORSES_WITHOUT_PURGE | set(DELETES_ONLY_OTHER_COLLECTIONS), sorted(flagged)


def test_the_browsers_photo_limits_match_the_server():
    limits = (ROOT / "frontend" / "src" / "lib" / "photoLimits.js").read_text(encoding="utf-8")

    def number(name):
        return int(re.search(rf"\b{name}:\s*(\d+)", limits).group(1))
    display, thumb = horse_photo.DISPLAY, horse_photo.THUMB
    assert (number("displayEdge"), number("thumbEdge")) == (horse_photo.DISPLAY_DRAW_EDGE, horse_photo.THUMB_DRAW_EDGE)
    assert (number("displayMaxEdge"), number("thumbMaxEdge")) == (display.max_edge, thumb.max_edge)
    assert (number("displayMaxBytes"), number("thumbMaxBytes")) == (display.max_bytes, thumb.max_bytes)
    assert horse_photo.DISPLAY_DRAW_EDGE <= display.max_edge and horse_photo.THUMB_DRAW_EDGE <= thumb.max_edge
    assert display.mime_types == thumb.mime_types == frozenset({"image/jpeg"})
    assert ma.TOO_LARGE in limits


def test_the_photo_collection_stays_with_its_horse_on_a_merge():
    from core import horse_merge_registry as registry
    assert ma.COLLECTION in registry.STAYS and ma.COLLECTION not in registry.MOVES
