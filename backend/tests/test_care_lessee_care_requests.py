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

def test_the_switch_starts_off_and_the_right_cannot_be_given_while_it_is(monkeypatch):
    monkeypatch.delenv(lease_terms.CARE_REQUESTS_ENV, raising=False)
    assert lease_terms.care_requests_offered({}) is False
    with pytest.raises(lease_terms.TermsError, match="not offered"):
        lease_terms.clean(_terms(care_requests=True))
    assert "care_requests" not in lease_terms.clean(_terms(care_requests=False))["rights"]  # stored as before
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


def test_riding_answers_are_unchanged_by_the_new_use(on):
    db = _leased(_db(), v2=False)
    ride = asyncio.run(lease_terms.permits(db, horse_id="horse-2", person_user_id=LESSEE["id"], use="ride"))
    assert ride == {"restricted": False, "allowed": True}  # no lease here carries terms: nothing limits riding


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


def test_a_lessee_may_ask_for_a_service(on):
    r = _post(_leased(_db()), LESSEE, category="service", details="Clip before the show.",
              service={"catalog_item_id": "svc-clip"})
    assert r.status_code == 200, r.text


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
