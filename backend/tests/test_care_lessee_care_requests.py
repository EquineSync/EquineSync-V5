"""Founder C70, 8 Nov 2026 ("yes"): a lessee with care rights may send care requests.

The right is the lease's own (core.lease_terms ``rights.care_requests``, chosen by the owner and signed by the lessee;
HLC, 8 Nov: the record-only ``permitted_uses`` tick does not decide it). A lessee whose lease in effect grants it may
send a care change or a service, never a visibility change; the owner is told of each (the standing notice). Behind
CARE_LESSEE_CARE_REQUESTS_ENABLED, off. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest

from core import care_owner_requests as cor
from core import lease_terms
from core import leasee_grants as grants

from .test_care_owner_requests import URL, _client, _db, _post
from .test_community_help import MANAGER, OWNER, _capture_audit, _user

LESSEE = _user("lessee-1", "horse_owner", full_name="Lee Lessee")  # an adult who leases Bella


def _terms(care_requests=None):
    rights = {"riding": {"mode": "unlimited"}}
    if care_requests is not None:
        rights["care_requests"] = care_requests
    return {"rights": rights}


def _leased(db, *, v2=True, care_requests=True, status=grants.STATUS_ACTIVE, ends_at=None, permitted_uses=None):
    horse = next(h for h in db.horses.rows if h["id"] == "horse-2")
    horse[grants.HORSE_FIELD] = [LESSEE["id"]]
    if not any(u["id"] == LESSEE["id"] for u in db.users.rows):
        db.users.rows.append(dict(LESSEE))
    row = {"id": "lease-1", "horse_id": "horse-2", "barn_id": "barn-1", "grant_type": grants.GRANT_TYPE,
           "grantee_user_id": LESSEE["id"], "status": status, "ends_at": ends_at}
    if v2:
        row["lease_terms_v2"] = {"rights": {"riding": {"mode": "unlimited"}, "care_requests": care_requests}}
    if permitted_uses is not None:
        row["lease_terms"] = {"permitted_uses": permitted_uses}
    db.seed(grants.COLLECTION, [row])
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    monkeypatch.setenv(lease_terms.CARE_REQUESTS_ENV, "1")
    _capture_audit(monkeypatch)


def _care_change(db, user=LESSEE, **extra):
    return _post(db, user, category="care_change", details="Please add a fly sheet in the afternoons.", **extra)


# ---------------- the lease right ----------------

def test_the_switch_starts_off_and_the_right_is_an_unknown_term_while_it_is(monkeypatch):
    monkeypatch.delenv(lease_terms.CARE_REQUESTS_ENV, raising=False)
    assert lease_terms.care_requests_offered() is False
    for value in (True, False, "yes"):   # refused exactly as before the term existed
        with pytest.raises(lease_terms.TermsError, match="^Unknown rights terms: care_requests$"):
            lease_terms.clean(_terms(care_requests=value))
    assert "care_requests" not in lease_terms.clean(_terms())["rights"]


def test_while_on_the_owner_chooses_it_per_lease_and_it_defaults_to_not_granted(monkeypatch):
    monkeypatch.setenv(lease_terms.CARE_REQUESTS_ENV, "1")
    assert lease_terms.clean(_terms(care_requests=True))["rights"]["care_requests"] is True
    assert lease_terms.clean(_terms())["rights"]["care_requests"] is False
    with pytest.raises(lease_terms.TermsError):
        lease_terms.clean(_terms(care_requests="yes"))


def _permits(db, person=LESSEE["id"]):
    return asyncio.run(lease_terms.permits(db, horse_id="horse-2", person_user_id=person, use="care_request"))


def test_permits_grants_care_requests_only_where_a_lease_in_effect_says_so(on):
    assert _permits(_leased(_db()))["allowed"] is True
    assert _permits(_leased(_db(), care_requests=False))["reason"] == "care_requests_not_granted"
    # A lease made before these terms limits nothing for riding, but grants no care requests (HLC, 8 Nov).
    no_terms = _permits(_leased(_db(), v2=False, permitted_uses=["care_decisions"]))
    assert no_terms["allowed"] is False and no_terms["reason"] == "care_requests_not_granted"
    assert _permits(_db())["allowed"] is False  # no lease at all
    assert _permits(_leased(_db()), person=OWNER["id"])["reason"] == "not_the_lessee"
    for lapsed in ({"status": grants.STATUS_REVOKED}, {"ends_at": "2026-01-01T00:00:00+00:00"}):
        assert _permits(_leased(_db(), **lapsed))["allowed"] is False, lapsed


def test_riding_answers_are_unchanged_by_the_new_use(on, monkeypatch):
    db = _leased(_db(), v2=False)
    ride = asyncio.run(lease_terms.permits(db, horse_id="horse-2", person_user_id=LESSEE["id"], use="ride"))
    assert ride == {"restricted": False, "allowed": True}  # no lease here carries terms: nothing limits riding
    granted = _leased(_db())
    answers = {}
    for flag in ("1", ""):
        monkeypatch.setenv(lease_terms.CARE_REQUESTS_ENV, flag)
        answers[flag] = {use: asyncio.run(lease_terms.permits(granted, horse_id="horse-2", person_user_id=LESSEE["id"],
                                                              use=use)) for use in ("ride", "lesson", "compete", "visit")}
    assert answers["1"] == answers[""]  # the right changes no other use
    assert answers["1"]["ride"]["allowed"] is True and answers["1"]["lesson"]["allowed"] is False


def test_the_lease_editor_is_offered_the_right_only_while_on(monkeypatch):
    from routes.leasee_grants import _terms_context
    monkeypatch.delenv(lease_terms.CARE_REQUESTS_ENV, raising=False)
    assert "care_requests" not in _terms_context()["lease_terms_v2_options"]
    monkeypatch.setenv(lease_terms.CARE_REQUESTS_ENV, "1")
    assert _terms_context()["lease_terms_v2_options"]["care_requests"] is True


# ---------------- typed care requests ----------------

def test_a_lessee_whose_lease_grants_it_sends_a_care_change_and_the_owner_is_told(on):
    db = _leased(_db())
    r = _care_change(db)
    assert r.status_code == 200, r.text
    row = db[cor.COLLECTION].rows[0]
    assert row["requested_as"] == "lessee" and row["requested_by"]["user_id"] == LESSEE["id"]
    told = {n["user_id"]: n for n in db.notifications.rows}
    assert told[OWNER["id"]]["title"] == "Care request about Bella"
    assert "who leases Bella" in told[OWNER["id"]]["summary"] and "fly sheet" not in told[OWNER["id"]]["summary"]
    assert told[LESSEE["id"]]["title"] == "Care request sent"  # the lessee's own receipt
    assert MANAGER["id"] in told  # and barn management, as for any request
    assert len(db.notifications.rows) == len(told)  # one notice per person


def test_a_rider_role_lessees_receipt_opens_their_leased_horse_on_the_rider_dashboard(on):
    # The owner horse page admits a rider only for a horse they own or guard; the rider dashboard lists each leased horse.
    # An adult rider: rider sign-up records the age (a rider with none is of unknown age, and stopped as a minor).
    db = _leased(_db())
    next(u for u in db.users.rows if u["id"] == LESSEE["id"]).update(role="rider", minor_status="adult")
    r = _care_change(db, user={**LESSEE, "role": "rider", "minor_status": "adult"})
    assert r.status_code == 200, r.text
    told = {n["user_id"]: n for n in db.notifications.rows}
    assert told[LESSEE["id"]]["link"] == "/dashboard/rider#leased-horse-horse-2"
    assert told[OWNER["id"]]["link"] == "/owner/horses/horse-2"   # the owner it is relayed to: unchanged
    assert told[MANAGER["id"]]["link"] == "/horses/horse-2"       # the barn: unchanged


def test_a_lessee_with_an_owner_role_keeps_the_owner_horse_page(on):
    db = _leased(_db())   # LESSEE holds horse_owner, which the owner horse page admits for an active lessee
    assert _care_change(db).status_code == 200
    told = {n["user_id"]: n for n in db.notifications.rows}
    assert told[LESSEE["id"]]["link"] == "/owner/horses/horse-2"


def test_a_rider_who_owns_the_horse_asks_as_its_owner_and_keeps_the_owner_horse_page(on):
    # The owner horse page admits a rider for a horse they own in their own right; only a lessee's link moves.
    db = _db()
    next(u for u in db.users.rows if u["id"] == OWNER["id"]).update(role="rider", minor_status="adult")
    r = _post(db, {**OWNER, "role": "rider", "minor_status": "adult"}, category="care_change", details="Half ration please.")
    assert r.status_code == 200, r.text
    assert db[cor.COLLECTION].rows[0].get("requested_as") != "lessee"   # only a lessee's request is marked
    told = {n["user_id"]: n for n in db.notifications.rows}
    assert told[OWNER["id"]]["link"] == "/owner/horses/horse-2"


def test_a_lessee_may_ask_for_a_service(on):
    r = _post(_leased(_db()), LESSEE, category="service", details="Clip before the show.",
              service={"catalog_item_id": "svc-clip"})
    assert r.status_code == 200, r.text


def test_the_services_read_says_a_lessee_asks_as_one(on):
    db = _leased(_db())
    r = _client(db, LESSEE).get("/api/horses/horse-2/care-requests/services")
    assert r.status_code == 200 and r.json()["asking_as"] == "lessee"
    assert [i["catalog_item_id"] for i in r.json()["items"]] == ["svc-clip"]


def test_a_lessee_never_asks_to_change_who_sees_the_horse(on):
    db = _leased(_db())
    r = _post(db, LESSEE, category="visibility", details="Hide the horse from the other boarders.",
              visibility={"what": "Everything", "with_whom": "No other boarders"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "care_request_owner_only"
    assert db[cor.COLLECTION].rows == [] and db.notifications.rows == []


@pytest.mark.parametrize("lease", [{"care_requests": False}, {"v2": False}, {"v2": False, "permitted_uses": ["care_decisions"]},
                                   {"status": grants.STATUS_REVOKED}, {"ends_at": "2026-01-01T00:00:00+00:00"}])
def test_a_lessee_whose_lease_does_not_grant_it_is_refused(on, lease):
    db = _leased(_db(), **lease)
    r = _care_change(db)
    assert r.status_code == 403 and "lessee whose lease grants care requests" in r.text
    assert db[cor.COLLECTION].rows == []


def test_while_off_a_lessee_with_the_right_is_refused_as_before(on, monkeypatch):
    db = _leased(_db())
    monkeypatch.delenv(lease_terms.CARE_REQUESTS_ENV)
    r = _care_change(db)
    assert r.status_code == 403 and r.json()["detail"] == "Only the horse's owner or guardian can make this request"


def test_the_owners_own_request_is_unchanged(on):
    db = _leased(_db())
    assert _care_change(db, OWNER).status_code == 200
    row = db[cor.COLLECTION].rows[0]
    assert "requested_as" not in row
    assert not any(n["title"] == "Care request about Bella" for n in db.notifications.rows)


def test_the_lessee_sees_and_withdraws_only_their_own_and_the_owner_is_told(on):
    db = _leased(_db())
    _care_change(db, OWNER, request_id="req-owner-1")
    rid = _care_change(db).json()["request"]["id"]
    mine = _client(db, LESSEE).get(URL)
    assert mine.status_code == 200 and [r["id"] for r in mine.json()["items"]] == [rid]
    db.notifications.rows.clear()
    out = _client(db, LESSEE).post(f"{URL}/{rid}/withdraw")
    assert out.status_code == 200, out.text
    told = {n["user_id"]: n["title"] for n in db.notifications.rows}
    assert told[OWNER["id"]] == "Care request withdrawn for Bella"


def test_when_the_lease_stops_granting_it_the_lessee_loses_the_list_and_their_receipts(on):
    db = _leased(_db())
    rid = _care_change(db).json()["request"]["id"]
    db[grants.COLLECTION].rows[0]["status"] = grants.STATUS_REVOKED
    assert _client(db, LESSEE).get(URL).status_code == 404
    assert _client(db, LESSEE).post(f"{URL}/{rid}/withdraw").status_code == 404
    db.notifications.rows.clear()
    cancelled = _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "The lease ended."})
    assert cancelled.status_code == 200, cancelled.text
    told = {n["user_id"] for n in db.notifications.rows}
    assert LESSEE["id"] not in told and OWNER["id"] in told  # the owner is still told; the former lessee is not


# ---------------- review findings ----------------

def test_a_lessee_the_owner_removed_has_no_standing_and_is_not_told(on):
    db = _leased(_db())
    rid = _care_change(db).json()["request"]["id"]
    next(h for h in db.horses.rows if h["id"] == "horse-2")["removed_custodian_user_ids"] = [LESSEE["id"]]
    db.notifications.rows.clear()
    assert _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "PRIVATE barn reason"}).status_code == 200
    assert LESSEE["id"] not in {n["user_id"] for n in db.notifications.rows}
    assert _care_change(db, request_id="req-000002").status_code == 404


def test_the_barn_sees_a_lessees_request_as_one(on, monkeypatch):
    audits = []

    async def record(**kwargs):
        audits.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)
    db = _leased(_db())
    _care_change(db)
    rows = _client(db, MANAGER).get(URL).json()["items"]
    assert rows[0]["requested_as"] == "lessee"
    told = {n["user_id"]: n for n in db.notifications.rows}
    assert told[MANAGER["id"]]["summary"] == "Lee Lessee, who leases Bella, asked for a care change."
    assert audits[0]["metadata"]["requested_as"] == "lessee"
    _care_change(db, OWNER, request_id="req-owner-1")
    owners = {r["id"]: r for r in _client(db, OWNER).get(URL).json()["items"]}
    assert sum("requested_as" not in r for r in owners.values()) == 1  # the owner's own carries none


def test_the_owner_reads_what_the_lessee_asked_and_the_barn_cannot_write_to_the_lessee_yet(on):
    db = _leased(_db())
    rid = _care_change(db).json()["request"]["id"]
    owner_sees = _client(db, OWNER).get(URL).json()["items"]
    assert [r["id"] for r in owner_sees] == [rid] and "fly sheet" in owner_sees[0]["details"]
    assert _client(db, OWNER).post(f"{URL}/{rid}/withdraw").status_code in (403, 404)  # reading is not acting
    held = _client(db, MANAGER).get(f"{URL}/{rid}/messages/draft")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "lessee_request_messages_held"
    mine = _client(db, LESSEE).post(f"{URL}/{rid}/messages", json={"request_id": "msg-000001", "body": "hi",
                                                                   "selected_recipient_ids": [],
                                                                   "recipient_context_version": "v"})
    assert mine.status_code == 409 and "can write to you" not in mine.text  # never a promise the barn cannot keep


def test_the_owner_is_told_of_a_cancel_and_an_end_review_while_the_lease_stands(on):
    db = _leased(_db())
    rid = _care_change(db).json()["request"]["id"]
    db.notifications.rows.clear()
    assert _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "PRIVATE barn reason"}).status_code == 200
    told = {n["user_id"]: n for n in db.notifications.rows}
    assert told[OWNER["id"]]["title"] == "Care request cancelled for Bella" and "PRIVATE" not in told[OWNER["id"]]["summary"]
    assert told[LESSEE["id"]]["title"] == "The barn cancelled your care request"


def test_a_minor_owners_verified_guardian_is_told_in_their_place(on, monkeypatch):
    async def routed(db, *, barn_id, user_ids, exclude=()):
        assert list(user_ids) == [OWNER["id"]]
        return [("guardian-1", True)]
    monkeypatch.setattr("core.hlc_notices.routed", routed)
    db = _leased(_db())
    db.users.rows.append({"id": "guardian-1", "role": "parent", "barn_id": "barn-1", "full_name": "Gwen"})
    _care_change(db)
    told = {n["user_id"] for n in db.notifications.rows}
    assert "guardian-1" in told and OWNER["id"] not in told


def test_a_guardians_lease_does_not_make_its_minor_a_sender_nor_another_horses_lease_or_barn(on, monkeypatch):
    db = _leased(_db())

    async def covering(db_, **kwargs):   # as if minor-1's verified guardian held this lease (C80)
        return list(kwargs["leases"])
    monkeypatch.setattr(lease_terms, "covering_guardian_leases", covering)
    assert _permits(db, person="minor-1")["reason"] == "not_the_lessee"
    db[grants.COLLECTION].rows[0]["horse_id"] = "horse-1"   # the lease is on another horse
    assert _permits(db)["allowed"] is False
    moved = _leased(_db())
    moved[grants.COLLECTION].rows[0]["barn_id"] = "barn-old"  # a lease left at a barn the horse moved from
    assert _permits(moved)["allowed"] is False


def test_turning_the_switch_off_closes_the_lessees_list_and_receipts(on, monkeypatch):
    db = _leased(_db())
    rid = _care_change(db).json()["request"]["id"]
    monkeypatch.delenv(lease_terms.CARE_REQUESTS_ENV)
    assert _client(db, LESSEE).get(URL).status_code == 404
    assert _client(db, LESSEE).post(f"{URL}/{rid}/withdraw").status_code == 404
    db.notifications.rows.clear()
    assert _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "Closed."}).status_code == 200
    assert LESSEE["id"] not in {n["user_id"] for n in db.notifications.rows}  # no receipt once the right is gone


def _owned_through_record(db):
    horse = next(h for h in db.horses.rows if h["id"] == "horse-2")
    horse["owner_id"] = "own-rec-1"
    db.seed("owners", [{"id": "own-rec-1", "barn_id": "barn-1", "user_id": OWNER["id"], "account_user_id": "payer-1"}])
    db.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Pay Er"})
    return db


def test_only_the_people_told_read_what_the_lessee_asked(on):
    db = _owned_through_record(_leased(_db()))
    rid = _care_change(db).json()["request"]["id"]
    assert db[cor.COLLECTION].rows[0]["relayed_to"] == [OWNER["id"]]  # the record's own person, never its payer
    assert [r["id"] for r in _client(db, OWNER).get(URL).json()["items"]] == [rid]
    payer = _client(db, {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1"}).get(URL)
    assert payer.status_code in (200, 404) and "fly sheet" not in payer.text
    assert "payer-1" not in {n["user_id"] for n in db.notifications.rows}


def test_a_later_owner_neither_reads_nor_is_told_and_a_former_owner_is_no_longer_told(on):
    db = _leased(_db())
    rid = _care_change(db).json()["request"]["id"]
    db.users.rows.append({"id": "owner-new", "role": "horse_owner", "barn_id": "barn-1", "full_name": "New Owner"})
    next(h for h in db.horses.rows if h["id"] == "horse-2")["owner_id"] = "owner-new"
    newcomer = {"id": "owner-new", "role": "horse_owner", "barn_id": "barn-1"}
    assert _client(db, newcomer).get(URL).json()["items"] == []
    db.notifications.rows.clear()
    assert _client(db, MANAGER).post(f"{URL}/{rid}/cancel", json={"reason": "Closed."}).status_code == 200
    told = {n["user_id"] for n in db.notifications.rows}
    assert "owner-new" not in told and OWNER["id"] not in told


def test_a_minor_owner_told_only_through_their_guardian_does_not_read_it_either(on, monkeypatch):
    async def routed(db, *, barn_id, user_ids, exclude=()):
        return [("guardian-1", True)]   # the minor owner is replaced by their guardian
    monkeypatch.setattr("core.hlc_notices.routed", routed)
    db = _leased(_db())
    db.users.rows.append({"id": "guardian-1", "role": "parent", "barn_id": "barn-1", "full_name": "Gwen"})
    _care_change(db)
    assert db[cor.COLLECTION].rows[0]["relayed_to"] == ["guardian-1"]
    assert _client(db, OWNER).get(URL).json()["items"] == []  # owner-1 stands in for the minor here


def test_a_request_nobody_on_the_owner_side_can_be_told_of_is_not_made(on, monkeypatch):
    async def nobody(db, *, barn_id, user_ids, exclude=()):
        return []   # e.g. an owner record with no account, or a minor owner whose guardians no longer stand
    monkeypatch.setattr("core.hlc_notices.routed", nobody)
    db = _leased(_db())
    r = _care_change(db)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_request_owner_unreachable"
    assert db[cor.COLLECTION].rows == [] and db.notifications.rows == []
    assert _client(db, LESSEE).get(f"{URL}/receipts/req-000001").json()["state"] == "unknown"
