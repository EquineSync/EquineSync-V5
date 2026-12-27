"""#1597: a barn's or a trainer's emergency veterinary care clause, filled in and saved as versions, and its clients'
approvals of the current version. Behind CARE_EMERGENCY_CLAUSE_ENABLED. In-process, real app and database."""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import date
from pathlib import Path

import pytest

from core import emergency_care_clause as clause
from core import emergency_care_clause_records as records
from core import emergency_vet_lists as vet_lists

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _signup  # noqa: E402

TAG = "_emergency_clause_test"
BLANKS = {"default_approval_limit": 1500, "default_approvers": ["owner", "manager"], "alternate_contact": True,
          "exclude_listed_providers": False, "include_euthanasia": False, "reimbursement_days": 30,
          "gross_negligence_exception": True, "default_after_sale": True, "printed_copy": True}
TRAINER_BLANKS = {k: v for k, v in BLANKS.items() if k != "default_approvers"}


@pytest.fixture(autouse=True)
def _switched_on(monkeypatch):
    monkeypatch.setenv(records.SWITCH_ENV, "1")


@pytest.fixture
def audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)
        return kwargs

    monkeypatch.setattr("core.audit.record_required", record)
    return captured


def _account(client, db, bid, role, name, **extra):
    account = _signup(client, "service_provider" if role == "trainer" else "horse_owner")
    uid = account["user"]["id"]
    db.users.update_one({"id": uid}, {"$set": {"barn_id": bid, "role": role, "role_status": "active",
                                               "full_name": name, TAG: True, **extra}})
    return {"Authorization": f"Bearer {account['token']}"}, uid


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    bid = f"barn_ecc_{uuid.uuid4().hex[:8]}"
    other_bid = f"barn_ecc_other_{uuid.uuid4().hex[:8]}"
    for b, name in ((bid, "Meadow Barn"), (other_bid, "Other Barn")):
        db.barns.insert_one({"id": b, "name": name, "status": "active", TAG: True})
        db.barn.insert_one({"id": b, "name": name, TAG: True})
    mgr, mgr_id = _account(client, db, bid, "barn_manager", "Morgan Manager")
    other_mgr, _ = _account(client, db, other_bid, "barn_manager", "Otto Other")
    trainer, trainer_id = _account(client, db, bid, "trainer", "Tess Trainer")
    owner, owner_id = _account(client, db, bid, "horse_owner", "Olive Owner")
    stranger, stranger_id = _account(client, db, bid, "horse_owner", "Sam Stranger")
    hid = f"horse_ecc_{uuid.uuid4().hex[:8]}"
    db.horses.insert_one({"id": hid, "barn_id": bid, "name": "Comet", "status": "active", "owner_id": owner_id,
                          "trainer_id": trainer_id, TAG: True})
    yield {"db": db, "bid": bid, "other_bid": other_bid, "hid": hid, "mgr": mgr, "mgr_id": mgr_id,
           "other_mgr": other_mgr, "trainer": trainer, "trainer_id": trainer_id, "owner": owner, "owner_id": owner_id,
           "stranger": stranger, "stranger_id": stranger_id}


def _based_on(client, headers):
    """What a page opened now names as the version a save is based on (nothing, for someone who has no clause)."""
    mine = client.get("/api/emergency-care-clause/mine", headers=headers)
    if mine.status_code != 200:
        return None
    mine = mine.json()
    return {"party": mine["party"], "party_id": mine["party_id"], "version": (mine["current"] or {}).get("version", 0)}


def _save(client, headers, blanks=BLANKS, based_on=None):
    based_on = based_on or _based_on(client, headers)
    body = blanks if based_on is None or not isinstance(blanks, dict) else {**blanks, "based_on": based_on}
    return client.post("/api/emergency-care-clause", headers=headers, json=body)


def _waiting(client, headers):
    r = client.get("/api/emergency-care-clause/to-approve", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["to_approve"]


def _approve(client, headers, version, **override):
    body = {"sha256": version["sha256"], "agreed": True, **override}
    return client.post(f"/api/emergency-care-clause/{version['id']}/approve", headers=headers, json=body)


# ------------------------------------------------------------------ the switch

def test_switched_off_every_route_is_not_found(client, world, monkeypatch):
    monkeypatch.delenv(records.SWITCH_ENV, raising=False)
    mgr, owner = world["mgr"], world["owner"]
    assert client.get("/api/emergency-care-clause/mine", headers=mgr).status_code == 404
    assert client.post("/api/emergency-care-clause/preview", headers=mgr, json=BLANKS).status_code == 404
    assert _save(client, mgr).status_code == 404
    assert client.get("/api/emergency-care-clause/to-approve", headers=owner).status_code == 404
    assert client.post("/api/emergency-care-clause/x/approve", headers=owner,
                       json={"sha256": "x", "agreed": True}).status_code == 404
    assert world["db"][records.VERSIONS].count_documents({}) == 0


# ------------------------------------------------------------------ filling it in

def test_a_barn_manager_previews_saves_and_a_changed_blank_is_a_new_version(client, world, audit):
    db, mgr = world["db"], world["mgr"]
    mine = client.get("/api/emergency-care-clause/mine", headers=mgr).json()
    assert mine == {"party": "barn", "party_id": world["bid"], "template_version": clause.TEMPLATE_VERSION,
                    "current": None, "approvals": []}
    preview = client.post("/api/emergency-care-clause/preview", headers=mgr, json=BLANKS)
    assert preview.status_code == 200 and preview.json()["paragraphs"] == clause.render("barn", clause.validate("barn", BLANKS))[1]
    assert db[records.VERSIONS].count_documents({}) == 0                       # a preview saves nothing
    first = _save(client, mgr).json()["current"]
    assert first["version"] == 1 and first["party_name"] == "Meadow Barn" and first["created_by_name"] == "Morgan Manager"
    assert first["sha256"] == clause.sha256(first["title"], first["paragraphs"])
    assert _save(client, mgr).json()["current"]["id"] == first["id"]           # the same blanks add nothing
    second = _save(client, mgr, {**BLANKS, "reimbursement_days": 14}).json()["current"]
    assert second["version"] == 2 and "within 14 days of invoice." in second["paragraphs"][4]
    assert db[records.VERSIONS].count_documents({"party_id": world["bid"]}) == 2
    assert db[records.VERSIONS].find_one({"id": first["id"]})["blanks"]["reimbursement_days"] == 30   # kept as it was
    saved = [c for c in audit if c["action"] == "care.emergency_clause_saved.intent"]
    assert [c["metadata"]["version"] for c in saved] == [1, 2]
    assert [c["outcome"] for c in audit if c["action"] == "care.emergency_clause_saved"] == ["success", "success"]


def test_a_trainer_fills_in_their_own(client, world):
    saved = _save(client, world["trainer"], TRAINER_BLANKS)
    assert saved.status_code == 200, saved.text
    current = saved.json()["current"]
    assert (current["party"], current["party_id"], current["party_name"]) == ("trainer", world["trainer_id"], "Tess Trainer")
    assert "Barn" not in " ".join(current["paragraphs"])


@pytest.mark.parametrize("who", ["owner", "stranger"])
def test_a_horse_owner_fills_in_nothing(client, world, who):
    assert client.get("/api/emergency-care-clause/mine", headers=world[who]).status_code == 403
    assert _save(client, world[who]).status_code == 403
    assert world["db"][records.VERSIONS].count_documents({}) == 0


def test_a_workspace_that_is_someones_own_has_no_barn_clause(client, world):
    world["db"].barns.update_one({"id": world["bid"]}, {"$set": {"account_type": "individual_owner"}})
    assert _save(client, world["mgr"]).status_code == 403


@pytest.mark.parametrize("blanks", [{}, {**BLANKS, "reimbursement_days": 0}, {**BLANKS, "default_approvers": []},
                                    {**BLANKS, "printed_copy": "yes"}, {**BLANKS, "extra": 1}])
def test_blanks_filled_in_wrongly_save_nothing(client, world, blanks):
    assert _save(client, world["mgr"], blanks).status_code == 422
    assert world["db"][records.VERSIONS].count_documents({}) == 0


def test_a_save_whose_audit_row_cant_be_stored_records_nothing(client, world, monkeypatch):
    from core.audit import AuditUnavailable

    async def unavailable(**kwargs):
        raise AuditUnavailable(kwargs["action"])

    monkeypatch.setattr("core.audit.record_required", unavailable)
    r = _save(client, world["mgr"])
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable"
    assert world["db"][records.VERSIONS].count_documents({}) == 0


@pytest.mark.parametrize("based_on", [None, "v1", {"party": "barn", "version": 0}, {"party": "barn", "party_id": 1, "version": 0},
                                      {"party": "barn", "party_id": "x", "version": -1},
                                      {"party": "barn", "party_id": "x", "version": True},
                                      {"party": "barn", "party_id": "x", "version": "0"}],
                         ids=["missing", "not-an-object", "no-party-id", "party-id-not-text", "negative", "bool", "text"])
def test_a_save_must_name_the_version_it_was_based_on(client, world, based_on):
    body = {**BLANKS} if based_on is None else {**BLANKS, "based_on": based_on}
    r = client.post("/api/emergency-care-clause", headers=world["mgr"], json=body)
    assert r.status_code == 422 and "the version this save was based on" in r.json()["detail"], r.text
    assert world["db"][records.VERSIONS].count_documents({}) == 0


def test_a_save_based_on_an_older_version_is_refused_and_a_repeat_of_the_same_save_adds_nothing(client, world):
    """A retry of a save whose answer was lost is safe: the version it made is current, so it adds nothing. Once another
    manager has saved different answers since, a retry is refused, so the older answers never become current again."""
    db = world["db"]
    other, _ = _account(client, db, world["bid"], "barn_owner", "Bea Owner")
    opened = _based_on(client, world["mgr"])                                   # the page, opened before any save
    first = _save(client, world["mgr"], based_on=opened).json()["current"]
    assert first["version"] == 1
    again = _save(client, world["mgr"], based_on=opened)                       # the retry, the same answers
    assert again.status_code == 200 and again.json()["current"]["id"] == first["id"]
    second = _save(client, other, {**BLANKS, "reimbursement_days": 14}).json()["current"]
    assert second["version"] == 2
    late = _save(client, world["mgr"], based_on=opened)                        # the same retry, after the other save
    assert late.status_code == 409 and late.json()["detail"]["code"] == "clause_saved_since", late.text
    changed = _save(client, world["mgr"], {**BLANKS, "reimbursement_days": 7}, based_on={**opened, "version": 1})
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "clause_saved_since"
    assert db[records.VERSIONS].count_documents({"party_id": world["bid"]}) == 2
    assert client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()["current"]["id"] == second["id"]


def test_a_save_goes_to_the_barn_the_page_was_opened_for_or_nowhere(client, world):
    """The barn is the one the person is working in when the save runs. A page opened for one barn, saved while they
    work in another (the switcher), stores nothing in either."""
    db = world["db"]
    db.account_memberships.insert_one({"id": "m_ecc_two", "user_id": world["mgr_id"], "barn_id": world["other_bid"],
                                       "account_id": world["other_bid"], "account_type": "facility",
                                       "role": "barn_manager", "membership_status": "active", TAG: True})
    opened = _based_on(client, world["mgr"])
    assert opened["party_id"] == world["bid"]
    elsewhere = {**world["mgr"], "X-Active-Barn": world["other_bid"]}
    r = _save(client, elsewhere, based_on=opened)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "clause_party_changed", r.text
    assert db[records.VERSIONS].count_documents({}) == 0
    assert _save(client, elsewhere).json()["current"]["party_id"] == world["other_bid"]   # opened there, saved there
    trainer_page = _based_on(client, world["trainer"])
    assert trainer_page == {"party": "trainer", "party_id": world["trainer_id"], "version": 0}
    assert _save(client, world["mgr"], based_on=trainer_page).status_code == 409


# ------------------------------------------------------------------ approving it

def test_a_client_is_asked_for_their_barns_and_trainers_current_versions_and_approves_each(client, world, audit):
    db = world["db"]
    assert _waiting(client, world["owner"]) == []
    barn_v = _save(client, world["mgr"]).json()["current"]
    trainer_v = _save(client, world["trainer"], TRAINER_BLANKS).json()["current"]
    _save(client, world["other_mgr"])                                              # a barn the owner has no horse at
    waiting = _waiting(client, world["owner"])
    assert {(v["party"], v["party_id"]) for v in waiting} == {("barn", world["bid"]), ("trainer", world["trainer_id"])}
    assert _waiting(client, world["stranger"]) == []                               # owns no horse here
    r = _approve(client, world["owner"], barn_v)
    assert r.status_code == 200, r.text
    assert [v["id"] for v in r.json()["to_approve"]] == [trainer_v["id"]]
    row = db[records.APPROVALS].find_one({"clause_id": barn_v["id"]}, {"_id": 0})
    assert {k: row[k] for k in ("party", "party_id", "version", "sha256", "user_id", "user_name", "ip")} == {
        "party": "barn", "party_id": world["bid"], "version": 1, "sha256": barn_v["sha256"], "user_id": world["owner_id"],
        "user_name": "Olive Owner", "ip": "testclient"}
    assert _approve(client, world["owner"], barn_v).status_code == 200             # again: recorded once
    assert db[records.APPROVALS].count_documents({"clause_id": barn_v["id"]}) == 1
    approved = [c for c in audit if c["action"] == "care.emergency_clause_approved.intent"]
    assert len(approved) == 1 and approved[0]["metadata"]["version"] == 1
    mine = client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()
    assert mine["approvals"] == [{"user_id": world["owner_id"], "user_name": "Olive Owner", "approved_by_name": "Olive Owner",
                                  "on_behalf": False, "approved_at": row["approved_at"]}]   # names and times, never the IP


def test_a_new_version_asks_everyone_again(client, world):
    first = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, world["owner"], first).status_code == 200
    assert _waiting(client, world["owner"]) == []
    second = _save(client, world["mgr"], {**BLANKS, "default_approval_limit": 2500}).json()["current"]
    assert [v["id"] for v in _waiting(client, world["owner"])] == [second["id"]]
    stale = _approve(client, world["owner"], first)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "clause_changed"
    assert client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()["approvals"] == []


@pytest.mark.parametrize(("override", "status"), [({"agreed": False}, 422), ({"sha256": "0" * 64}, 409),
                                                   ({"agreed": "true"}, 422)])
def test_an_approval_without_the_box_or_of_other_words_records_nothing(client, world, override, status):
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, world["owner"], version, **override).status_code == status
    assert world["db"][records.APPROVALS].count_documents({}) == 0


def test_a_clause_the_person_isnt_asked_about_cant_be_approved(client, world):
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, world["stranger"], version).status_code == 404
    assert _approve(client, world["owner"], {**version, "id": "no-such-version"}).status_code == 404
    assert world["db"][records.APPROVALS].count_documents({}) == 0


def test_an_approval_whose_audit_row_cant_be_stored_records_nothing(client, world, monkeypatch):
    version = _save(client, world["mgr"]).json()["current"]
    from core.audit import AuditUnavailable

    async def unavailable(**kwargs):
        raise AuditUnavailable(kwargs["action"])

    monkeypatch.setattr("core.audit.record_required", unavailable)
    assert _approve(client, world["owner"], version).status_code == 503
    assert world["db"][records.APPROVALS].count_documents({}) == 0


def test_a_merged_profile_asks_nothing(client, world):
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"lifecycle_state": "merged"}})
    _save(client, world["mgr"])
    assert _waiting(client, world["owner"]) == []


def test_an_owner_on_a_linked_owner_record_is_asked(client, world):
    db = world["db"]
    db.owners.insert_one({"id": f"rec_{uuid.uuid4().hex[:6]}", "barn_id": world["bid"], "user_id": world["stranger_id"], TAG: True})
    rec = db.owners.find_one({"user_id": world["stranger_id"]})
    db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "name": "Dot",
                          "status": "active", "owner_id": rec["id"], TAG: True})
    _save(client, world["mgr"])
    assert [v["party"] for v in _waiting(client, world["stranger"])] == ["barn"]


def test_an_active_trainer_client_is_asked_for_that_trainers_clause(client, world):
    db = world["db"]
    trainer_v = _save(client, world["trainer"], TRAINER_BLANKS).json()["current"]
    assert _waiting(client, world["stranger"]) == []
    db.trainer_client_links.insert_one({"id": "tcl_1", "barn_id": world["bid"], "trainer_user_id": world["trainer_id"],
                                        "client_user_id": world["stranger_id"], "state": "invited", "live": True, TAG: True})
    assert _waiting(client, world["stranger"]) == []                                  # only an accepted link
    db.trainer_client_links.update_one({"id": "tcl_1"}, {"$set": {"state": "active"}})
    assert [v["id"] for v in _waiting(client, world["stranger"])] == [trainer_v["id"]]


def test_a_minors_own_login_isnt_asked_and_their_guardian_is(client, world):
    db, bid = world["db"], world["bid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_ecc",
                                                             "birthdate": "2011-05-01"}})
    guardian, guardian_id = _account(client, db, bid, "parent", "Gwen Guardian")
    db.student_profiles.insert_one({"id": "s_ecc", "barn_id": bid, "minor_status": "minor_13_to_17",
                                    "user_id": world["owner_id"], TAG: True})
    db.guardian_links.insert_one({"id": "gl_ecc", "barn_id": bid, "guardian_user_id": guardian_id,
                                  "student_profile_id": "s_ecc", "status": "active",
                                  "authority_scopes": ["CARE", "DOCUMENT_SIGNATURE"], TAG: True})
    version = _save(client, world["mgr"]).json()["current"]
    assert _waiting(client, world["owner"]) == []
    assert _approve(client, world["owner"], version).status_code == 404
    assert [(v["id"], v["for_user_id"]) for v in _waiting(client, guardian) if v["party"] == "barn"] == [
        (version["id"], world["owner_id"])]
    assert _approve(client, guardian, version).status_code == 404                     # not for themselves
    assert _approve(client, guardian, version, for_user_id=world["owner_id"]).status_code == 200


def test_the_persons_export_lists_their_approvals(client, world):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.account_lifecycle import export_user_data
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, world["owner"], version).status_code == 200
    name = world["db"].name

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            user = await mongo[name].users.find_one({"id": world["owner_id"]}, {"_id": 0})
            return await export_user_data(mongo[name], user)
        finally:
            mongo.close()
    exported = asyncio.run(go())["emergency_care_clause_approvals"]
    assert exported == [{"party": "barn", "party_id": world["bid"], "version": 1, "sha256": version["sha256"],
                         "approved_at": exported[0]["approved_at"], "ip": "testclient"}]


def _minor_owner_with_guardian(client, world, **link):
    db, bid = world["db"], world["bid"]
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_ecc2",
                                                             "birthdate": "2011-05-01"}})
    guardian, guardian_id = _account(client, db, bid, "parent", "Gus Guardian")
    db.student_profiles.insert_one({"id": "s_ecc2", "barn_id": bid, "minor_status": "minor_13_to_17",
                                    "user_id": world["owner_id"], TAG: True})
    db.guardian_links.insert_one({"id": "gl_ecc2", "barn_id": bid, "guardian_user_id": guardian_id,
                                  "student_profile_id": "s_ecc2", "status": "active",
                                  "authority_scopes": ["CARE", "DOCUMENT_SIGNATURE"], TAG: True, **link})
    return guardian


@pytest.mark.parametrize("link", [{"authority_scopes": ["CARE"]}, {"status": "suspended"}, {"status": "revoked"}],
                         ids=["no-signature-authority", "suspended", "revoked"])
def test_a_guardian_without_signature_authority_or_a_standing_link_isnt_asked(client, world, link):
    guardian = _minor_owner_with_guardian(client, world, **link)
    version = _save(client, world["mgr"]).json()["current"]
    assert [v for v in _waiting(client, guardian) if v["party"] == "barn"] == []
    assert _approve(client, guardian, version, for_user_id=world["owner_id"]).status_code == 404


def test_a_child_known_as_one_only_by_their_rider_profile_isnt_asked(client, world):
    db, bid = world["db"], world["bid"]
    db.student_profiles.insert_one({"id": "s_ecc3", "barn_id": bid, "minor_status": "minor_13_to_17",
                                    "user_id": world["owner_id"], TAG: True})
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"student_profile_id": "s_ecc3"},
                                                    "$unset": {"birthdate": "", "minor_status": ""}})
    version = _save(client, world["mgr"]).json()["current"]
    assert _waiting(client, world["owner"]) == []
    assert _approve(client, world["owner"], version).status_code == 404



def test_a_child_the_barn_records_as_a_minor_on_their_rider_row_doesnt_approve_for_themselves(client, world):
    """The barn records a rider's age on the riders row (PUT /riders/{id}/age), not on the student profile the row and
    the child's login link. A child whose profile still says adult, once the barn records a minor's birthdate on their
    row, isn't asked any more, and the approval they gave before doesn't count: their guardian is asked for them."""
    db, bid = world["db"], world["bid"]
    child, child_id = world["owner"], world["owner_id"]
    db.student_profiles.insert_one({"id": "s_ecc_row", "barn_id": bid, "user_id": child_id, "minor_status": "adult",
                                    TAG: True})
    db.users.update_one({"id": child_id}, {"$set": {"student_profile_id": "s_ecc_row"},
                                           "$unset": {"birthdate": "", "minor_status": ""}})
    db.riders.insert_one({"id": "r_ecc_row", "barn_id": bid, "user_id": child_id, "student_profile_id": "s_ecc_row",
                          "name": "Olive Owner", "status": "active", TAG: True})
    guardian, guardian_id = _account(client, db, bid, "parent", "Gwen Guardian")
    db.guardian_links.insert_one({"id": "gl_ecc_row", "barn_id": bid, "guardian_user_id": guardian_id,
                                  "student_profile_id": "s_ecc_row", "status": "active",
                                  "authority_scopes": ["CARE", "DOCUMENT_SIGNATURE"], TAG: True})
    version = _save(client, world["mgr"]).json()["current"]
    assert [v["id"] for v in _waiting(client, child)] == [version["id"]]       # an adult, by every record so far
    assert _approve(client, child, version).status_code == 200
    teen = date(date.today().year - 15, 1, 1).isoformat()                     # 15 all this year
    r = client.put("/api/riders/r_ecc_row/age", headers=world["mgr"], json={"birthdate": teen})
    assert r.status_code == 200, r.text
    assert _approve(client, child, version).status_code == 404                # not asked: the row says 15
    assert [(v["id"], v["for_user_id"]) for v in _waiting(client, guardian) if v["party"] == "barn"] == [
        (version["id"], child_id)]                                             # the child's own approval doesn't cover
    assert _approve(client, guardian, version, for_user_id=child_id).status_code == 200


def test_a_minor_age_on_the_childs_rider_row_in_another_barn_keeps_them_from_approving_here(client, world):
    """An age is a fact about the person, not the barn: every rider row linked to the login counts, in every barn, and
    the strictest known age wins (G-011). The child's profile here and their profile in another barn both say adult.
    The other barn's row, as POST /riders makes it (linked to that barn's profile only, no user id), then records 14.
    The clause here doesn't ask the child any more, and the approval they gave doesn't count."""
    db, bid = world["db"], world["bid"]
    child, child_id = world["owner"], world["owner_id"]
    other = f"{bid}_other"
    db.student_profiles.insert_one({"id": "s_ecc_here", "barn_id": bid, "user_id": child_id, "minor_status": "adult",
                                    TAG: True})
    db.student_profiles.insert_one({"id": "s_ecc_there", "barn_id": other, "linked_user_id": child_id,
                                    "minor_status": "adult", TAG: True})
    db.users.update_one({"id": child_id}, {"$set": {"student_profile_id": "s_ecc_here"},
                                           "$unset": {"birthdate": "", "minor_status": ""}})
    db.riders.insert_one({"id": "r_ecc_there", "barn_id": other, "student_profile_id": "s_ecc_there",
                          "name": "Olive Owner", "status": "active", "minor_status": "adult", "age": 30, TAG: True})
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, child, version).status_code == 200                # an adult, by every record so far
    assert _approve(client, child, version).status_code == 200                # and still asked
    fourteen = date(date.today().year - 14, 1, 1).isoformat()                 # 14 all this year
    # As PUT /riders/{id}/age writes it:
    db.riders.update_one({"id": "r_ecc_there"}, {"$set": {"age": 14, "birthdate": fourteen,
                                                          "minor_status": "minor_13_to_17"}})
    assert _approve(client, child, version).status_code == 404                # not asked: that barn's row says 14


def test_an_ended_rider_row_recording_a_minor_beside_a_live_adult_profile_lets_the_owner_approve(client, world):
    """Only live rider rows compete with the profile (the lead's Training ruling, rider_access.is_live_record). The
    child's profile says adult; an archived row linking it records 15. The owner still approves for themselves."""
    db, bid = world["db"], world["bid"]
    child, child_id = world["owner"], world["owner_id"]
    db.student_profiles.insert_one({"id": "s_ecc_live", "barn_id": bid, "user_id": child_id, "minor_status": "adult",
                                    TAG: True})
    db.users.update_one({"id": child_id}, {"$set": {"student_profile_id": "s_ecc_live"},
                                           "$unset": {"birthdate": "", "minor_status": ""}})
    fifteen = date(date.today().year - 15, 1, 1).isoformat()                  # 15 all this year
    db.riders.insert_one({"id": "r_ecc_ended", "barn_id": bid, "user_id": child_id, "student_profile_id": "s_ecc_live",
                          "name": "Olive Owner", "status": "archived", "archived_at": "2026-11-01T00:00:00+00:00",
                          "birthdate": fifteen, "minor_status": "minor_13_to_17", TAG: True})
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, child, version).status_code == 200


def _link(db, world, client_id, link_id="tcl_ecc"):
    db.trainer_client_links.insert_one({"id": link_id, "barn_id": world["bid"], "trainer_user_id": world["trainer_id"],
                                        "client_user_id": client_id, "state": "active", "live": True, TAG: True})


@pytest.mark.parametrize("through", ["horse", "trainer-link"])
def test_a_student_whose_age_the_barn_doesnt_know_isnt_asked(client, world, through):
    """Their login's own age reads as unknown (the profile records none), which on its own is asked. The barn holds an
    unknown-age student as a minor until it knows: for a horse there (stopped_as_a_minor), and for a trainer's link
    there (trainer_clients.relation_counts). Their guardian approves instead."""
    db, bid = world["db"], world["bid"]
    if through == "horse":
        version = _save(client, world["mgr"]).json()["current"]
        who, uid = world["owner"], world["owner_id"]
    else:
        version = _save(client, world["trainer"], TRAINER_BLANKS).json()["current"]
        who, uid = world["stranger"], world["stranger_id"]
        _link(db, world, uid)
    assert [v["id"] for v in _waiting(client, who)] == [version["id"]]
    db.student_profiles.insert_one({"id": f"s_ecc_{through}", "barn_id": bid, "user_id": uid, TAG: True})
    db.users.update_one({"id": uid}, {"$set": {"student_profile_id": f"s_ecc_{through}"},
                                      "$unset": {"birthdate": "", "minor_status": ""}})
    assert _waiting(client, who) == []
    assert _approve(client, who, version).status_code == 404


def test_a_client_who_left_the_trainers_barn_isnt_asked_through_the_link(client, world):
    db = world["db"]
    version = _save(client, world["trainer"], TRAINER_BLANKS).json()["current"]
    _link(db, world, world["stranger_id"])
    assert [v["id"] for v in _waiting(client, world["stranger"])] == [version["id"]]
    db.users.update_one({"id": world["stranger_id"]}, {"$set": {"barn_id": world["other_bid"]}})
    assert _waiting(client, world["stranger"]) == []
    assert _approve(client, world["stranger"], version).status_code == 404

@pytest.mark.parametrize("gone", [{"status": "archived"}, {"status": "inactive"}, {"archived_at": "2026-12-01T00:00:00+00:00"},
                                  {"life_status": "deceased"}, {"lifecycle_state": "merged"}],
                         ids=["archived", "inactive", "archived-at", "deceased", "merged"])
def test_a_horse_no_longer_at_the_barn_asks_nothing(client, world, gone):
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": gone})
    _save(client, world["mgr"])
    _save(client, world["trainer"], TRAINER_BLANKS)
    assert _waiting(client, world["owner"]) == []


@pytest.mark.parametrize(("owner_field", "trainer_field"), [("secondary_owner_ids", "trainer_user_id"),
                                                            ("owner_user_ids", "trainer_id")])
def test_co_owners_and_either_trainer_field_count(client, world, owner_field, trainer_field):
    db = world["db"]
    db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "name": "Twin",
                          "status": "active", "owner_id": "someone-else", owner_field: [world["stranger_id"]],
                          trainer_field: world["trainer_id"], TAG: True})
    _save(client, world["mgr"])
    _save(client, world["trainer"], TRAINER_BLANKS)
    assert sorted(v["party"] for v in _waiting(client, world["stranger"])) == ["barn", "trainer"]


def test_nobody_is_asked_to_approve_their_own(client, world):
    db = world["db"]
    for uid, name in ((world["mgr_id"], "Mgr Horse"), (world["trainer_id"], "Trainer Horse")):
        db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "name": name,
                              "status": "active", "owner_id": uid, "trainer_id": world["trainer_id"], TAG: True})
    _save(client, world["mgr"])
    _save(client, world["trainer"], TRAINER_BLANKS)
    assert [v["party"] for v in _waiting(client, world["mgr"])] == ["trainer"]      # the trainer's, never their own barn's
    assert [v["party"] for v in _waiting(client, world["trainer"])] == ["barn"]     # the barn's, never their own


def test_a_barn_kept_in_the_older_record_is_found(client, world):
    db, bid = world["db"], world["bid"]
    db.barns.delete_one({"id": bid})
    db.barn.update_one({"id": bid}, {"$set": {"name": "Legacy Meadow"}})
    saved = _save(client, world["mgr"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["current"]["party_name"] == "Legacy Meadow"


def test_each_save_attempt_has_its_own_audit_rows_and_outcome(client, world, monkeypatch):
    """An audit row keyed by version number could name words never stored. Each attempt has its own intent and
    outcome (audit.required_action); the version row's own _id refuses the loser of a race."""
    db = world["db"]
    first = _save(client, world["mgr"]).json()["current"]
    assert db[records.VERSIONS].find_one({"id": first["id"]})["_id"] == f"barn:{world['bid']}:1"
    assert _save(client, world["mgr"], {**BLANKS, "reimbursement_days": 14}).json()["current"]["version"] == 2
    real = records.current_version

    async def stale(db_, party, party_id):           # read before the other save landed
        return await db_[records.VERSIONS].find_one({"id": first["id"]}, {"_id": 0})

    monkeypatch.setattr(records, "current_version", stale)
    lost = _save(client, world["mgr"], {**BLANKS, "reimbursement_days": 7})
    assert lost.status_code == 409 and lost.json()["detail"]["code"] == "clause_saved_since"   # the page's reload card
    monkeypatch.setattr(records, "current_version", real)
    assert db[records.VERSIONS].count_documents({"party_id": world["bid"]}) == 2
    intents = list(db.audit_log.find({"action": "care.emergency_clause_saved.intent", "metadata.version": 2}, {"_id": 0}))
    assert len(intents) == 2 and len({i["metadata"]["action_id"] for i in intents}) == 2
    outcomes = {o["metadata"]["action_id"]: o["outcome"] for o in db.audit_log.find(
        {"action": "care.emergency_clause_saved", "metadata.phase": "outcome"}, {"_id": 0})}
    by_days = {i["metadata"]["sha256"]: outcomes[i["metadata"]["action_id"]] for i in intents}
    stored = db[records.VERSIONS].find_one({"party_id": world["bid"], "version": 2})["sha256"]
    assert by_days[stored] == "success" and sorted(by_days.values()) == ["refused", "success"]
    assert {i["barn_id"] for i in intents} == {world["bid"]}                       # the barn's own log



class _AnswerLost(Exception):
    """The database stored the row, and its answer never came back."""


def _stored_then_lost(monkeypatch, collection):
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.insert_one

    async def insert_one(self, document, *args, **kwargs):
        result = await real(self, document, *args, **kwargs)
        if self.name == collection:
            raise _AnswerLost(collection)
        return result

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", insert_one)


def _outcomes(db, action):
    return [o["outcome"] for o in db.audit_log.find({"action": action, "metadata.phase": "outcome"}, {"_id": 0})]


def test_a_save_whose_answer_is_lost_after_it_is_stored_is_logged_as_uncertain(client, world, monkeypatch):
    """audit.ActionHandle.effect_started before the insert: once the write may have landed, an error is `uncertain`."""
    db = world["db"]
    _stored_then_lost(monkeypatch, records.VERSIONS)
    with pytest.raises(_AnswerLost):
        _save(client, world["mgr"])
    assert db[records.VERSIONS].count_documents({"party_id": world["bid"]}) == 1       # it did land
    assert _outcomes(db, "care.emergency_clause_saved") == ["uncertain"]


def test_an_approval_whose_answer_is_lost_after_it_is_stored_is_logged_as_uncertain(client, world, monkeypatch):
    db = world["db"]
    version = _save(client, world["mgr"]).json()["current"]
    _stored_then_lost(monkeypatch, records.APPROVALS)
    with pytest.raises(_AnswerLost):
        _approve(client, world["owner"], version)
    assert db[records.APPROVALS].count_documents({"clause_id": version["id"]}) == 1
    assert _outcomes(db, "care.emergency_clause_approved") == ["uncertain"]


def test_an_approval_that_loses_the_race_to_the_same_request_records_no_effect(client, world, monkeypatch):
    """Two requests for the same approval: the one whose insert meets the other's row stored nothing (refused), and
    still answers with the list."""
    db = world["db"]
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, world["owner"], version).status_code == 200

    async def not_yet(db_, row_id):                 # read before the other request's row landed
        return False

    monkeypatch.setattr(records, "_given", not_yet)
    again = _approve(client, world["owner"], version)
    assert again.status_code == 200 and again.json()["to_approve"] == []
    assert db[records.APPROVALS].count_documents({"clause_id": version["id"]}) == 1
    assert sorted(_outcomes(db, "care.emergency_clause_approved")) == ["refused", "success"]


def test_start_up_drops_the_one_approval_per_owner_index(world):
    """Until 20 Dec the unique (clause_id, user_id) index allowed one approval per owner and version; a second guardian's
    approval for the same child needs a row of its own. Start-up drops that index where it exists, whatever else is
    there, and makes the (clause_id, user_id, approved_by_user_id) one; run again, it changes nothing."""
    from motor.motor_asyncio import AsyncIOMotorClient
    db = world["db"]
    db.drop_collection(records.APPROVALS)
    db[records.APPROVALS].create_index([("clause_id", 1), ("user_id", 1)], unique=True)

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await records.ensure_indexes(mongo[db.name])
            await records.ensure_indexes(mongo[db.name])
        finally:
            mongo.close()
    asyncio.run(go())
    keys = {tuple(i["key"]): bool(i.get("unique")) for i in db[records.APPROVALS].index_information().values()}
    assert (("clause_id", 1), ("user_id", 1)) not in keys
    assert keys[(("clause_id", 1), ("user_id", 1), ("approved_by_user_id", 1))] is True


def test_start_up_makes_the_clauses_indexes(world):
    """core/lifespan calls records.ensure_indexes; the start-up harness (test_dunning_test_environment) stands in for it."""
    from motor.motor_asyncio import AsyncIOMotorClient
    db = world["db"]
    for coll in (records.VERSIONS, records.APPROVALS):      # the app's start-up made them: start here from none
        db.drop_collection(coll)

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await records.ensure_indexes(mongo[db.name])
        finally:
            mongo.close()
    asyncio.run(go())
    made = {name: (tuple(i["key"]), bool(i.get("unique")))
            for coll in (records.VERSIONS, records.APPROVALS) for name, i in db[coll].index_information().items()}
    assert set(made.values()) >= {((("party", 1), ("party_id", 1), ("version", 1)), True), ((("id", 1),), True),
                                  ((("clause_id", 1), ("user_id", 1), ("approved_by_user_id", 1)), True),
                                  ((("user_id", 1),), False),
                                  ((("approved_by_user_id", 1),), False)}


def test_a_trainers_clause_is_logged_by_the_platform_not_a_clients_barn(client, world):
    db = world["db"]
    version = _save(client, world["trainer"], TRAINER_BLANKS).json()["current"]
    assert _approve(client, world["owner"], version).status_code == 200
    rows = list(db.audit_log.find({"action": {"$regex": "^care\\.emergency_clause_"}}, {"_id": 0, "action": 1, "barn_id": 1}))
    assert rows and {r["barn_id"] for r in rows} == {"platform"}
    approval = db[records.APPROVALS].find_one({"clause_id": version["id"]})
    assert approval["_id"] == f"{version['id']}:{world['owner_id']}"


def test_a_client_gets_only_what_the_card_shows(client, world):
    _save(client, world["mgr"])
    waiting = _waiting(client, world["owner"])
    assert set(waiting[0]) == {"id", "party", "party_id", "party_name", "version", "title", "paragraphs", "sha256",
                               "for_user_id", "for_self", "for_name"}
    assert (waiting[0]["for_user_id"], waiting[0]["for_self"], waiting[0]["for_name"]) == (world["owner_id"], True, None)


def test_not_listed_as_excluded_is_refused_until_the_vet_lists_exist(client, world):
    assert _save(client, world["mgr"], {**BLANKS, "exclude_listed_providers": True}).status_code == 422
    without = {k: v for k, v in BLANKS.items() if k != "exclude_listed_providers"}
    saved = _save(client, world["mgr"], without).json()["current"]
    assert saved["blanks"]["exclude_listed_providers"] is False
    assert "not listed as excluded" not in saved["paragraphs"][2]


@pytest.mark.parametrize("gone", ["left", "not-a-trainer"])
def test_a_trainer_who_left_or_is_no_longer_a_trainer_asks_nobody(client, world, gone):
    db = world["db"]
    _save(client, world["trainer"], TRAINER_BLANKS)
    db.trainer_client_links.insert_one({"id": "tcl_gone", "barn_id": world["bid"], "trainer_user_id": world["trainer_id"],
                                        "client_user_id": world["stranger_id"], "state": "active", "live": True, TAG: True})
    assert {v["party"] for v in _waiting(client, world["owner"])} == {"trainer"}     # named on the horse
    assert {v["party"] for v in _waiting(client, world["stranger"])} == {"trainer"}  # through the link
    change = {"barn_id": "barn_elsewhere"} if gone == "left" else {"role": "horse_owner"}
    db.users.update_one({"id": world["trainer_id"]}, {"$set": change})
    assert _waiting(client, world["owner"]) == []
    assert _waiting(client, world["stranger"]) == []


def test_a_child_whose_age_is_only_on_a_linked_profile_isnt_asked_through_a_trainer_link(client, world):
    db = world["db"]
    _save(client, world["trainer"], TRAINER_BLANKS)
    db.trainer_client_links.insert_one({"id": "tcl_kid", "barn_id": world["bid"], "trainer_user_id": world["trainer_id"],
                                        "client_user_id": world["stranger_id"], "state": "active", "live": True, TAG: True})
    assert [v["party"] for v in _waiting(client, world["stranger"])] == ["trainer"]
    db.riders.insert_one({"id": "rider_kid", "barn_id": "barn_elsewhere", "linked_user_id": world["stranger_id"],
                          "birthdate": "2012-03-01", TAG: True})            # another barn's profile: only the login's age
    assert _waiting(client, world["stranger"]) == []


def test_a_manager_working_at_another_barn_isnt_asked_about_the_barn_they_manage(client, world):
    db = world["db"]
    _save(client, world["mgr"])
    db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "name": "Mine",
                          "status": "active", "owner_id": world["mgr_id"], TAG: True})
    db.account_memberships.insert_one({"id": "m_ecc", "user_id": world["mgr_id"], "barn_id": world["bid"],
                                       "account_id": world["bid"], "account_type": "facility", "role": "barn_manager",
                                       "membership_status": "active", TAG: True})
    db.users.update_one({"id": world["mgr_id"]}, {"$set": {"barn_id": world["other_bid"]}})   # working elsewhere now
    assert _waiting(client, world["mgr"]) == []


def test_a_membership_counts_for_its_own_barn_and_its_account_id_only_without_one(client, world):
    """core/barn_members.placed_at: a membership's account_id places it only when it has no barn_id. A manager's row at
    one barn whose account_id names another doesn't make them a manager of the other."""
    db = world["db"]
    version = _save(client, world["other_mgr"]).json()["current"]
    db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["other_bid"], "name": "Elsewhere",
                          "status": "active", "owner_id": world["owner_id"], TAG: True})
    assert [v["id"] for v in _waiting(client, world["owner"])] == [version["id"]]
    db.account_memberships.insert_one({"id": "m_ecc_place", "user_id": world["owner_id"], "barn_id": world["bid"],
                                       "account_id": world["other_bid"], "account_type": "facility",
                                       "role": "barn_manager", "membership_status": "active", TAG: True})
    assert [v["id"] for v in _waiting(client, world["owner"])] == [version["id"]]     # manages the first barn only
    db.account_memberships.update_one({"id": "m_ecc_place"}, {"$set": {"barn_id": None}})
    assert _waiting(client, world["owner"]) == []                                     # now placed at the other


def _other_barns_clause_asks_the_owner(client, world):
    """The other barn saves a clause, and the owner (at home in the first barn) owns a horse there: asked about it."""
    version = _save(client, world["other_mgr"]).json()["current"]
    world["db"].horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["other_bid"],
                                   "name": "Elsewhere", "status": "active", "owner_id": world["owner_id"], TAG: True})
    assert [v["id"] for v in _waiting(client, world["owner"])] == [version["id"]]
    return version


@pytest.mark.parametrize("row, manages", [
    ({"account_type": "facility"}, True),
    ({"account_type": "facility", "source": "users_mirror"}, False),        # the mirror is the home barn itself
    ({"account_type": "individual_owner"}, False),                          # a personal account, not a barn
    ({"account_type": "facility", "role_status": "suspended"}, False),
    ({"account_type": "facility", "membership_status": "ended"}, False),
], ids=["facility", "users-mirror", "not-a-facility", "role-suspended", "membership-ended"])
def test_a_membership_makes_a_manager_only_as_the_app_lets_them_work_there(client, world, row, manages):
    """core/active_barn.barns_for: another barn is one a person manages only through a current facility membership
    there with a manager's role, never the users-mirror row."""
    version = _other_barns_clause_asks_the_owner(client, world)
    world["db"].account_memberships.insert_one({"id": f"m_ecc_{uuid.uuid4().hex[:8]}", "user_id": world["owner_id"],
                                                "barn_id": world["other_bid"], "account_id": world["other_bid"],
                                                "role": "barn_manager", "membership_status": "active", TAG: True, **row})
    assert [v["id"] for v in _waiting(client, world["owner"])] == ([] if manages else [version["id"]])


def test_at_another_barn_the_oldest_membership_decides_the_role(client, world):
    """As the app reads it, a person's first current membership at a barn decides their role there: a later manager's
    row doesn't make an owner there a manager."""
    version = _other_barns_clause_asks_the_owner(client, world)
    for n, role in enumerate(("horse_owner", "barn_manager")):
        world["db"].account_memberships.insert_one({"id": f"m_ecc_first_{n}", "user_id": world["owner_id"],
                                                    "barn_id": world["other_bid"], "account_id": world["other_bid"],
                                                    "account_type": "facility", "role": role,
                                                    "membership_status": "active", TAG: True})
    assert [v["id"] for v in _waiting(client, world["owner"])] == [version["id"]]


def test_the_home_barn_is_managed_by_the_home_role_not_a_stale_mirror(client, world):
    """At home the home role decides: a users-mirror row still naming a manager's role makes nobody a manager."""
    db = world["db"]
    version = _save(client, world["mgr"]).json()["current"]
    assert [v["id"] for v in _waiting(client, world["owner"])] == [version["id"]]
    db.account_memberships.insert_one({"id": "m_ecc_mirror", "user_id": world["owner_id"], "barn_id": world["bid"],
                                       "account_id": world["bid"], "account_type": "facility", "source": "users_mirror",
                                       "role": "barn_manager", "membership_status": "active", TAG: True})
    assert [v["id"] for v in _waiting(client, world["owner"])] == [version["id"]]


def test_a_manager_working_in_another_barn_through_the_switcher_isnt_asked_about_their_home_barn(client, world):
    """Working in another barn (X-Active-Barn) as an owner there, a manager still manages their home barn."""
    db = world["db"]
    _save(client, world["mgr"])
    db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "name": "Mine",
                          "status": "active", "owner_id": world["mgr_id"], TAG: True})
    db.account_memberships.insert_one({"id": "m_ecc_switch", "user_id": world["mgr_id"], "barn_id": world["other_bid"],
                                       "account_id": world["other_bid"], "account_type": "facility",
                                       "role": "horse_owner", "membership_status": "active", TAG: True})
    elsewhere = {**world["mgr"], "X-Active-Barn": world["other_bid"]}
    assert client.get("/api/emergency-care-clause/to-approve", headers=elsewhere).json()["to_approve"] == []
    assert _waiting(client, world["mgr"]) == []


def test_a_membership_read_that_fails_is_raised_never_read_as_none(client, world, monkeypatch):
    """Nobody is asked about a barn they manage because the memberships couldn't be read."""
    from core import active_barn
    _save(client, world["mgr"])

    async def unreadable(db, user, *, strict=False):
        if strict:
            raise RuntimeError("memberships unreadable")
        return []

    monkeypatch.setattr(active_barn, "other_memberships", unreadable)
    with pytest.raises(RuntimeError, match="memberships unreadable"):
        client.get("/api/emergency-care-clause/to-approve", headers=world["owner"])


def _child_of(client, world, guardian_id, name, **link):
    """A minor with their own login and student profile, their guardian's standing link with signature authority, and
    a horse of their own at the barn."""
    db, bid = world["db"], world["bid"]
    headers, kid_id = _account(client, db, bid, "horse_owner", name, minor_status="minor_13_to_17", birthdate="2011-05-01")
    world.setdefault("headers", {})[kid_id] = headers                # the child's own login, for a test that signs in
    sid = f"s_ecc_{kid_id[:12]}"
    db.users.update_one({"id": kid_id}, {"$set": {"student_profile_id": sid}})
    db.student_profiles.insert_one({"id": sid, "barn_id": bid, "minor_status": "minor_13_to_17", "user_id": kid_id,
                                    TAG: True})
    _guard(db, world, guardian_id, sid, **link)
    db.horses.insert_one({"id": f"horse_{sid}", "barn_id": bid, "name": f"{name}'s pony", "status": "active",
                          "owner_id": kid_id, TAG: True})
    return kid_id, sid


def _guard(db, world, guardian_id, sid, **link):
    db.guardian_links.insert_one({"id": f"gl_{sid}_{guardian_id[:8]}", "barn_id": world["bid"],
                                  "guardian_user_id": guardian_id, "student_profile_id": sid, "status": "active",
                                  "authority_scopes": ["CARE", "DOCUMENT_SIGNATURE"], TAG: True, **link})


def _barn_asks(client, headers):
    return [(v["id"], v["for_user_id"], v["for_name"], v["for_self"]) for v in _waiting(client, headers)
            if v["party"] == "barn"]


def test_a_guardian_approves_once_for_each_child_and_a_child_added_later_is_asked_for(client, world):
    """Each approval names the owner it is for (the owner's decision, 20 Dec): a guardian of two children is asked for
    each, and a child who becomes their ward later is asked for even after the others were approved."""
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid1, _ = _child_of(client, world, gid, "Kit One")
    kid2, _ = _child_of(client, world, gid, "Kit Two")
    version = _save(client, world["mgr"]).json()["current"]
    assert _barn_asks(client, guardian) == [(version["id"], kid1, "Kit One", False), (version["id"], kid2, "Kit Two", False)]
    assert _approve(client, guardian, version, for_user_id=kid1).status_code == 200
    assert _barn_asks(client, guardian) == [(version["id"], kid2, "Kit Two", False)]
    assert _approve(client, guardian, version, for_user_id=kid2).status_code == 200
    assert _barn_asks(client, guardian) == []
    kid3, _ = _child_of(client, world, gid, "Kit Three")
    assert _barn_asks(client, guardian) == [(version["id"], kid3, "Kit Three", False)]


def test_an_approval_for_a_child_names_the_child_and_who_approved(client, world, audit):
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid, _ = _child_of(client, world, gid, "Kit One")
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    assert _approve(client, world["owner"], version).status_code == 200
    rows = {r["user_id"]: r for r in db[records.APPROVALS].find({"clause_id": version["id"]}, {"_id": 0})}
    assert {uid: (r["user_name"], r["approved_by_user_id"], r["approved_by_name"], r["on_behalf"]) for uid, r in rows.items()} == {
        kid: ("Kit One", gid, "Gina Guardian", True),
        world["owner_id"]: ("Olive Owner", world["owner_id"], "Olive Owner", False)}
    mine = client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()
    assert sorted((a["user_name"], a["approved_by_name"], a["on_behalf"]) for a in mine["approvals"]) == [
        ("Kit One", "Gina Guardian", True), ("Olive Owner", "Olive Owner", False)]
    intents = [c["metadata"] for c in audit if c["action"] == "care.emergency_clause_approved.intent"]
    assert [(m["for_user_id"], m["on_behalf"]) for m in intents] == [(kid, True), (world["owner_id"], False)]


def test_one_guardians_approval_for_a_child_covers_the_child_for_their_other_guardian(client, world):
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    other, other_id = _account(client, db, world["bid"], "parent", "Hal Guardian")
    kid, sid = _child_of(client, world, gid, "Kit One")
    _guard(db, world, other_id, sid)
    version = _save(client, world["mgr"]).json()["current"]
    assert [a[1] for a in _barn_asks(client, other)] == [kid]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    assert _barn_asks(client, other) == []
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200   # again: recorded once
    assert db[records.APPROVALS].count_documents({"clause_id": version["id"]}) == 1


def test_two_guardians_can_each_approve_for_the_same_child(client, world):
    """One row per owner, approver and version: the second guardian's approval is stored beside the first's."""
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    other, other_id = _account(client, db, world["bid"], "parent", "Hal Guardian")
    kid, sid = _child_of(client, world, gid, "Kit One")
    _guard(db, world, other_id, sid)
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    assert _approve(client, other, version, for_user_id=kid).status_code == 200
    rows = list(db[records.APPROVALS].find({"clause_id": version["id"]}, {"_id": 1, "user_id": 1, "approved_by_user_id": 1}))
    assert sorted((r["user_id"], r["approved_by_user_id"]) for r in rows) == sorted([(kid, gid), (kid, other_id)])
    assert len({r["_id"] for r in rows}) == 2


@pytest.mark.parametrize("ended", [{"status": "suspended"}, {"status": "revoked"}, {"authority_scopes": ["CARE"]}],
                         ids=["suspended", "revoked", "no-signature-authority"])
def test_once_the_guardian_who_approved_stops_counting_the_childs_other_guardian_is_asked_again(client, world, ended):
    """guardian_terms' rule (#1587): an approval given for a child covers them only while the guardian who gave it still
    counts for them. If that guardian stops counting, the row stays as history, the child's other guardians who count
    are asked again, and the barn's list no longer names it."""
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    other, other_id = _account(client, db, world["bid"], "parent", "Hal Guardian")
    kid, sid = _child_of(client, world, gid, "Kit One")
    _guard(db, world, other_id, sid)
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    assert _barn_asks(client, other) == []
    mine = lambda: client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()["approvals"]
    assert [a["user_id"] for a in mine()] == [kid]
    db.guardian_links.update_one({"guardian_user_id": gid, "student_profile_id": sid}, {"$set": ended})
    assert _barn_asks(client, other) == [(version["id"], kid, "Kit One", False)]
    assert mine() == []
    assert db[records.APPROVALS].count_documents({"clause_id": version["id"]}) == 1         # kept as history
    assert _approve(client, other, version, for_user_id=kid).status_code == 200
    assert _barn_asks(client, other) == []
    assert [a["approved_by_name"] for a in mine()] == ["Hal Guardian"]


def test_a_guardian_whose_account_is_gone_no_longer_covers_the_child(client, world):
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    other, other_id = _account(client, db, world["bid"], "parent", "Hal Guardian")
    kid, sid = _child_of(client, world, gid, "Kit One")
    _guard(db, world, other_id, sid)
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    db.users.delete_one({"id": gid})
    assert _barn_asks(client, other) == [(version["id"], kid, "Kit One", False)]


def test_a_child_who_turns_18_is_asked_for_themselves_whatever_their_guardian_approved(client, world):
    """Once a child is asked for themselves, a guardian's approval no longer counts for them."""
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid, sid = _child_of(client, world, gid, "Kit One")
    kid_headers = world["headers"][kid]
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    assert _waiting(client, kid_headers) == []                                         # a child's own login
    db.users.update_one({"id": kid}, {"$set": {"minor_status": "adult", "birthdate": "2000-01-01"}})
    db.student_profiles.update_one({"id": sid}, {"$set": {"minor_status": "adult", "birthdate": "2000-01-01"}})
    assert [(v["id"], v["for_self"]) for v in _waiting(client, kid_headers) if v["party"] == "barn"] == [(version["id"], True)]
    assert _barn_asks(client, guardian) == []                                          # no longer theirs to give
    assert _approve(client, kid_headers, version).status_code == 200
    assert _waiting(client, kid_headers) == []


def test_covered_never_counts_a_childs_own_approval_for_a_guardians_ask(world, monkeypatch):
    """Where a guardian is asked for a child, the child's own approval never covers it. Tested on `_covered` directly,
    as a guard of the shape: the child approving for themselves while the barn holds them as an adult, then recorded as
    a minor there with a guardian who counts for them.
    - PUT /riders/{id}/age changes the rider row only, and for a rider row with a profile the barn's age for the child
      is the stricter of the row's and the profile's (core/minor_communication._with_row_status). So a minor's age
      recorded on the row makes this shape, read through the profile, whose guardian links count; the route test is
      test_a_child_the_barn_records_as_a_minor_on_their_rider_row_doesnt_approve_for_themselves. A row that links no
      profile is weighed against the profile naming the login and keeps that profile's id, so its guardian links count.
    - POST /admin/identity/birthdate-corrections/{user_id} refuses an account whose age a barn record holds
      (barn_record_holds_age), which any profile a guardian is linked through is.
    - POST /student-profiles makes a profile without a link to an account.
    Every approver is taken to count here (`_guardian_counts`), so only the rule that skips the child's own row can
    refuse it (fault R2); a guardian's row, with that guardian counting, does cover."""
    from motor.motor_asyncio import AsyncIOMotorClient
    db = world["db"]
    current = {"id": "v_ecc_guard", "party": "barn", "party_id": world["bid"]}
    row = {"clause_id": "v_ecc_guard", "user_id": "kid_x", TAG: True}
    db[records.APPROVALS].insert_one({**row, "_id": "v_ecc_guard:kid_x", "approved_by_user_id": "kid_x", "on_behalf": False})

    async def everyone(*args, **kwargs):
        return True

    monkeypatch.setattr(records, "_guardian_counts", everyone)

    async def covered():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await records._covered(mongo[db.name], {"id": "guardian_x"}, current, "kid_x")
        finally:
            mongo.close()
    assert asyncio.run(covered()) is False
    db[records.APPROVALS].insert_one({**row, "_id": "v_ecc_guard:kid_x:guardian_y", "approved_by_user_id": "guardian_y",
                                      "on_behalf": True})
    assert asyncio.run(covered()) is True


def test_a_guardian_who_owns_a_horse_too_is_asked_for_themselves_and_for_their_child(client, world):
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid, _ = _child_of(client, world, gid, "Kit One")
    db.horses.insert_one({"id": f"horse_ecc_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "name": "Gina's",
                          "status": "active", "owner_id": gid, TAG: True})
    version = _save(client, world["mgr"]).json()["current"]
    assert _barn_asks(client, guardian) == [(version["id"], gid, None, True), (version["id"], kid, "Kit One", False)]
    assert _approve(client, guardian, version).status_code == 200                     # for themselves
    assert _barn_asks(client, guardian) == [(version["id"], kid, "Kit One", False)]


def test_a_guardian_approves_only_for_a_child_they_answer_for(client, world):
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid, _ = _child_of(client, world, gid, "Kit One", authority_scopes=["CARE"])     # no signature authority
    version = _save(client, world["mgr"]).json()["current"]
    for someone in (kid, world["owner_id"], world["stranger_id"], "no_such_person"):
        assert _approve(client, guardian, version, for_user_id=someone).status_code == 404
    assert db[records.APPROVALS].count_documents({}) == 0
    assert _approve(client, world["owner"], version, for_user_id=kid).status_code == 404   # an owner, for someone else


def test_a_guardian_who_is_only_the_payer_on_a_childs_owner_record_is_asked_only_for_the_child(client, world):
    """A guardian named on a child's owner record as the account that pays (account_user_id) isn't an owner: they are
    asked for the child, never for themselves (owner_side_basis: a minor's record speaks only for its own people)."""
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid, _ = _child_of(client, world, gid, "Kit One")
    db.owners.insert_one({"id": "own_ecc_kid", "barn_id": world["bid"], "user_id": kid, "account_user_id": gid, TAG: True})
    db.horses.update_one({"owner_id": kid}, {"$set": {"owner_id": "own_ecc_kid"}})
    version = _save(client, world["mgr"]).json()["current"]
    assert _barn_asks(client, guardian) == [(version["id"], kid, "Kit One", False)]
    assert _approve(client, guardian, version).status_code == 404


def _export_of(world, user_id):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.account_lifecycle import export_user_data
    name = world["db"].name

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            user = await mongo[name].users.find_one({"id": user_id}, {"_id": 0})
            return await export_user_data(mongo[name], user)
        finally:
            mongo.close()
    return asyncio.run(go())


def test_the_export_lists_approvals_given_for_a_child_and_the_childs_says_a_guardian_approved(client, world):
    """As guardian_terms does for the Terms: the guardian's export has the full record; the child's says only that a
    parent or guardian approved, which version and when, not the guardian's internet address."""
    db = world["db"]
    guardian, gid = _account(client, db, world["bid"], "parent", "Gina Guardian")
    kid, _ = _child_of(client, world, gid, "Kit One")
    version = _save(client, world["mgr"]).json()["current"]
    assert _approve(client, guardian, version, for_user_id=kid).status_code == 200
    given = _export_of(world, gid)
    assert given["emergency_care_clause_approvals"] == [{
        "party": "barn", "party_id": world["bid"], "version": 1, "sha256": version["sha256"],
        "approved_at": given["emergency_care_clause_approvals"][0]["approved_at"], "ip": "testclient",
        "approved_for": "Kit One"}]
    assert "emergency_care_clause_approvals_about_me" not in given
    about = _export_of(world, kid)
    assert "emergency_care_clause_approvals" not in about
    assert about["emergency_care_clause_approvals_about_me"] == [{
        "party": "barn", "party_id": world["bid"], "version": 1,
        "approved_at": given["emergency_care_clause_approvals"][0]["approved_at"], "approved_by": "a parent or guardian"}]
    assert about["cut_off"]["emergency_care_clause_approvals_about_me"] is False


def test_the_deletion_page_says_approvals_and_saved_versions_are_kept():
    from core.account_lifecycle import DELETION_PREVIEW
    kept = next(s for s in DELETION_PREVIEW if s["kind"] == "kept")["items"]
    line = [i for i in kept if i.startswith("If you approved a barn's or a trainer's emergency veterinary care clause")]
    assert len(line) == 1 and "internet address" in line[0] and "your name stays on each version you saved" in line[0]
    assert "or a parent or guardian approved one for you" in line[0] and "your name" in line[0]


def test_only_a_barn_or_trainer_with_a_current_unapproved_clause_is_checked_and_one_horse_proves_it(client, world, monkeypatch):
    """Barns and trainers with no current clause, or one already approved, are dropped before any standing is
    checked, and the first horse that proves one settles it."""
    db = world["db"]
    for n in range(4):
        db.horses.insert_one({"id": f"horse_ecc_many_{n}", "barn_id": world["bid"], "name": f"Many {n}", "status": "active",
                              "owner_id": world["owner_id"], TAG: True})
    from core import care_item_instructions as cii
    real, calls = cii.owner_side_basis, []

    async def counted(*args, **kwargs):
        calls.append(args[2]["id"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(cii, "owner_side_basis", counted)
    assert _waiting(client, world["owner"]) == [] and calls == []                   # no clause anywhere: nothing checked
    version = _save(client, world["mgr"]).json()["current"]
    calls.clear()
    assert [v["party"] for v in _waiting(client, world["owner"])] == ["barn"] and len(calls) == 1
    assert _approve(client, world["owner"], version).status_code == 200
    calls.clear()
    assert _waiting(client, world["owner"]) == [] and calls == []                   # approved: nothing checked




# ------------------------------------------------------------------ paragraph 3 and the vet lists (#1588)

def test_with_the_vet_lists_on_the_page_is_offered_not_listed_as_excluded_and_a_version_takes_it(client, world,
                                                                                                  monkeypatch):
    monkeypatch.setenv(vet_lists.ENV, "1")
    for who in ("mgr", "trainer"):
        assert client.get("/api/emergency-care-clause/mine", headers=world[who]).json()["exclude_choice_offered"] is True
    saved = _save(client, world["mgr"], {**BLANKS, "exclude_listed_providers": True})
    assert saved.status_code == 200, saved.text
    current = saved.json()["current"]
    assert current["blanks"]["exclude_listed_providers"] is True and current["template_version"] == clause.TEMPLATE_VERSION
    assert current["paragraphs"][2].endswith("licensed veterinarian not listed as excluded.")
    trainer = _save(client, world["trainer"], {**TRAINER_BLANKS, "exclude_listed_providers": True})
    assert trainer.status_code == 200 and trainer.json()["current"]["paragraphs"][2].endswith("not listed as excluded.")


def test_off_the_page_is_not_offered_not_listed_as_excluded(client, world, monkeypatch):
    monkeypatch.delenv(vet_lists.ENV, raising=False)
    assert "exclude_choice_offered" not in client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()


def test_a_version_stored_with_not_listed_as_excluded_stands_once_the_vet_lists_are_off(client, world, monkeypatch):
    """The switch gates choosing paragraph 3, never a clause already in force: its words, its approvals and a client's
    approval of it all stand. A new save then needs the blank left out."""
    monkeypatch.setenv(vet_lists.ENV, "1")
    version = _save(client, world["mgr"], {**BLANKS, "exclude_listed_providers": True}).json()["current"]
    monkeypatch.delenv(vet_lists.ENV)
    mine = client.get("/api/emergency-care-clause/mine", headers=world["mgr"]).json()
    assert "exclude_choice_offered" not in mine
    assert (mine["current"]["id"], mine["current"]["paragraphs"]) == (version["id"], version["paragraphs"])
    assert mine["current"]["blanks"]["exclude_listed_providers"] is True
    waiting = _waiting(client, world["owner"])
    assert [w["id"] for w in waiting] == [version["id"]]
    assert waiting[0]["paragraphs"][2].endswith("not listed as excluded.")
    assert _approve(client, world["owner"], waiting[0]).status_code == 200
    assert _save(client, world["mgr"], {**BLANKS, "exclude_listed_providers": True}).status_code == 422
    again = _save(client, world["mgr"]).json()["current"]
    assert again["version"] == 2 and "not listed as excluded" not in again["paragraphs"][2]
