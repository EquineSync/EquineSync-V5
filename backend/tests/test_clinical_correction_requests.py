"""FF-06-R008-B: the owner side asks for a correction of a clinical entry, and its source decides.

Behind HLC_FEATURES=clinical_corrections, with R008-A (core/clinical_correction_requests.py). Founder 14a, 14b, 14c and
14d (2026-11-09T01:54:27Z) and answer 19 (2026-11-09T12:08:37Z); the design the lead agreed on 23 Nov 2026 (#1693), with
the lead's answers read at 2026-11-23T20:39Z:
- only the owner side asks (an owner, or a guardian for a minor owner), on an entry it reads;
- a barn entry goes to whoever may correct it there (R008-A's rule), never to anyone the owner side removed (FD-27);
- "the vet's finding is wrong" is unresolved at once, with words, and stays in My Requests;
- a provider's result goes to that provider while their grant stands; a newer result alone never answers it;
- accepting writes the correction and answers the request in one transaction; a changed entry makes it stale;
- evidence is a message-attachment upload the request claims, read privately, with an audit row for each read.
Real app and Mongo.
"""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import storage
from core import clinical_correction_requests as ccr, clinical_corrections as cc, hlc_features
from test_clinical_corrections import (  # noqa: F401  (switched_on is a fixture)
    BARN, OTHER, PEOPLE, _as, _correct, _headers, _injury, _mark, _person, _seed, _vet, switched_on,
)

ASKED = "clinical_correction.requested"
ANSWERED = "clinical_correction.answered"
ASKED_AT = "2026-11-24T00:00:00+00:00"   # when a request asked through the core, not a route, says it was asked
PDF = {"filename": "photo-notes.pdf", "mime_type": "application/pdf", "byte_size": 2048}


def _ask(client, uid="owner_o", horse="h1", **body):
    return client.post(f"/api/horses/{horse}/clinical-correction-requests", headers=_as(uid), json=body)


def _typed(rid, collection="injuries", **over):
    return {"collection": collection, "record_id": rid, "kind": "typed_wrong", "changes": {"title": "Heel bruise"},
            "reason": "It was a bruise, not a cut", **over}


def _asked(client, rid, collection="injuries", uid="owner_o", horse="h1", **over):
    made = _ask(client, uid, horse, **_typed(rid, collection, **over))
    assert made.status_code == 201, made.text
    return made.json()["request"]["id"]


def _mine(client, uid="owner_o"):
    answer = client.get("/api/me/clinical-correction-requests", headers=_as(uid))
    assert answer.status_code == 200, answer.text
    return {r["id"]: r for r in answer.json()["requests"]}


def _for_horse(client, uid, horse="h1"):
    return client.get(f"/api/horses/{horse}/clinical-correction-requests", headers=_as(uid))


def _told(db, event, request_id):
    return {n["user_id"] for n in db.notifications.find({"event_type": event, "event_id": f"clinical_request:{request_id}"})}


def _decline(client, uid, request_id, explanation="The photo shows the cut was there"):
    return client.post(f"/api/clinical-correction-requests/{request_id}/decline", headers=_as(uid),
                       json={"explanation": explanation})


def _upload(client, uid="owner_o", confirm=True):
    made = client.post("/api/messages/attachments/upload-intent", headers=_as(uid), json=PDF)
    assert made.status_code == 201, made.text
    att = made.json()["attachment"]["id"]
    if confirm:
        done = client.post(f"/api/messages/attachments/{att}/confirm", headers=_as(uid), json={"byte_size": PDF["byte_size"]})
        assert done.status_code == 200, done.text
    return att


# ---------------- The switch ----------------

def test_every_route_is_404_with_the_switch_off(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    rid = _injury(client)
    assert _ask(client, **_typed(rid)).status_code == 404
    assert _ask(client, **_typed(rid, attachment_ids="x", reason=5)).status_code == 404   # a malformed body too
    assert _decline(client, "manager", "x", explanation=5).status_code == 404
    assert _for_horse(client, "owner_o").status_code == 404
    assert _for_horse(client, "manager").status_code == 404
    assert client.get("/api/me/clinical-correction-requests", headers=_as("owner_o")).status_code == 404
    assert client.get("/api/clinical-correction-requests", headers=_as("manager")).status_code == 404
    for path in ("decline", "withdraw", "answer"):
        assert client.post(f"/api/clinical-correction-requests/x/{path}", headers=_as("owner_o"), json={}).status_code == 404
    assert client.get("/api/clinical-correction-requests/x/evidence/y", headers=_as("owner_o")).status_code == 404
    assert _correct(client, "manager", "injuries", rid, changes={"title": "X"}, reason="x",
                    request_id="x").status_code == 404
    assert db[ccr.COLLECTION].count_documents({}) == 0


# ---------------- Who asks, and who is told ----------------

def test_the_owner_asks_about_an_injury_and_everyone_who_may_correct_it_is_told(client, isolated_app_database,
                                                                               switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)   # recorded by groom_g, on Comet (trainer_t's)
    made = _ask(client, **_typed(rid))
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    assert (request["status"], request["words"]) == (ccr.PENDING, ccr.WAITING_FOR_THE_BARN)
    assert request["changes"] == {"title": "Heel bruise"} and request["reason"] == "It was a bruise, not a cut"
    # The recorder, barn management and the horse's trainer: answer 19's care managers.
    assert _told(db, ASKED, request["id"]) == {"groom_g", "manager", "barn_owner", "trainer_t"}
    row = db[ccr.COLLECTION].find_one({"id": request["id"]})
    assert row["requested_as"] == "owner" and row["record_version"] == 0 and row["route"] == "barn"
    assert row["notification"]["state"] == "notified"
    assert "decider_user_ids" not in request and "notification" not in request   # the owner reads the outcome, not who


@pytest.mark.parametrize("uid,code", [
    ("manager", 403),     # staff correct entries themselves (R008-A); they don't ask
    ("groom_g", 403),
    ("vet_p", 403),       # a provider
    ("owner_q", 404),     # an owner, but not of this horse
    ("manager_x", 403),   # another barn's staff: refused before any horse is read
])
def test_only_the_owner_side_asks(client, isolated_app_database, switched_on, uid, code):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one(_person("owner_q", "horse_owner"))
    PEOPLE_HERE = {**PEOPLE, "owner_q": "horse_owner", "manager_x": "barn_manager"}
    rid = _injury(client)
    barn = OTHER if uid == "manager_x" else BARN
    answer = client.post("/api/horses/h1/clinical-correction-requests", headers=_headers(uid, PEOPLE_HERE[uid], barn),
                         json=_typed(rid))
    assert answer.status_code == code, answer.text
    assert db[ccr.COLLECTION].count_documents({}) == 0


def test_a_guardian_asks_for_a_minor_owner(client, isolated_app_database, switched_on):
    from test_c103_minor_owner_writes import _headers as c103_headers, _seed as c103_seed
    db = isolated_app_database
    c103_seed(db, client)
    made = client.post("/api/vet-records", headers=c103_headers("manager", "barn_manager"),
                       json={"horse_id": "h_minor", "type": "exam", "title": "Wellness exam", "date": "2026-11-02",
                             "vet_name": "Dr Ames"})
    assert made.status_code == 200, made.text
    asked = client.post("/api/horses/h_minor/clinical-correction-requests", headers=c103_headers("guardian", "parent"),
                        json={"collection": "vet_records", "record_id": made.json()["id"], "kind": "typed_wrong",
                              "changes": {"date": "2026-11-03"}, "reason": "The exam was on the 3rd"})
    assert asked.status_code == 201, asked.text
    assert db[ccr.COLLECTION].find_one({"id": asked.json()["request"]["id"]})["requested_as"] == "guardian"
    refused = client.post("/api/horses/h_minor/clinical-correction-requests", headers=c103_headers("stranger", "parent"),
                          json={"collection": "vet_records", "record_id": made.json()["id"], "kind": "typed_wrong",
                                "changes": {"date": "2026-11-03"}, "reason": "x"})
    assert refused.status_code == 404, refused.text


def test_a_member_of_staff_the_owner_removed_is_never_told_never_reads_and_never_decides(client, isolated_app_database,
                                                                                       switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)   # groom_g recorded it
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["groom_g", "trainer_t"]}})
    request_id = _asked(client, rid)
    assert _told(db, ASKED, request_id) == {"manager", "barn_owner"}
    assert _for_horse(client, "groom_g").status_code == 404
    assert _decline(client, "groom_g", request_id).status_code == 404
    assert _correct(client, "groom_g", "injuries", rid, changes={"title": "Heel bruise"}, reason="x",
                    request_id=request_id).status_code == 404
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.PENDING


def test_with_nobody_at_the_barn_who_may_correct_it_the_request_is_kept_unresolved(client, isolated_app_database,
                                                                                 switched_on):
    """14c: "If no authorized reviewer is available, retain the request and show it as unresolved"."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client, uid="manager")
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["manager", "barn_owner", "trainer_t"]}})
    made = _ask(client, **_typed(rid))
    assert made.status_code == 201, made.text
    assert (made.json()["request"]["status"], made.json()["request"]["words"]) == (ccr.UNRESOLVED, ccr.NO_REVIEWER)
    assert _told(db, ASKED, made.json()["request"]["id"]) == set()


def test_what_the_owner_may_ask_about(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid, vet = _injury(client), _vet(client)
    assert _ask(client, **_typed(rid, changes={"title": INJURY_TITLE})).status_code == 422          # nothing changes
    assert _ask(client, **_typed(rid, changes={"horse_id": "h2"})).status_code == 422             # not a field it asks
    assert _ask(client, **_typed(rid, reason="  ")).status_code == 422                             # say why
    assert _ask(client, **_typed(rid, reason="x" * 501)).status_code == 422
    assert _ask(client, **_typed(rid, kind="marking", state="lost")).status_code == 422            # not a marking
    assert _ask(client, **_typed(rid, kind="finding")).status_code == 422                          # an injury has no vet
    assert _ask(client, **_typed(rid, collection="medication_logs")).status_code == 422            # Care's (#1694)
    assert _ask(client, **_typed("nope")).status_code == 404
    assert _ask(client, horse="h2", **_typed(rid)).status_code == 404                              # on another horse
    assert _mark(client, "manager", "vet-records", vet, "wrong_horse", reason="Dasher's exam").status_code == 200
    assert _ask(client, **_typed(vet, "vet_records", changes={"title": "Exam"})).status_code == 404   # reads as removed
    assert db[ccr.COLLECTION].count_documents({}) == 0


INJURY_TITLE = "Heel cut"


def test_one_waiting_request_per_entry_per_person_and_the_same_operation_id_is_the_saved_request(
        client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid, other = _injury(client), _injury(client, title="Hock scrape")
    first = _ask(client, **_typed(rid, operation_id="ask-0000-0001"))
    again = _ask(client, **_typed(rid, operation_id="ask-0000-0001"))
    assert (first.status_code, again.status_code) == (201, 200), again.text
    assert first.json()["request"]["id"] == again.json()["request"]["id"]
    assert db[ccr.COLLECTION].count_documents({}) == 1
    assert _ask(client, **_typed(other, operation_id="ask-0000-0001")).status_code == 409   # used for another entry
    assert _ask(client, **_typed(rid, reason="Asking twice")).status_code == 409              # one waiting at a time
    assert _ask(client, **_typed(rid, operation_id="bad id!")).status_code == 422
    assert db[ccr.COLLECTION].count_documents({}) == 1


# ---------------- Deciding ----------------

def test_staff_who_decide_read_the_request_whole_and_others_read_none(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    seen = _for_horse(client, "manager")
    assert seen.status_code == 200, seen.text
    (item,) = seen.json()["requests"]
    assert item["id"] == request_id and item["can_decide"] is True and seen.json()["can_ask"] is False
    assert (item["requested_by_name"], item["requested_as"]) == ("Owner O", "owner")
    assert item["changes"] == {"title": "Heel bruise"} and item["changed_since"] is False
    assert _for_horse(client, "groom_h").json()["requests"] == []   # staff, but not someone who may correct it
    owner = _for_horse(client, "owner_o").json()
    assert owner["can_ask"] is True and [r["id"] for r in owner["requests"]] == [request_id]
    assert "requested_by_name" not in owner["requests"][0] and "can_decide" not in owner["requests"][0]


def test_staff_list_the_barns_open_requests_they_may_decide_in_one_read(client, isolated_app_database, switched_on):
    """The barn's care screens list many horses' entries at once: one read gives each member of staff the waiting and
    unresolved requests they would see on each horse, and nothing else."""
    db = isolated_app_database
    _seed(db)
    on_comet, on_dasher, vet = _injury(client), _injury(client, horse="h2"), _vet(client)
    first, second = _asked(client, on_comet), _asked(client, on_dasher, horse="h2")
    finding = _ask(client, collection="vet_records", record_id=vet, kind="finding", reason="Wrong horse seen").json()
    answered = _asked(client, _injury(client, title="Hock scrape"))
    assert _decline(client, "manager", answered).status_code == 200

    def listed(uid):
        answer = client.get("/api/clinical-correction-requests", headers=_as(uid))
        assert answer.status_code == 200, answer.text
        return {r["id"] for r in answer.json()["requests"]}
    assert listed("manager") == {first, second, finding["request"]["id"]}
    assert listed("trainer_t") == {first, finding["request"]["id"]}   # Comet's trainer; Dasher has none
    assert listed("groom_h") == set()
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
    assert listed("manager") == {second}
    assert client.get("/api/clinical-correction-requests", headers=_as("owner_o")).status_code == 404


def test_accepting_corrects_the_entry_and_answers_the_request_in_one_write(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    done = _correct(client, "manager", "injuries", rid, changes={"title": "Heel bruise"},
                    reason="The owner's photo shows a bruise", request_id=request_id)
    assert done.status_code == 200, done.text
    row = db.injuries.find_one({"id": rid})
    assert row["title"] == "Heel bruise" and cc.version(row) == 1
    entry = row["corrections"][-1]
    assert entry["request_id"] == request_id and entry["reason"] == "The owner's photo shows a bruise"
    assert entry["asked_reason"] == "It was a bruise, not a cut"   # the owner's words, quoted
    saved = db[ccr.COLLECTION].find_one({"id": request_id})
    assert saved["status"] == ccr.APPLIED and saved["decision"]["by_user_id"] == "manager"
    assert saved["decision"]["result"] == cc.CORRECTED
    assert _mine(client)[request_id]["words"] == ccr.CORRECTED_WORDS
    assert _told(db, ANSWERED, request_id) == {"owner_o"}
    assert saved["outcome_notice"]["state"] == "notified"
    # Answered once: a second use of it is refused and writes nothing.
    again = _correct(client, "groom_g", "injuries", rid, version=1, changes={"title": "Heel graze"}, reason="x",
                     request_id=request_id)
    assert again.status_code == 409, again.text
    assert db.injuries.find_one({"id": rid})["title"] == "Heel bruise"


def test_a_marking_answers_a_request_and_says_so(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid, kind="marking", state="entered_in_error", changes=None,
                        reason="Comet never had this injury")
    done = _mark(client, "trainer_t", "injuries", rid, "entered_in_error", reason="Checked with the groom",
                 request_id=request_id)
    assert done.status_code == 200, done.text
    assert db.injuries.find_one({"id": rid})["corrections"][-1]["request_id"] == request_id
    saved = db[ccr.COLLECTION].find_one({"id": request_id})
    assert (saved["status"], saved["decision"]["result"]) == (ccr.APPLIED, cc.ENTERED_IN_ERROR)
    assert _mine(client)[request_id]["words"] == "Marked as entered in error."
    assert _told(db, ANSWERED, request_id) == {"owner_o"}


def test_a_request_on_an_entry_changed_since_it_was_asked_goes_stale_and_is_never_applied(client, isolated_app_database,
                                                                                         switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    # Another correction of the entry: the request is stale at once, and its owner is told.
    assert _correct(client, "groom_g", "injuries", rid, changes={"description": "Small cut, left heel"},
                    reason="Which heel").status_code == 200
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.STALE
    assert _mine(client)[request_id]["words"] == ccr.STALE_WORDS
    assert _told(db, ANSWERED, request_id) == {"owner_o"}
    late = _correct(client, "manager", "injuries", rid, version=1, changes={"title": "Heel bruise"}, reason="x",
                    request_id=request_id)
    assert late.status_code == 409, late.text
    assert db.injuries.find_one({"id": rid})["title"] == INJURY_TITLE
    # The owner may ask again, about the entry as it is now.
    assert _ask(client, **_typed(rid, reason="Still a bruise")).status_code == 201


def test_accepting_after_a_change_the_request_never_heard_of_makes_it_stale(client, isolated_app_database, switched_on):
    """14a: renewed review. However the entry moved on (a move's copy writes its version too), applying it is refused."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    db.injuries.update_one({"id": rid}, {"$set": {"correction_version": 1}})
    # Staff who may not correct it are refused first, and leave the request as it was.
    refused = _correct(client, "groom_h", "injuries", rid, version=1, changes={"title": "Heel bruise"}, reason="x",
                       request_id=request_id)
    assert refused.status_code == 403, refused.text
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.PENDING
    late = _correct(client, "manager", "injuries", rid, version=1, changes={"title": "Heel bruise"}, reason="x",
                    request_id=request_id)
    assert late.status_code == 409 and late.json()["detail"] == ccr.STALE_FOR_THE_DECIDER, late.text
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.STALE
    assert db.injuries.find_one({"id": rid})["title"] == INJURY_TITLE


def test_a_request_answered_while_the_correction_was_being_made_writes_nothing(client, isolated_app_database,
                                                                              switched_on):
    """The correction and the request's answer commit together: a request no longer waiting rolls the correction back."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    request = db[ccr.COLLECTION].find_one({"id": request_id}, {"_id": 0})
    db[ccr.COLLECTION].update_one({"id": request_id}, {"$set": {"status": ccr.WITHDRAWN}})   # meanwhile
    row = db.injuries.find_one({"id": rid}, {"_id": 0})
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})
    manager = db.users.find_one({"id": "manager"}, {"_id": 0})

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await cc.correct(mongo[db.name], manager, "injuries", row, horse, values={"title": "Heel bruise"},
                             reason="Photo", expected_version=0, now="2026-11-23T00:00:00+00:00",
                             request=request)
            return 200
        except Exception as exc:   # noqa: BLE001
            return getattr(exc, "status_code", 500)
        finally:
            mongo.close()
    assert asyncio.run(go()) == 409
    assert db.injuries.find_one({"id": rid})["title"] == INJURY_TITLE and cc.version(db.injuries.find_one({"id": rid})) == 0


def test_declining_needs_an_explanation_and_the_owner_reads_it(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    assert _decline(client, "manager", request_id, explanation=" ").status_code == 422
    assert _decline(client, "groom_h", request_id).status_code == 404   # staff, but it isn't theirs to read
    assert _decline(client, "owner_o", request_id).status_code == 403   # they read it, and don't decide it
    assert client.post(f"/api/clinical-correction-requests/{request_id}/answer", headers=_as("manager"),
                       json={"version": 1}).status_code == 404   # a provider's answer, not the barn's
    done = _decline(client, "trainer_t", request_id)
    assert done.status_code == 200, done.text
    saved = db[ccr.COLLECTION].find_one({"id": request_id})
    assert saved["status"] == ccr.DECLINED and saved["decision"]["by_user_id"] == "trainer_t"
    assert _mine(client)[request_id]["words"] == "Not changed. The photo shows the cut was there"
    assert db.injuries.find_one({"id": rid})["title"] == INJURY_TITLE
    assert _told(db, ANSWERED, request_id) == {"owner_o"}
    assert _decline(client, "manager", request_id).status_code == 409   # answered once


def test_the_owner_withdraws_a_waiting_request_and_then_it_can_never_be_applied(client, isolated_app_database,
                                                                               switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    assert client.post(f"/api/clinical-correction-requests/{request_id}/withdraw", headers=_as("manager")).status_code == 404
    done = client.post(f"/api/clinical-correction-requests/{request_id}/withdraw", headers=_as("owner_o"))
    assert done.status_code == 200 and done.json()["request"]["words"] == ccr.WITHDRAWN_WORDS, done.text
    assert client.post(f"/api/clinical-correction-requests/{request_id}/withdraw", headers=_as("owner_o")).status_code == 409
    late = _correct(client, "manager", "injuries", rid, changes={"title": "Heel bruise"}, reason="x",
                    request_id=request_id)
    assert late.status_code == 409, late.text
    assert db.injuries.find_one({"id": rid})["title"] == INJURY_TITLE


# ---------------- The vet's finding ----------------

def test_a_vet_finding_request_is_unresolved_at_once_with_its_words_and_stays_in_my_requests(client,
                                                                                            isolated_app_database,
                                                                                            switched_on):
    db = isolated_app_database
    _seed(db)
    vet = _vet(client)
    made = _ask(client, collection="vet_records", record_id=vet, kind="finding",
                reason="Comet wasn't lame; the vet saw the wrong horse")
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    assert (request["status"], request["words"]) == (ccr.UNRESOLVED, ccr.VET_FINDING_WORDS)
    assert _told(db, ASKED, request["id"]) == set()
    assert _mine(client)[request["id"]]["words"] == ccr.VET_FINDING_WORDS
    (listed,) = _for_horse(client, "manager").json()["requests"]   # the care managers see it, with nothing to do
    assert listed["id"] == request["id"] and listed["can_decide"] is False
    assert _decline(client, "manager", request["id"]).status_code == 409
    assert _correct(client, "manager", "vet-records", vet, changes={"title": "Exam"}, reason="x", evidence_on_file=True,
                    request_id=request["id"]).status_code == 409
    assert db.vet_records.find_one({"id": vet})["title"] == "Lameness exam"


# ---------------- A provider's result ----------------

@pytest.fixture
def provider_world(client, isolated_app_database, monkeypatch):
    from test_provider_visits import plan, result, seed
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections")
    db = seed(isolated_app_database)
    visit = plan(client).json()
    assert result(client, visit["id"], visit["revision"]).status_code == 200
    return db, visit["id"]


def _pv(uid, role):
    from test_provider_visits import headers
    return headers(uid, role)


def _ask_provider(client, visit_id, version=1, uid="pv-owner-1", **over):
    return client.post("/api/horses/pv-h1/clinical-correction-requests", headers=_pv(uid, "horse_owner"),
                       json={"collection": "provider_visits", "record_id": visit_id, "result_version": version,
                             "reason": "Bella had her flu shot last month, not today", **over})


def test_a_provider_result_request_goes_to_its_provider_and_a_newer_result_alone_never_answers_it(client,
                                                                                                provider_world):
    from test_provider_visits import VET, result
    db, visit_id = provider_world
    made = _ask_provider(client, visit_id)
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    assert (request["status"], request["words"]) == (ccr.PENDING, ccr.WITH_THE_PROVIDER)
    assert _told(db, ASKED, request["id"]) == {VET}
    assert _ask_provider(client, visit_id, version=2, reason="x").status_code == 409   # not the result they read
    # The provider records a newer result: 14a's renewed review, and the request still waits for their answer.
    revision = db.provider_visits.find_one({"id": visit_id})["revision"]
    assert result(client, visit_id, revision, corrects_version=1, notes="Flu booster only").status_code == 200
    mine = client.get("/api/me/clinical-correction-requests", headers=_pv("pv-owner-1", "horse_owner")).json()
    (open_one,) = mine["requests"]
    assert open_one["status"] == ccr.PENDING and open_one["newer_result"]["version"] == 2
    day = db.provider_visits.find_one({"id": visit_id})["results"][-1]["recorded_at"][:10]
    assert open_one["words"] == f"A newer result was recorded on {day}; your request is still open."
    # Answered only by the provider linking the result that answers it.
    url = f"/api/clinical-correction-requests/{request['id']}/answer"
    assert client.post(url, headers=_pv("pv-manager", "barn_manager"), json={"version": 2}).status_code == 404
    assert client.post(url, headers=_pv(VET, "veterinarian"), json={"version": 1}).status_code == 422   # the one asked
    assert client.post(url, headers=_pv(VET, "veterinarian"), json={"version": 3}).status_code == 422   # not recorded
    done = client.post(url, headers=_pv(VET, "veterinarian"), json={"version": 2})
    assert done.status_code == 200, done.text
    saved = db[ccr.COLLECTION].find_one({"id": request["id"]})
    assert saved["status"] == ccr.APPLIED and saved["decision"]["answered_by_version"] == 2
    assert _told(db, ANSWERED, request["id"]) == {"pv-owner-1"}


def test_the_provider_declines_with_an_explanation_and_sees_only_their_own_requests(client, provider_world):
    from test_provider_visits import VET
    db, visit_id = provider_world
    request_id = _ask_provider(client, visit_id).json()["request"]["id"]
    listed = client.get("/api/horses/pv-h1/clinical-correction-requests", headers=_pv(VET, "veterinarian"))
    assert listed.status_code == 200 and [r["id"] for r in listed.json()["requests"]] == [request_id], listed.text
    url = f"/api/clinical-correction-requests/{request_id}/decline"
    assert client.post(url, headers=_pv(VET, "veterinarian"), json={"explanation": ""}).status_code == 422
    assert client.post(url, headers=_pv("pv-manager", "barn_manager"), json={"explanation": "No"}).status_code == 404
    done = client.post(url, headers=_pv(VET, "veterinarian"), json={"explanation": "My records show it was given today"})
    assert done.status_code == 200, done.text
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.DECLINED


def test_with_no_active_grant_a_provider_result_request_is_unresolved_and_a_lapsed_one_cant_be_decided(client,
                                                                                                     provider_world):
    from test_provider_visits import VET
    db, visit_id = provider_world
    request_id = _ask_provider(client, visit_id).json()["request"]["id"]
    db.horse_provider_assignments.update_many({"horse_id": "pv-h1"}, {"$set": {"status": "ended"}})
    mine = client.get("/api/me/clinical-correction-requests", headers=_pv("pv-owner-1", "horse_owner")).json()
    assert mine["requests"][0]["words"] == ccr.PROVIDER_GONE_WORDS   # 14c: shown as unresolved, not as waiting
    url = f"/api/clinical-correction-requests/{request_id}/decline"
    assert client.post(url, headers=_pv(VET, "veterinarian"), json={"explanation": "No"}).status_code == 404
    db[ccr.COLLECTION].update_one({"id": request_id}, {"$set": {"status": ccr.WITHDRAWN}})
    made = _ask_provider(client, visit_id, reason="Asking again")
    assert made.status_code == 201, made.text
    assert (made.json()["request"]["status"], made.json()["request"]["words"]) == (ccr.UNRESOLVED, ccr.PROVIDER_GONE_WORDS)


# ---------------- Evidence ----------------

def test_a_request_claims_only_the_owners_own_finished_unused_files(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    mine, unfinished, theirs, sent = (_upload(client), _upload(client, confirm=False), _upload(client, "manager"),
                                      _upload(client))
    db.message_attachments.update_one({"id": sent}, {"$set": {"message_id": "msg_1"}})
    for bad in (unfinished, theirs, sent, "nope"):
        refused = _ask(client, **_typed(rid, attachment_ids=[mine, bad]))
        assert refused.status_code == 422, refused.text
        assert db.message_attachments.find_one({"id": mine}).get("correction_request_id") is None   # released
    request_id = _asked(client, rid, attachment_ids=[mine])
    assert db.message_attachments.find_one({"id": mine})["correction_request_id"] == request_id
    other = _injury(client, title="Hock scrape")
    assert _ask(client, **_typed(other, attachment_ids=[mine])).status_code == 422   # one request's file only
    assert _mine(client)[request_id]["attachments"] == [{"id": mine, "filename": PDF["filename"],
                                                        "mime_type": PDF["mime_type"]}]


def test_a_file_a_request_holds_is_never_sent_in_a_message(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    att = _upload(client, "manager")
    db.message_attachments.update_one({"id": att}, {"$set": {"correction_request_id": "ccr_1"}})
    sent = client.post("/api/messages", headers=_as("manager"),
                       json={"subject": "Farrier", "body": "Friday", "attachment_ids": [att]})
    assert sent.status_code == 422, sent.text
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_failed_save_releases_the_files_it_claimed(client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid, att = _injury(client), _upload(client)

    async def broken(db, row, session=None):
        raise RuntimeError("store down")
    monkeypatch.setattr(ccr, "_store", broken)
    with pytest.raises(RuntimeError):
        _ask(client, **_typed(rid, attachment_ids=[att]))
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None


class _Holding(storage.LocalDevStorage):
    async def fetch(self, key):
        return b"%PDF-1.4 the owner's notes"


class _Missing(storage.LocalDevStorage):
    async def fetch(self, key):
        raise RuntimeError("NoSuchKey")


def test_evidence_is_served_privately_to_the_requests_own_people_and_every_read_is_audited(
        client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one(_person("owner_q", "horse_owner"))
    rid, att, stray = _injury(client), _upload(client), _upload(client)
    request_id = _asked(client, rid, attachment_ids=[att])
    monkeypatch.setattr(storage, "_provider", _Holding())
    url = f"/api/clinical-correction-requests/{request_id}/evidence/{att}"
    for uid in ("owner_o", "manager"):   # the requester, and someone who decides it
        read = client.get(url, headers=_as(uid))
        assert read.status_code == 200, read.text
        assert read.content == b"%PDF-1.4 the owner's notes"
        assert read.headers["cache-control"] == "no-store, private"
        assert read.headers["content-disposition"].startswith("attachment;")
        assert read.headers["content-type"].startswith("application/pdf")
    for uid, role in (("groom_h", "groom"), ("owner_q", "horse_owner")):
        assert client.get(url, headers=_headers(uid, role)).status_code == 404
    assert client.get(f"/api/clinical-correction-requests/{request_id}/evidence/{stray}",
                      headers=_as("owner_o")).status_code == 404   # not this request's
    reads = list(db.audit_log.find({"action": "clinical_correction_request.evidence.read"}))
    assert sorted(r["actor_user_id"] for r in reads) == ["manager", "owner_o"]
    monkeypatch.setattr(storage, "_provider", storage.LocalDevStorage())   # a store that can't read
    assert client.get(url, headers=_as("owner_o")).status_code == 503
    monkeypatch.setattr(storage, "_provider", _Missing())   # an object the store doesn't hold
    assert client.get(url, headers=_as("owner_o")).status_code == 503


def test_an_accepted_correction_cites_the_requests_file_as_its_evidence(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    vet, att = _vet(client), _upload(client)
    request_id = _asked(client, vet, "vet_records", attachment_ids=[att], changes={"title": "Lameness re-check"},
                        reason="The invoice says re-check")
    path = f"/api/clinical-correction-requests/{request_id}/evidence/{att}"
    done = _correct(client, "manager", "vet-records", vet, changes={"title": "Lameness re-check"},
                    reason="Matches the invoice", evidence_url=path, request_id=request_id)
    assert done.status_code == 200, done.text
    assert db.vet_records.find_one({"id": vet})["corrections"][-1]["evidence_url"] == path


# ---------------- The receipt ----------------

def test_the_receipt_stays_after_the_owner_side_stops_reading_the_horse_without_the_barns_words(
        client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one(_person("owner_q", "horse_owner"))
    rid = _injury(client)
    request_id = _asked(client, rid)
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_q"}})   # sold
    assert _decline(client, "manager", request_id).status_code == 200
    (notice,) = db.notifications.find({"event_type": ANSWERED, "user_id": "owner_o"})
    assert notice["summary"] == ccr.DECLINED_LIMITED_WORDS and "Comet" not in notice["title"]   # no more than the receipt
    receipt = _mine(client)[request_id]
    assert receipt["limited"] is True and receipt["status"] == ccr.DECLINED and receipt["reason"]
    assert receipt["words"] == ccr.DECLINED_LIMITED_WORDS and "explanation" not in receipt
    assert "horse_name" not in receipt   # a horse they can no longer open, as FF-06-R007's receipt reads
    assert _for_horse(client, "owner_o").status_code == 404


def test_a_waiting_request_whose_horse_has_moved_is_closed_with_its_own_words_when_next_read(client,
                                                                                            isolated_app_database,
                                                                                            switched_on, monkeypatch):
    """R008-A lets only the barn that entered an entry correct it, while the horse is there. After a move nobody can
    apply a request still waiting there, so the next read of it closes it and says why: the horse moved, and the entry's
    copy at the new barn can be asked about. It never reads as "the entry changed", though a move's copy moves the
    entry's version on too."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})
    db.injuries.update_one({"id": rid}, {"$set": {"correction_version": 1}})   # as a move's copy leaves the entry
    # Someone who may not read the horse's requests changes nothing by asking for them.
    assert _for_horse(client, "groom_h").status_code == 404
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.PENDING
    real = ccr.went_stale

    async def down(*args, **kwargs):
        raise RuntimeError("the store is down")
    monkeypatch.setattr(ccr, "went_stale", down)
    assert _mine(client)[request_id]["words"] == ccr.MOVED_WORDS   # not closed yet: still told why, and may withdraw
    monkeypatch.setattr(ccr, "went_stale", real)
    assert _mine(client)[request_id]["words"] == ccr.MOVED_STALE_WORDS
    saved = db[ccr.COLLECTION].find_one({"id": request_id})
    assert (saved["status"], saved["stale_because"]) == (ccr.STALE, "moved")
    (notice,) = db.notifications.find({"event_type": ANSWERED, "user_id": "owner_o"})
    assert notice["summary"] == ccr.MOVED_STALE_WORDS
    assert _decline(client, "manager", request_id).status_code == 404
    assert client.get("/api/clinical-correction-requests", headers=_as("manager")).json()["requests"] == []
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "someone_else"}})   # sold: a limited receipt
    assert _mine(client)[request_id]["words"] == ccr.STALE_WORDS                  # says nothing of the move


def test_a_member_of_staff_who_works_at_the_barn_by_a_membership_is_told_and_decides(client, isolated_app_database,
                                                                                    switched_on):
    """R008-A reads a person with the barn and role they hold where they're working (core/active_barn.py), so a trainer
    whose home is another barn decides for a horse they train here, and is told of it."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one(_person("trainer_m", "trainer", OTHER))
    db.account_memberships.insert_one({"id": "m-trainer_m", "user_id": "trainer_m", "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "trainer", "role_status": "active",
                                       "membership_status": "active"})
    db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Blitz", "status": "active", "owner_id": "owner_o",
                          "trainer_id": "trainer_m"})
    rid = _injury(client, uid="manager", horse="h3")
    request_id = _asked(client, rid, horse="h3")
    assert "trainer_m" in _told(db, ASKED, request_id)
    here = {"Authorization": _headers("trainer_m", "trainer", OTHER)["Authorization"], "X-Active-Barn": BARN}
    done = client.post(f"/api/clinical-correction-requests/{request_id}/decline", headers=here,
                       json={"explanation": "It was a cut"})
    assert done.status_code == 200, done.text


def test_a_request_answered_otherwise_than_asked_says_so(client, isolated_app_database, switched_on):
    """The reviewer decides what the entry says: their receipt never says more than happened."""
    db = isolated_app_database
    _seed(db)
    rid, other = _injury(client), _injury(client, title="Hock scrape")
    request_id = _asked(client, rid)   # asked: the title should read "Heel bruise"
    assert _correct(client, "manager", "injuries", rid, changes={"description": "Small cut, left heel"},
                    reason="Only the heel was wrong", request_id=request_id).status_code == 200
    assert _mine(client)[request_id]["words"] == ccr.CORRECTED_WORDS + ccr.NOT_AS_ASKED
    marked = _asked(client, other)
    assert _mark(client, "manager", "injuries", other, "duplicate", reason="Entered twice",
                 request_id=marked).status_code == 200
    assert _mine(client)[marked]["words"] == "Marked as a duplicate." + ccr.NOT_AS_ASKED
    assert db[ccr.COLLECTION].find_one({"id": request_id})["decision"]["as_asked"] is False


def test_a_request_saved_but_not_told_to_anyone_says_so(client, isolated_app_database, switched_on, monkeypatch):
    """14b: saving, notifying and deciding are separate. A request whose notice wasn't sent still stands, and says so."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)

    async def down(*args, **kwargs):
        raise RuntimeError("notices down")
    monkeypatch.setattr(ccr, "_tell", down)
    made = _ask(client, **_typed(rid))
    assert made.status_code == 201, made.text
    assert made.json()["request"]["words"] == ccr.WAITING_FOR_THE_BARN + ccr.NOT_TOLD
    saved = db[ccr.COLLECTION].find_one({"id": made.json()["request"]["id"]})
    assert saved["status"] == ccr.PENDING and saved["notification"]["reason"] == "delivery_failed"


def test_a_former_owners_receipt_never_shows_what_the_horses_records_showed_since(client, provider_world):
    from test_provider_visits import result
    db, visit_id = provider_world
    request_id = _ask_provider(client, visit_id).json()["request"]["id"]
    revision = db.provider_visits.find_one({"id": visit_id})["revision"]
    assert result(client, visit_id, revision, corrects_version=1, notes="Flu booster only").status_code == 200
    db.horses.update_one({"id": "pv-h1"}, {"$set": {"owner_id": "pv-owner-2"}})   # sold
    (receipt,) = client.get("/api/me/clinical-correction-requests", headers=_pv("pv-owner-1", "horse_owner")).json()["requests"]
    assert receipt["id"] == request_id and receipt["limited"] is True
    assert "newer_result" not in receipt and receipt["words"] == ccr.WITH_THE_PROVIDER


def test_a_number_no_answer_can_hold_is_refused_before_anything_is_saved(client, isolated_app_database, switched_on):
    """JSON parses Infinity and NaN, and no response can carry them: such a request would break every read with it."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    for bad in ("Infinity", "NaN", "-Infinity", "1" + "0" * 400):
        body = ('{"collection": "vet_records", "record_id": "%s", "kind": "typed_wrong", "changes": {"cost": %s}, '
                '"reason": "The invoice says otherwise"}' % (rid, bad))
        refused = client.post("/api/horses/h1/clinical-correction-requests", content=body,
                              headers={**_as("owner_o"), "Content-Type": "application/json"})
        assert refused.status_code == 422, refused.text
    assert db[ccr.COLLECTION].count_documents({}) == 0
    assert _ask(client, **_typed(rid, "vet_records", changes={"cost": 130.5})).status_code == 201


def test_a_request_whose_send_never_kept_its_state_reads_as_not_told_once_it_has_had_time(client, isolated_app_database,
                                                                                         switched_on):
    db = isolated_app_database
    _seed(db)
    request_id = _asked(client, _injury(client))
    db[ccr.COLLECTION].update_one({"id": request_id}, {"$unset": {"notification": ""}})
    assert _mine(client)[request_id]["words"] == ccr.WAITING_FOR_THE_BARN   # still within the send's time
    db[ccr.COLLECTION].update_one({"id": request_id}, {"$set": {"created_at": "2026-11-01T00:00:00+00:00"}})
    assert _mine(client)[request_id]["words"] == ccr.WAITING_FOR_THE_BARN + ccr.NOT_TOLD



# ---------------- CodeRabbit on #1702 ----------------

def _run(coro_fn, db):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await coro_fn(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def test_the_same_operation_sent_twice_at_once_answers_the_saved_request_not_a_conflict(client, isolated_app_database,
                                                                                       switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    first = _ask(client, **_typed(rid, operation_id="ask-0000-0009"))
    assert first.status_code == 201, first.text
    real, calls = ccr._replayed, []

    async def missed_once(*args, **kwargs):   # the second send read before the first was stored
        calls.append(1)
        return None if len(calls) == 1 else await real(*args, **kwargs)
    monkeypatch.setattr(ccr, "_replayed", missed_once)
    again = _ask(client, **_typed(rid, operation_id="ask-0000-0009"))
    assert again.status_code == 200 and again.json()["request"]["id"] == first.json()["request"]["id"], again.text
    other = _ask(client, **_typed(rid, operation_id="ask-0000-0010"))   # another operation: still one at a time
    assert other.status_code == 409, other.text


def test_a_claim_that_fails_after_it_changed_files_releases_them(client, isolated_app_database, switched_on,
                                                                 monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid, att = _injury(client), _upload(client)
    real = ccr._claim

    async def claimed_then_lost(db_, user, request_id, ids, session=None):
        await real(db_, user, request_id, ids, session=session)
        raise RuntimeError("the read back failed")
    monkeypatch.setattr(ccr, "_claim", claimed_then_lost)
    with pytest.raises(RuntimeError):
        _ask(client, **_typed(rid, attachment_ids=[att]))
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None
    assert db[ccr.COLLECTION].count_documents({}) == 0


def test_a_save_whose_answer_was_lost_keeps_its_files_when_the_request_was_stored(client, isolated_app_database,
                                                                                  switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid, att = _injury(client), _upload(client)
    real = ccr._transact

    async def committed_then_its_answer_was_lost(db_, apply):
        await real(db_, apply)
        raise RuntimeError("the commit's answer was lost")
    monkeypatch.setattr(ccr, "_transact", committed_then_its_answer_was_lost)
    made = _ask(client, **_typed(rid, attachment_ids=[att]))
    assert made.status_code == 201, made.text
    request_id = made.json()["request"]["id"]
    assert db.message_attachments.find_one({"id": att})["correction_request_id"] == request_id

    async def never_committed(db_, apply):
        raise RuntimeError("the transaction failed")
    monkeypatch.setattr(ccr, "_transact", never_committed)
    other, spare = _injury(client, title="Hock scrape"), _upload(client)
    with pytest.raises(RuntimeError):
        _ask(client, **_typed(other, attachment_ids=[spare]))
    assert db.message_attachments.find_one({"id": spare}).get("correction_request_id") is None
    assert db[ccr.COLLECTION].count_documents({}) == 1


def test_a_request_saved_while_a_correction_committed_goes_stale_at_once(client, isolated_app_database, switched_on,
                                                                          monkeypatch):
    """14a: the correction's own stale scan ran before this request was stored, so the ask reads the entry again."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    real = ccr._store

    async def corrected_meanwhile(db_, row, session=None):
        await db_.injuries.update_one({"id": rid}, {"$set": {"correction_version": 1, "title": "Heel graze"}})
        await real(db_, row, session=session)
    monkeypatch.setattr(ccr, "_store", corrected_meanwhile)
    made = _ask(client, **_typed(rid))
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    assert (request["status"], request["words"]) == (ccr.STALE, ccr.STALE_WORDS)
    assert _told(db, ASKED, request["id"]) == set() and _told(db, ANSWERED, request["id"]) == {"owner_o"}


def test_a_notice_that_fails_for_one_person_still_counts_those_told(client, isolated_app_database, switched_on,
                                                                     monkeypatch):
    from core import in_app_notices
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    real = in_app_notices.update_one

    async def fails_for_the_manager(db_, filter, update, **kwargs):
        if filter.get("id", "").endswith(":manager"):
            raise RuntimeError("one insert failed")
        return await real(db_, filter, update, **kwargs)
    monkeypatch.setattr(in_app_notices, "update_one", fails_for_the_manager)
    request_id = _asked(client, rid)
    assert _told(db, ASKED, request_id) == {"groom_g", "barn_owner", "trainer_t"}
    assert db[ccr.COLLECTION].find_one({"id": request_id})["notification"]["state"] == ccr.NOTIFIED


def test_a_notice_state_that_cant_be_kept_never_fails_what_was_saved():
    class _Down:
        def __getitem__(self, name):
            return self

        async def update_one(self, *args, **kwargs):
            raise RuntimeError("the store is down")
    asyncio.run(ccr._keep(_Down(), {"id": "ccr_x"}, "notification", {"state": ccr.NOTIFIED}))   # no error


def test_a_former_owners_receipt_and_notice_of_a_providers_answer_carry_no_later_date(client, provider_world):
    from test_provider_visits import VET, result
    db, visit_id = provider_world
    request_id = _ask_provider(client, visit_id).json()["request"]["id"]
    revision = db.provider_visits.find_one({"id": visit_id})["revision"]
    assert result(client, visit_id, revision, corrects_version=1, notes="Flu booster only").status_code == 200
    db.horses.update_one({"id": "pv-h1"}, {"$set": {"owner_id": "pv-owner-2"}})   # sold
    done = client.post(f"/api/clinical-correction-requests/{request_id}/answer", headers=_pv(VET, "veterinarian"),
                       json={"version": 2})
    assert done.status_code == 200, done.text
    (receipt,) = client.get("/api/me/clinical-correction-requests", headers=_pv("pv-owner-1", "horse_owner")).json()["requests"]
    assert receipt["words"] == ccr.CORRECTED_WORDS
    (notice,) = db.notifications.find({"event_type": ANSWERED, "user_id": "pv-owner-1"})
    assert notice["summary"] == ccr.CORRECTED_WORDS


def test_a_waiting_request_whose_reviewers_were_all_removed_reads_as_unresolved_to_its_owner(client,
                                                                                             isolated_app_database,
                                                                                             switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    assert _mine(client)[request_id]["words"] == ccr.WAITING_FOR_THE_BARN
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": [
        "groom_g", "manager", "barn_owner", "trainer_t"]}})
    assert _mine(client)[request_id]["words"] == ccr.NO_REVIEWER


def test_my_requests_keeps_every_open_request_and_pages_through_every_older_receipt(client, isolated_app_database,
                                                                                    switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.setattr(ccr, "RECEIPT_LIMIT", 3)
    open_id = _asked(client, _injury(client))
    db[ccr.COLLECTION].update_one({"id": open_id}, {"$set": {"created_at": "2020-01-01T00:00:00+00:00"}})   # oldest
    vet = _vet(client)
    unresolved = _ask(client, collection="vet_records", record_id=vet, kind="finding", reason="Wrong horse seen").json()
    kept = unresolved["request"]["id"]
    db[ccr.COLLECTION].update_one({"id": kept}, {"$set": {"created_at": "2020-01-02T00:00:00+00:00"}})
    base = db[ccr.COLLECTION].find_one({"id": open_id}, {"_id": 0})
    closed = [f"ccr_closed_{n}" for n in range(5)]
    db[ccr.COLLECTION].insert_many([{**base, "id": rid, "status": ccr.WITHDRAWN, "operation_id": None,
                                     "created_at": f"2026-11-0{n + 1}T00:00:00+00:00"} for n, rid in enumerate(closed)])

    def page(before=None):
        answer = client.get("/api/me/clinical-correction-requests", headers=_as("owner_o"),
                            params={"before": before} if before else None)
        assert answer.status_code == 200, answer.text
        return answer.json()
    first = page()
    ids = [r["id"] for r in first["requests"]]
    # Every waiting request, however old, and the newest three of the rest; an unresolved one goes with the rest.
    assert sorted(ids) == sorted([open_id, *closed[2:]]) and first["truncated"] is True and first["next"]
    second = page(first["next"])
    assert [r["id"] for r in second["requests"]] == [closed[1], closed[0], kept] and second["truncated"] is False
    assert second["next"] is None
    assert client.get("/api/me/clinical-correction-requests", headers=_as("owner_o"),
                      params={"before": "not a cursor"}).status_code == 422


def test_a_request_that_stopped_waiting_between_the_two_reads_is_listed_once():
    waiting = [{"id": "a", "status": ccr.PENDING, "created_at": "2026-11-02"}, {"id": "b", "status": ccr.PENDING,
                                                                               "created_at": "2026-11-01"}]
    rest = [{"id": "a", "status": ccr.WITHDRAWN, "created_at": "2026-11-02"}]   # withdrawn before the second read
    rows, following = ccr._page(waiting, rest)
    assert [(r["id"], r["status"]) for r in rows] == [("a", ccr.WITHDRAWN), ("b", ccr.PENDING)] and following is None


def test_a_change_never_makes_a_request_asked_of_a_newer_version_stale(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    db[ccr.COLLECTION].update_one({"id": request_id}, {"$set": {"record_version": 2}})   # asked of version 2
    entry = {**db.injuries.find_one({"id": rid}, {"_id": 0}), "correction_version": 1}   # a slower change, at 1
    _run(lambda mdb: ccr.after_change(mdb, "injuries", entry, answered=None, now="2026-11-23T00:00:00+00:00"), db)
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.PENDING
    entry["correction_version"] = 3
    _run(lambda mdb: ccr.after_change(mdb, "injuries", entry, answered=None, now="2026-11-23T00:00:00+00:00"), db)
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.STALE


def test_a_waiting_request_holds_a_merge_of_its_horse_after_the_horse_moved(client, isolated_app_database,
                                                                            switched_on):
    from core import horse_merge_preview
    db = isolated_app_database
    _seed(db)
    _asked(client, _injury(client))   # kept under the barn that entered it
    db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": OTHER}})
    source = db.horses.find_one({"id": "h1"}, {"_id": 0})
    target = {"id": "h_kept", "barn_id": OTHER, "owner_id": "owner_o"}
    refused = _run(lambda mdb: horse_merge_preview.refusals(mdb, target=target, source=source), db)
    assert "open_clinical_correction_requests" in {r["code"] for r in refused}


def test_a_correction_that_committed_is_answered_as_saved_even_if_its_follow_up_fails(client, isolated_app_database,
                                                                                      switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)

    waiting = _asked(client, rid)   # a request the follow-up should have made stale

    async def down(*args, **kwargs):
        raise RuntimeError("the follow-up failed")
    monkeypatch.setattr(ccr, "after_change", down)
    done = _correct(client, "manager", "injuries", rid, changes={"description": "Small cut, left heel"}, reason="Photo")
    assert done.status_code == 200, done.text
    assert cc.version(db.injuries.find_one({"id": rid})) == 1
    assert db[ccr.COLLECTION].find_one({"id": waiting})["status"] == ccr.PENDING   # missed
    # The recovery: the next read of it makes it stale and tells its owner, who may then ask again.
    assert _mine(client)[waiting]["words"] == ccr.STALE_WORDS
    assert db[ccr.COLLECTION].find_one({"id": waiting})["status"] == ccr.STALE
    assert _told(db, ANSWERED, waiting) == {"owner_o"}
    assert _ask(client, **_typed(rid, reason="Still a bruise")).status_code == 201


def test_staff_reading_the_barns_list_recover_a_missed_request_too_and_a_failed_recovery_reads_as_changed(
        client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    request_id = _asked(client, rid)
    db.injuries.update_one({"id": rid}, {"$set": {"correction_version": 1}})   # moved on, and nothing staled it
    real = ccr.went_stale

    async def down(*args, **kwargs):
        raise RuntimeError("the store is down")
    monkeypatch.setattr(ccr, "went_stale", down)
    assert _mine(client)[request_id]["words"] == ccr.CHANGED_SINCE_WORDS   # still told why, though not recovered
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.PENDING
    monkeypatch.setattr(ccr, "went_stale", real)
    # Staff who may not read this request change nothing by reading the barn's list or the horse's.
    assert client.get("/api/clinical-correction-requests", headers=_as("groom_h")).json()["requests"] == []
    assert _for_horse(client, "groom_h").json()["requests"] == []
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.PENDING
    assert client.get("/api/clinical-correction-requests", headers=_as("manager")).json()["requests"] == []
    assert db[ccr.COLLECTION].find_one({"id": request_id})["status"] == ccr.STALE


def test_a_marking_that_committed_is_answered_as_saved_even_if_its_replacement_cant_be_read(
        client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    duplicate, kept = _injury(client), _injury(client, title="Heel cut, left fore")

    async def down(*args, **kwargs):
        raise RuntimeError("the read failed")
    monkeypatch.setattr(ccr, "_replacement", down)
    done = _mark(client, "manager", "injuries", duplicate, "duplicate", reason="Entered twice", replaced_by=kept)
    assert done.status_code == 200, done.text
    assert db.injuries.find_one({"id": duplicate})["correction_state"] == cc.DUPLICATE


def test_marking_with_a_replacement_makes_requests_on_the_replacement_stale_too(client, isolated_app_database,
                                                                                 switched_on):
    db = isolated_app_database
    _seed(db)
    duplicate, kept = _injury(client), _injury(client, title="Heel cut, left fore")
    on_kept = _asked(client, kept)
    done = _mark(client, "manager", "injuries", duplicate, "duplicate", reason="Entered twice", replaced_by=kept)
    assert done.status_code == 200, done.text
    assert db[ccr.COLLECTION].find_one({"id": on_kept})["status"] == ccr.STALE


def test_with_the_switch_off_even_a_body_that_isnt_json_is_a_404(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    bad = {**_as("owner_o"), "Content-Type": "application/json"}
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")
    for path in ("/api/horses/h1/clinical-correction-requests", "/api/clinical-correction-requests/x/decline",
                 "/api/clinical-correction-requests/x/answer"):
        assert client.post(path, content="{not json", headers=bad).status_code == 404, path
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections")
    assert client.post("/api/horses/h1/clinical-correction-requests", content="{not json", headers=bad).status_code == 422
    assert client.post("/api/horses/h1/clinical-correction-requests", content="[1]", headers=bad).status_code == 422



def test_asking_again_what_nobody_here_can_review_is_the_request_already_kept(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    vet = _vet(client)
    first = _ask(client, collection="vet_records", record_id=vet, kind="finding", reason="Wrong horse seen")
    again = _ask(client, collection="vet_records", record_id=vet, kind="finding", reason="Still the wrong horse")
    assert (first.status_code, again.status_code) == (201, 200), again.text
    assert again.json()["request"]["id"] == first.json()["request"]["id"]
    assert db[ccr.COLLECTION].count_documents({}) == 1
    typed = _ask(client, **_typed(vet, "vet_records", changes={"title": "Exam"}))   # another question: its own request
    assert typed.status_code == 201, typed.text


def test_an_ask_answered_meanwhile_reads_as_answered_not_stale(client, isolated_app_database, switched_on, monkeypatch):
    """A reviewer quicker than the ask's own recheck: the answer stands, and the ask says so."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    real = ccr._transact

    def declined_meanwhile(and_the_entry_changed):
        async def run(db_, apply):
            await real(db_, apply)
            await db_[ccr.COLLECTION].update_one({"record_id": rid, "status": ccr.PENDING}, {"$set": {
                "status": ccr.DECLINED, "decision": {"explanation": "It was a cut", "at": "2026-11-23T00:00:00+00:00"}}})
            if and_the_entry_changed:
                await db_.injuries.update_one({"id": rid}, {"$set": {"correction_version": 1}})
        return run
    monkeypatch.setattr(ccr, "_transact", declined_meanwhile(False))
    made = _ask(client, **_typed(rid))   # declined at once, the entry as it was
    assert made.status_code == 201, made.text
    assert made.json()["request"]["status"] == ccr.DECLINED
    assert _told(db, ASKED, made.json()["request"]["id"]) == set()   # nobody is asked to review a closed request
    assert "notification" not in db[ccr.COLLECTION].find_one({"id": made.json()["request"]["id"]})   # nor recorded as tried
    monkeypatch.setattr(ccr, "_transact", declined_meanwhile(True))
    made = _ask(client, **_typed(rid, reason="Asking again"))   # declined, and the entry moved on too
    assert made.status_code == 201, made.text
    assert made.json()["request"]["status"] == ccr.DECLINED



def test_asking_another_question_of_an_entry_nobody_can_review_is_its_own_request(client, isolated_app_database,
                                                                                  switched_on):
    db = isolated_app_database
    _seed(db)
    rid = _injury(client, uid="manager")
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["manager", "barn_owner", "trainer_t"]}})
    first = _ask(client, **_typed(rid, changes={"title": "Heel bruise"}))
    other = _ask(client, **_typed(rid, changes={"title": "Heel graze"}))
    marking = _ask(client, **_typed(rid, kind="marking", state="duplicate", changes=None))
    same = _ask(client, **_typed(rid, changes={"title": "Heel bruise"}, reason="Asking again"))
    assert (first.status_code, other.status_code, marking.status_code, same.status_code) == (201, 201, 201, 200)
    assert same.json()["request"]["id"] == first.json()["request"]["id"]
    assert db[ccr.COLLECTION].count_documents({"status": ccr.UNRESOLVED}) == 3



def test_two_sends_of_one_operation_at_once_with_the_same_file_are_one_request(client, isolated_app_database,
                                                                              switched_on):
    """The first send has claimed the file and not yet stored its request when the second arrives. The claim and the
    request commit together, so the second meets the first's transaction, and is answered with the request it saved."""
    db = isolated_app_database
    _seed(db)
    rid, att = _injury(client), _upload(client)
    owner = db.users.find_one({"id": "owner_o"}, {"_id": 0})
    body = _typed(rid, attachment_ids=[att], operation_id="ask-0000-0042")

    async def both(mdb):
        real, real_claim, gate, held, claims = ccr._store, ccr._claim, asyncio.Event(), [], []

        async def held_once(db_, row, session=None):
            if not held:
                held.append(row["id"])
                await gate.wait()   # the first send: its file claimed, its request not stored yet
            await real(db_, row, session=session)

        async def counted(db_, user, request_id, ids, session=None):
            claims.append(request_id)   # each send has its own request id; a retried transaction claims again
            return await real_claim(db_, user, request_id, ids, session=session)

        def the_second_met_a_write_conflict():
            """The second send's claim ran more than once: its transaction was retried, which only a write conflict
            with the first send's uncommitted claim causes."""
            return any(claims.count(r) >= 2 for r in set(claims) if r != held[0])
        ccr._store, ccr._claim = held_once, counted
        one = two = None
        try:
            one = asyncio.ensure_future(ccr.ask(mdb, owner, "h1", dict(body), now="2026-11-23T00:00:00+00:00"))
            for _ in range(1000):   # until the first send holds its claim: at most ten seconds, never forever
                if held or one.done():
                    break
                await asyncio.sleep(0.01)
            if one.done():
                one.result()   # the first send ended early: its own error is the failure to report
            assert held, "the first send never reached its store"
            two = asyncio.ensure_future(ccr.ask(mdb, owner, "h1", dict(body), now="2026-11-23T00:00:00+00:00"))
            for _ in range(1000):   # until the second send's claim has met the first's uncommitted one and been retried
                if the_second_met_a_write_conflict() or two.done():
                    break
                await asyncio.sleep(0.01)
            assert the_second_met_a_write_conflict(), "the second send never met the first send's claim"
            assert not one.done(), "the first send finished before the second met its claim"
            gate.set()
            return await asyncio.wait_for(asyncio.gather(one, two), timeout=60)
        finally:
            gate.set()
            ccr._store, ccr._claim = real, real_claim
            for task in (one, two):
                if task is not None and not task.done():
                    task.cancel()
    (first, made_first), (second, made_second) = _run(both, db)
    assert first["id"] == second["id"] and (made_first, made_second) == (True, False)
    assert db[ccr.COLLECTION].count_documents({}) == 1
    assert db.message_attachments.find_one({"id": att})["correction_request_id"] == first["id"]



def test_a_saved_request_that_cant_be_read_back_is_answered_as_saved_and_sending_it_again_tells_the_reviewers(
        client, isolated_app_database, switched_on, monkeypatch):
    """The request committed, then the read of it failed. The ask still answers as saved, and tells nobody on a status
    nobody verified. The same operation sent again is the saved request, and its reviewers are told then."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)

    async def down(db_, row):
        raise RuntimeError("the read failed")
    monkeypatch.setattr(ccr, "_changed_while_saving", down)
    made = _ask(client, **_typed(rid, operation_id="ask-0000-0077"))
    assert made.status_code == 201, made.text
    request_id = made.json()["request"]["id"]
    assert _told(db, ASKED, request_id) == set()
    assert "notification" not in db[ccr.COLLECTION].find_one({"id": request_id})
    monkeypatch.undo()
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    # Meanwhile the owner removed the groom who recorded it: whoever may review it is read when they are told.
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["groom_g"]}})
    again = _ask(client, **_typed(rid, operation_id="ask-0000-0077"))
    assert again.status_code == 200 and again.json()["request"]["id"] == request_id, again.text
    assert _told(db, ASKED, request_id) == {"manager", "barn_owner", "trainer_t"}
    assert db[ccr.COLLECTION].find_one({"id": request_id})["notification"]["state"] == ccr.NOTIFIED


def test_a_reviewer_who_lost_the_horse_while_the_request_was_being_saved_is_not_told(client, isolated_app_database,
                                                                                    switched_on, monkeypatch):
    """CodeRabbit on #1702. Who reviews a request is read just before they are told, on the first send as on a resend,
    not taken from before it was saved: someone the owner side removed between the two is not told (FD-27)."""
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    save = ccr._save

    async def removed_once_it_was_saved(mdb, user, row, attachment_ids):
        await save(mdb, user, row, attachment_ids)
        await mdb.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
    monkeypatch.setattr(ccr, "_save", removed_once_it_was_saved)
    request_id = _asked(client, rid)
    stored = db[ccr.COLLECTION].find_one({"id": request_id})
    assert "manager" in stored["decider_user_ids"]                     # chosen before the save
    assert _told(db, ASKED, request_id) == {"groom_g", "barn_owner", "trainer_t"}   # and not told after it
    assert stored["notification"]["state"] == ccr.NOTIFIED
    assert _for_horse(client, "manager").status_code == 404           # as the request's own reads refuse them


def test_a_provider_whose_grant_ended_while_the_request_was_being_saved_is_not_told(client, provider_world,
                                                                                   monkeypatch):
    from test_provider_visits import VET
    db, visit_id = provider_world
    save = ccr._save

    async def ended_once_it_was_saved(mdb, user, row, attachment_ids):
        await save(mdb, user, row, attachment_ids)
        await mdb.horse_provider_assignments.update_many({"horse_id": "pv-h1"}, {"$set": {"status": "ended"}})
    monkeypatch.setattr(ccr, "_save", ended_once_it_was_saved)
    made = _ask_provider(client, visit_id)
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    stored = db[ccr.COLLECTION].find_one({"id": request["id"]})
    assert stored["decider_user_ids"] == [VET]   # chosen before the save
    assert _told(db, ASKED, request["id"]) == set()
    assert (stored["notification"]["state"], stored["notification"]["reason"]) == (ccr.NOT_NOTIFIED, "no_decider")
    assert request["words"] == ccr.PROVIDER_GONE_WORDS   # and the owner reads why, at once


def test_a_request_whose_reviewers_cant_be_read_is_still_saved_and_says_nobody_was_told(client, isolated_app_database,
                                                                                         switched_on, monkeypatch):
    """Who to tell is read after the request is saved, so a failure to read them never fails it: it stands, waiting,
    kept as not told, and its receipt says so."""
    db = isolated_app_database
    _seed(db)

    async def down(*args, **kwargs):
        raise RuntimeError("the reviewers can't be read")
    monkeypatch.setattr(ccr, "_reviewers_now", down)
    made = _ask(client, **_typed(_injury(client)))
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    stored = db[ccr.COLLECTION].find_one({"id": request["id"]})
    assert stored["status"] == ccr.PENDING and _told(db, ASKED, request["id"]) == set()
    assert (stored["notification"]["state"], stored["notification"]["reason"]) == (ccr.NOT_NOTIFIED, "delivery_failed")
    assert request["words"] == ccr.WAITING_FOR_THE_BARN + ccr.NOT_TOLD


def test_a_replacements_request_is_never_closed_at_a_time_before_it_was_asked(client, isolated_app_database,
                                                                              switched_on):
    """The replacement is read when the follow-up runs, so its stale scan is timed then, not at the marking's time."""
    db = isolated_app_database
    _seed(db)
    duplicate, kept = _injury(client), _injury(client, title="Heel cut, left fore")
    on_kept = _asked(client, kept)
    db.injuries.update_one({"id": kept}, {"$set": {"correction_version": 1}})
    marked = {**db.injuries.find_one({"id": duplicate}, {"_id": 0}), "replaced_by": kept}
    _run(lambda mdb: ccr.follow_up(mdb, "injuries", marked, answered=None, now="2020-01-01T00:00:00+00:00"), db)
    closed = db[ccr.COLLECTION].find_one({"id": on_kept})
    assert closed["status"] == ccr.STALE and closed["updated_at"] >= closed["created_at"]



def test_a_request_declined_just_before_its_reviewers_are_told_tells_nobody_and_reads_as_declined(
        client, isolated_app_database, switched_on, monkeypatch):
    """The decision lands after the saved request was read back as waiting and before any notice is written. Each
    notice is written only while the request still waits, so nobody is told it was asked, and the answer is the
    request as stored."""
    from core import hlc_notices
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    real = hlc_notices.routed

    async def declined_just_before_they_are_told(db_, **kwargs):
        await db_[ccr.COLLECTION].update_one({"record_id": rid, "status": ccr.PENDING}, {"$set": {
            "status": ccr.DECLINED, "decision": {"explanation": "It was a cut", "at": "2026-11-23T00:00:00+00:00"}}})
        return await real(db_, **kwargs)
    monkeypatch.setattr(hlc_notices, "routed", declined_just_before_they_are_told)
    made = _ask(client, **_typed(rid))
    assert made.status_code == 201, made.text
    assert made.json()["request"]["status"] == ccr.DECLINED
    assert _told(db, ASKED, made.json()["request"]["id"]) == set()


def _in_a_database_of_its_own(db, scenario):
    """Runs ``scenario(mdb)`` in a database no other test opens, holding a copy of the documents in the test's own
    (not its indexes, nor a collection with no rows), and drops it when the scenario ends. So a commit whose result is
    unknown, or that is still in flight then, can only ever land in a database of that name, never in the shared one a
    later test reads (CodeRabbit on #1702)."""
    import uuid
    name = f"{db.name}_own_{uuid.uuid4().hex[:10]}"

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await scenario(mongo[name])
        finally:
            mongo.close()
    try:
        for collection in db.list_collection_names():
            rows = [] if collection.startswith("system.") else list(db[collection].find({}))
            if rows:
                db.client[name][collection].insert_many(rows)
        return asyncio.run(go())
    finally:
        db.client.drop_database(name)


def test_a_commit_that_lands_after_its_answer_was_lost_and_the_request_was_not_found_keeps_its_files(
        client, isolated_app_database, switched_on, monkeypatch):
    """The commit's answer is lost and the request isn't there yet when it is looked for, so the ask fails. The commit
    then lands. The claim and the request are one transaction, so the late request has its file, and sending the same
    operation again is that request. Asked through the core, in a database of its own: the late commit is awaited to
    its end, in line, and whatever became of it stays out of every other test's data."""
    db = isolated_app_database
    _seed(db)
    rid, att = _injury(client), _upload(client)
    body = _typed(rid, attachment_ids=[att], operation_id="ask-0000-0099")
    real = ccr._transact

    async def scenario(mdb):
        owner = await mdb.users.find_one({"id": "owner_o"}, {"_id": 0})
        held = []

        async def its_answer_is_lost(db_, apply):
            held.append((db_, apply))   # nothing has been committed
            raise RuntimeError("the commit's answer was lost")
        monkeypatch.setattr(ccr, "_transact", its_answer_is_lost)
        try:
            with pytest.raises(RuntimeError, match="answer was lost"):
                await ccr.ask(mdb, owner, "h1", dict(body), now=ASKED_AT)
        finally:
            monkeypatch.setattr(ccr, "_transact", real)
        assert await mdb[ccr.COLLECTION].count_documents({}) == 0   # not there when it was looked for
        assert (await mdb.message_attachments.find_one({"id": att})).get("correction_request_id") is None
        await real(*held[0])   # the commit lands now
        (stored,) = await mdb[ccr.COLLECTION].find({}).to_list(5)
        assert (await mdb.message_attachments.find_one({"id": att}))["correction_request_id"] == stored["id"]
        assert await mdb.notifications.count_documents({"event_type": ASKED}) == 0   # nobody has been told yet
        again, created = await ccr.ask(mdb, owner, "h1", dict(body), now=ASKED_AT)
        assert not created and again["id"] == stored["id"]
        told = await mdb.notifications.find({"event_type": ASKED, "event_id": f"clinical_request:{stored['id']}"}).to_list(20)
        assert {n["user_id"] for n in told} == {"groom_g", "manager", "barn_owner", "trainer_t"}   # told on the resend
    _in_a_database_of_its_own(db, scenario)
    assert db[ccr.COLLECTION].count_documents({}) == 0   # and no request or file claim of it in the shared database
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None



# ---------------- A merge of the horse (the lead, 24 Nov 2026) ----------------

MOVING = "clinical_corrections,historical_attribution,merge_moves_records"
HELD = {"code": "open_clinical_correction_requests",
        "message": "This profile has a correction request waiting for a decision. Keep that profile instead, or end it "
                   "first."}
HELD_WHILE_OFF = {"code": "open_clinical_correction_requests",
                  "message": "This profile has a correction request waiting for a decision. Keep that profile instead: "
                             "correction requests are switched off here, so it can't be decided or withdrawn until "
                             "they're back on."}


def _merge(client, uid="manager", keep="h2", away="h1", moving=True):
    """Dasher is kept and Comet merged away, through the merge's own routes."""
    body = {"source_horse_id": away, "reason": "Entered twice"}
    if moving:
        seen = client.get(f"/api/horses/{keep}/merge-preview?source_horse_id={away}", headers=_as(uid))
        assert seen.status_code == 200, seen.text
        body["preview_version"] = seen.json()["version"]
    return client.post(f"/api/horses/{keep}/merge", headers=_as(uid), json=body)


def _finish(client, merged, uid="manager", keep="h2"):
    run = merged.json()["run"]
    for _ in range(20):
        if run["state"] != "running":
            break
        run = client.post(f"/api/horses/{keep}/merge-runs/{run['id']}/continue", headers=_as(uid)).json()
    assert run["state"] == "completed", run


async def _the_owner_asks(mdb, rid):
    """The owner's ask, made on the app's own loop from inside another call (a merge, at a chosen point)."""
    owner = await mdb.users.find_one({"id": "owner_o"}, {"_id": 0})
    request, created = await ccr.ask(mdb, owner, "h1", _typed(rid), now=ASKED_AT)
    assert created
    return request["id"]


def _withdraw(client, request_id, uid="owner_o"):
    return client.post(f"/api/clinical-correction-requests/{request_id}/withdraw", headers=_as(uid))


def test_a_request_saved_after_a_merges_hold_was_read_refuses_the_merge_in_its_own_transaction(
        client, isolated_app_database, monkeypatch):
    """The hold is read before the merge's transaction, so the transaction reads it again: a request saved in between
    refuses the merge with the hold's own words, and is still where it was asked, to be decided there."""
    from core import horse_identity_requests as identity
    monkeypatch.setenv(hlc_features.ENV_VAR, MOVING)
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    real, saved = identity.ensure_serial, []

    async def a_request_first(mdb, horse_id):
        if not saved:   # once: the merge's own call, after its hold was read and before its transaction begins
            saved.append(None)
            saved[0] = await _the_owner_asks(mdb, rid)
        return await real(mdb, horse_id)
    monkeypatch.setattr(identity, "ensure_serial", a_request_first)
    merged = _merge(client)
    assert merged.status_code == 409, merged.text
    assert merged.json()["detail"] == {"code": "horse_merge_refused", "message": HELD["message"], "refused": [HELD]}
    assert db.horses.find_one({"id": "h1"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0 and db.injuries.find_one({"id": rid})["horse_id"] == "h1"
    assert db[ccr.COLLECTION].find_one({"id": saved[0]})["status"] == ccr.PENDING
    assert _decline(client, "manager", saved[0]).status_code == 200   # decided where it was asked


def test_a_request_that_commits_while_a_merge_is_in_its_transaction_refuses_the_merge(
        client, isolated_app_database, monkeypatch):
    """A request's save writes the horse's serial, as the merge does. One that commits after the merge's transaction
    began makes the merge start again, and it then reads the request and is refused: the two never commit past each
    other."""
    from core import horse_identity_requests as identity
    monkeypatch.setenv(hlc_features.ENV_VAR, MOVING)
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    real, saved, bumps = identity.bump_serial, [], []

    async def a_request_commits_first(mdb, horse_id, session):
        bumps.append(horse_id)
        if not saved:   # once: inside the merge's transaction, before it writes the serial
            saved.append(None)
            saved[0] = await _the_owner_asks(mdb, rid)
        return await real(mdb, horse_id, session)
    monkeypatch.setattr(identity, "bump_serial", a_request_commits_first)
    merged = _merge(client)
    assert merged.status_code == 409, merged.text
    assert merged.json()["detail"] == {"code": "horse_merge_refused", "message": HELD["message"], "refused": [HELD]}
    assert bumps == ["h1", "h1", "h1"]   # the merge's, the request's, and the merge's again once it had started over
    assert db.horses.find_one({"id": "h1"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0 and db.injuries.find_one({"id": rid})["horse_id"] == "h1"
    assert db[ccr.COLLECTION].find_one({"id": saved[0]})["status"] == ccr.PENDING


def test_a_request_asked_on_a_merged_away_profile_is_closed_with_its_own_words_once_its_entry_has_moved(
        client, isolated_app_database, monkeypatch):
    """The fallback (CodeRabbit on #1702). A merge moves a clinical entry to the profile that is kept, and nothing else.
    A request asked once the merge had committed, before its run moved the entry, names the merged-away profile, so it
    can never be applied as asked: reading it, or trying to apply it, closes it and says to ask again on the kept
    profile."""
    from core import horse_merge_run
    monkeypatch.setenv(hlc_features.ENV_VAR, MOVING)
    db = isolated_app_database
    _seed(db)
    read, applied = _injury(client), _injury(client, title="Hock scrape")
    advance, asked = horse_merge_run.advance, {}

    async def asked_before_the_records_move(mdb, run_id):
        if not asked:   # once: the merge has committed, and its run has moved nothing yet
            asked.update(read=await _the_owner_asks(mdb, read), apply=await _the_owner_asks(mdb, applied))
        return await advance(mdb, run_id)
    monkeypatch.setattr(horse_merge_run, "advance", asked_before_the_records_move)
    merged = _merge(client)
    assert merged.status_code == 200, merged.text
    _finish(client, merged)
    assert {db.injuries.find_one({"id": rid})["horse_id"] for rid in (read, applied)} == {"h2"}   # the run moved them
    on_read, on_apply = asked["read"], asked["apply"]
    real = ccr.went_stale

    async def down(*args, **kwargs):
        raise RuntimeError("the store is down")
    monkeypatch.setattr(ccr, "went_stale", down)
    assert _mine(client)[on_read]["words"] == ccr.MERGED_WORDS   # not closed yet: still told why, and may withdraw
    monkeypatch.setattr(ccr, "went_stale", real)
    late = _correct(client, "manager", "injuries", applied, changes={"title": "Hock graze"}, reason="x",
                    request_id=on_apply)
    assert late.status_code == 409 and late.json()["detail"] == ccr.MERGED_FOR_THE_DECIDER, late.text   # not "changed"
    assert db.injuries.find_one({"id": applied})["title"] == "Hock scrape"
    mine = _mine(client)
    assert mine[on_read]["words"] == mine[on_apply]["words"] == ccr.MERGED_STALE_WORDS
    for request_id in (on_read, on_apply):
        saved = db[ccr.COLLECTION].find_one({"id": request_id})
        assert (saved["status"], saved["stale_because"]) == (ccr.STALE, "merged")
        assert _told(db, ANSWERED, request_id) == {"owner_o"}   # the owner is told of each, with the same words
    assert {n["summary"] for n in db.notifications.find({"event_type": ANSWERED, "user_id": "owner_o"})} == {
        ccr.MERGED_STALE_WORDS}


@pytest.mark.parametrize("answer", ["correction", "marking"])
def test_an_entry_a_merge_moves_after_its_request_was_checked_is_never_written_or_answered(
        client, isolated_app_database, monkeypatch, answer):
    """CodeRabbit on #1702. A reviewer's request is checked against the profile it was asked on, and then written. A
    merge's run that moves the entry in between changes neither its id, its barn nor its version, so the write names
    the request's horse too: the entry is left as it was, the request is not answered, and it closes as merged when
    next read."""
    from core import horse_merge_run
    monkeypatch.setenv(hlc_features.ENV_VAR, MOVING)
    db = isolated_app_database
    _seed(db)
    rid = _injury(client)
    advance, check, asked = horse_merge_run.advance, ccr.to_apply, []

    async def asked_and_nothing_moved_yet(mdb, run_id):
        asked.append(await _the_owner_asks(mdb, rid))   # the merge has committed; its run has not worked yet
        return await mdb[horse_merge_run.COLLECTION].find_one({"id": run_id}, {"_id": 0})
    monkeypatch.setattr(horse_merge_run, "advance", asked_and_nothing_moved_yet)
    merged = _merge(client)
    assert merged.status_code == 200, merged.text
    assert db.injuries.find_one({"id": rid})["horse_id"] == "h1"
    monkeypatch.setattr(horse_merge_run, "advance", advance)

    async def the_run_moves_it_once_it_was_checked(mdb, *args, **kwargs):
        row = await check(mdb, *args, **kwargs)   # still on the profile it was asked on: the check passes
        for _ in range(20):
            if (await mdb.injuries.find_one({"id": rid}, {"_id": 0, "horse_id": 1}))["horse_id"] == "h2":
                break
            await advance(mdb, merged.json()["id"])
        return row
    monkeypatch.setattr(ccr, "to_apply", the_run_moves_it_once_it_was_checked)
    late = (_correct(client, "manager", "injuries", rid, changes={"title": "Heel bruise"}, reason="x",
                     request_id=asked[0]) if answer == "correction" else
            _mark(client, "manager", "injuries", rid, "entered_in_error", reason="x", request_id=asked[0]))
    assert late.status_code == 409 and late.json()["detail"] == cc.CHANGED, late.text
    entry = db.injuries.find_one({"id": rid})
    assert (entry["horse_id"], entry["title"], cc.version(entry)) == ("h2", INJURY_TITLE, 0)   # moved, and not written
    assert not entry.get("correction_state") and not entry.get("corrections")
    assert db[ccr.COLLECTION].find_one({"id": asked[0]})["status"] == ccr.PENDING                # and not answered
    monkeypatch.setattr(ccr, "to_apply", check)
    assert _mine(client)[asked[0]]["words"] == ccr.MERGED_STALE_WORDS                              # closed when read


def test_with_records_not_moving_a_request_on_a_merged_away_profile_is_still_read_decided_and_withdrawn(
        client, isolated_app_database, switched_on):
    """With HLC_FEATURES lacking merge_moves_records (the default) a merge moves no record and reads no hold. The entry
    stays on the merged-away profile, at its barn, and so does its request, with nothing about it changed: the owner
    and the barn's staff still read it, staff still accept or decline it, and the owner can still withdraw it."""
    db = isolated_app_database
    _seed(db)
    entries = {"accepted": _injury(client), "declined": _injury(client, title="Hock scrape"), "withdrawn": _vet(client)}
    requests = {"accepted": _asked(client, entries["accepted"]), "declined": _asked(client, entries["declined"]),
                "withdrawn": _asked(client, entries["withdrawn"], "vet_records")}
    merged = _merge(client, moving=False)
    assert merged.status_code == 200, merged.text
    assert db.horses.find_one({"id": "h1"})["lifecycle_state"] == "merged"
    assert {db.injuries.find_one({"id": entries[k]})["horse_id"] for k in ("accepted", "declined")} == {"h1"}
    assert db.vet_records.find_one({"id": entries["withdrawn"]})["horse_id"] == "h1"

    listed = client.get("/api/clinical-correction-requests", headers=_as("manager"))
    assert listed.status_code == 200, listed.text
    assert {r["id"] for r in listed.json()["requests"] if r["can_decide"]} == set(requests.values())
    mine = _mine(client)
    assert {mine[r]["words"] for r in requests.values()} == {ccr.WAITING_FOR_THE_BARN}
    on_the_profile = _for_horse(client, "owner_o")
    assert on_the_profile.status_code == 200, on_the_profile.text
    assert {r["id"] for r in on_the_profile.json()["requests"]} == set(requests.values())

    accepted = _correct(client, "manager", "injuries", entries["accepted"], changes={"title": "Heel bruise"},
                        reason="The owner is right", request_id=requests["accepted"])
    assert accepted.status_code == 200, accepted.text
    assert db.injuries.find_one({"id": entries["accepted"]})["title"] == "Heel bruise"
    assert _decline(client, "manager", requests["declined"]).status_code == 200
    assert _withdraw(client, requests["withdrawn"]).status_code == 200
    assert {k: db[ccr.COLLECTION].find_one({"id": v})["status"] for k, v in requests.items()} == {
        "accepted": ccr.APPLIED, "declined": ccr.DECLINED, "withdrawn": ccr.WITHDRAWN}


@pytest.mark.parametrize("features", ["merge_moves_records", ""], ids=["records-moving", "records-not-moving"])
def test_with_the_switch_never_on_a_merge_is_held_by_nothing_from_this_change(client, isolated_app_database,
                                                                              monkeypatch, features):
    monkeypatch.setenv(hlc_features.ENV_VAR, features)
    db = isolated_app_database
    _seed(db)
    db.drop_collection(ccr.COLLECTION)   # never on: the store was never made (an ask makes it again, with its indexes)
    rid = _injury(client)
    merged = _merge(client, moving=bool(features))
    assert merged.status_code == 200, merged.text
    assert db.horses.find_one({"id": "h1"})["lifecycle_state"] == "merged"
    assert db[ccr.COLLECTION].count_documents({}) == 0
    if features:
        _finish(client, merged)
    assert db.injuries.find_one({"id": rid})["horse_id"] == ("h2" if features else "h1")


def test_a_waiting_request_still_holds_a_merge_with_the_switch_turned_off_and_never_says_to_end_it(
        client, isolated_app_database, monkeypatch):
    """Turned off with a request waiting, the hold stays in full (the lead, 24 Nov 2026): nobody can decide or withdraw
    it then, so the refusal says so, not to end it first. The ways on are to keep the other profile, or to turn the
    switch back on."""
    monkeypatch.setenv(hlc_features.ENV_VAR, MOVING)
    db = isolated_app_database
    _seed(db)
    request_id = _asked(client, _injury(client))
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    merged = _merge(client)
    assert merged.status_code == 409, merged.text
    assert merged.json()["detail"] == {"code": "horse_merge_refused", "message": HELD_WHILE_OFF["message"],
                                       "refused": [HELD_WHILE_OFF]}
    assert db.horses.find_one({"id": "h1"}).get("lifecycle_state") != "merged"
    assert _decline(client, "manager", request_id).status_code == 404 and _withdraw(client, request_id).status_code == 404
    monkeypatch.setenv(hlc_features.ENV_VAR, MOVING)   # back on: it is withdrawn, and then the merge goes through
    assert _withdraw(client, request_id).status_code == 200
    assert _merge(client).status_code == 200
