"""FF-07-R002 slice B1: each lease's own rights and requirements, and the read other features ask (founder, 3 Nov).

- The owner (or whoever may revoke the lease) sets the lease's rights and requirements while it awaits its agreement;
  they are validated field by field and fixed once the agreement is signed (the lessee's acceptance).
- Only the owner agrees that a show organizer receives their contact; without it, competing needs owner approval.
- ``permits`` answers a lessee from their own rights, and anyone else who would ride from the lease's own list
  (the lease decides who else may ride). A horse with no such lease in effect is not restricted.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_leasee_grants as fd08t  # noqa: E402
from core import hlc_features, lease_terms  # noqa: E402
from test_ff07_r002_lease_activation import _signed_copy, storage  # noqa: E402,F401

_quiet_audit = fd08t._quiet_audit
OWNER, MANAGER, LESSEE, TRAINER, RIDER = fd08t.OWNER, fd08t.MANAGER, fd08t.LESSEE, fd08t.TRAINER, fd08t.RIDER

LEASE_A = {"rights": {"riding": {"mode": "per_week", "rides_per_week": 2}, "lessons": True,
                      "other_riders": {"owner": True, "barn_trainer": True}},
           "requirements": {"costs": {"categories": ["board", "care"]},
                            "training_minimum": {"level": "half", "trainer_confirms": True},
                            "ride_notice_hours": 24, "custom": [{"label": "Helmet", "text": "Always"}]}}


@pytest.fixture(autouse=True)
def agreement_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.LEASE_AGREEMENT_ACTIVATION)


def _put(db, by, gid, terms, **extra):
    return fd08t._client(db, by).put(f"/api/horses/h-bella/leasee-grants/{gid}/lease-terms", json={"terms": terms, **extra})


def _approve(db, by, gid, version):
    return fd08t._client(db, by).post(f"/api/horses/h-bella/leasee-grants/{gid}/lease-terms/approve",
                                      json={"expected_version": version})


def _permits(db, person, use):
    return asyncio.run(lease_terms.permits(db, horse_id="h-bella", person_user_id=person, use=use))


def test_terms_are_validated_and_full_care_means_every_cost():
    full = lease_terms.clean({"requirements": {"costs": {"full_care": True}}, "rights": {"riding": {"mode": "unlimited"}}})
    assert full["requirements"]["costs"]["categories"] == ["board", "care", "training"]
    for bad, field in (({"rights": {"riding": {"mode": "per_week"}}}, "rides_per_week"),
                       ({"requirements": {"ride_notice_hours": 0}}, "ride_notice_hours"),
                       ({"requirements": {"costs": {"categories": ["hay"]}}}, "categories"),
                       ({"requirements": {"custom": [{"text": "no label"}]}}, "label"),
                       ({"rights": {"lessons": "yes"}}, "lessons"),
                       ({"rights": {"other_riders": {"barn_trainers": True}}}, "Unknown"),
                       ({"requirements": {"training_minimum": {"trainer_confirms": True}}}, "level"),
                       ({"surprise": 1}, "Unknown")):
        with pytest.raises(lease_terms.TermsError, match=field):
            lease_terms.clean(bad)


def test_terms_are_set_while_the_lease_awaits_its_agreement_and_fixed_once_signed(storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    first = _put(db, OWNER, gid, LEASE_A, expected_version=0)
    assert first.status_code == 200, first.text
    grant = first.json()["grant"]
    assert grant["lease_terms_v2_version"] == 1 and grant["lease_terms_v2"]["rights"]["lessons"] is True
    assert _put(db, OWNER, gid, LEASE_A, expected_version=0).status_code == 409       # stale editor
    assert _put(db, LESSEE, gid, LEASE_A).status_code == 403
    assert _put(db, OWNER, gid, {"rights": {"riding": {"mode": "fly"}}}).status_code == 422
    started = _signed_copy(db, MANAGER, gid).json()["grant"]
    assert started["status"] == "active" and started["agreement"]["lease_terms_v2_version"] == 1
    assert _put(db, OWNER, gid, LEASE_A).status_code == 409                           # fixed once signed
    mine = fd08t._client(db, LESSEE).get("/api/me/leasee-grants").json()["items"][0]
    assert mine["lease_terms_v2"]["requirements"]["ride_notice_hours"] == 24
    assert "recorded_by_user_id" not in mine["lease_terms_v2"]


def test_only_the_owner_agrees_to_share_their_contact_with_show_organizers(storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    terms = {"rights": {"compete_and_haul": True, "riding": {"mode": "unlimited"}}}
    assert _put(db, MANAGER, gid, terms, agree_show_disclosure=True).status_code == 403
    assert _put(db, MANAGER, gid, terms).status_code == 200
    _approve(db, OWNER, gid, 1)
    _signed_copy(db, MANAGER, gid)
    assert _permits(db, "lessee-1", "compete") == {"restricted": True, "role": "lessee", "allowed": False,
                                                   "reason": "owner_disclosure_missing", "lease_id": gid}
    db2 = fd08t._db()
    gid2 = fd08t._grant(db2, OWNER, user_id="lessee-1").json()["grant"]["id"]
    agreed = _put(db2, OWNER, gid2, terms, agree_show_disclosure=True)
    assert agreed.json()["grant"]["show_disclosure"]["version"] == lease_terms.DISCLOSURE_VERSION
    assert "show organizer receives the owner's name" in agreed.json()["disclosure_wording"]
    _signed_copy(db2, MANAGER, gid2)
    assert asyncio.run(lease_terms.permits(db2, horse_id="h-bella", person_user_id="lessee-1", use="compete"))["allowed"]


def test_permits_answers_the_lessee_from_their_rights_and_others_from_the_lease(storage):
    db = fd08t._db()
    assert _permits(db, "lessee-1", "ride") == {"restricted": False, "allowed": True}   # no lease in effect
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    _put(db, OWNER, gid, LEASE_A)
    assert _permits(db, "rider-1", "lesson")["restricted"] is False                  # awaiting: not in effect yet
    _signed_copy(db, MANAGER, gid)
    ride = _permits(db, "lessee-1", "ride")
    assert ride["allowed"] is True and ride["rides_per_week"] == 2
    assert _permits(db, "lessee-1", "lesson")["allowed"] is True
    assert _permits(db, "lessee-1", "compete")["reason"] == "owner_approval_needed"
    assert _permits(db, "lessee-1", "visit")["allowed"] is False
    assert _permits(db, "owner-1", "ride")["allowed"] is True                         # the lease lets the owner ride
    assert _permits(db, "trainer-1", "training_ride")["allowed"] is True             # and the barn's trainer
    student = _permits(db, "rider-1", "lesson")
    assert student["allowed"] is False and student["reason"] == "rider_not_allowed_by_lease"
    assert _permits(db, "rider-1", "compete")["reason"] == "not_the_lessee"


def test_a_trainers_draft_waits_for_the_owners_approval_before_the_agreement_goes_out(storage):
    """Founder (3 Nov): trainers broker leases and send suggested requirements to the owner for approval."""
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    draft = _put(db, MANAGER, gid, LEASE_A).json()["grant"]
    assert draft["lease_terms_v2_owner_approved"] is False
    assert _signed_copy(db, MANAGER, gid).status_code == 409                # not approved: nothing goes out
    assert _approve(db, MANAGER, gid, 1).status_code == 403                 # only the owner approves
    assert _approve(db, OWNER, gid, 0).status_code == 409                   # stale version
    assert _approve(db, OWNER, gid, 1).json()["grant"]["lease_terms_v2_owner_approved"] is True
    _put(db, MANAGER, gid, LEASE_A)                                         # a new draft needs approving again
    assert _signed_copy(db, MANAGER, gid).status_code == 409


def test_terms_changed_after_the_agreement_went_out_never_start_the_lease(storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    _put(db, OWNER, gid, LEASE_A)
    client = fd08t._client(db, MANAGER)
    intent = client.post(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy",
                         json={"filename": "lease.pdf", "mime_type": "application/pdf", "byte_size": 2048}).json()
    _put(db, OWNER, gid, {**LEASE_A, "rights": {**LEASE_A["rights"], "lessons": False}})   # v2 after the copy
    late = client.post(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy/{intent['copy']['id']}/confirm", json={})
    assert late.status_code == 409 and "changed after this agreement went out" in late.json()["detail"]
    assert fd08t._grant_row(db, gid)["status"] == "pending"


def test_the_owner_may_withdraw_the_show_contact_agreement_before_signing():
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    terms = {"rights": {"compete_and_haul": True}}
    assert _put(db, OWNER, gid, terms, agree_show_disclosure=True).json()["grant"]["show_disclosure"]
    assert _put(db, OWNER, gid, terms, agree_show_disclosure=False).json()["grant"]["show_disclosure"] is None


def test_a_lease_without_its_own_terms_limits_nothing_and_the_owner_always_sees_their_horse(storage, monkeypatch):
    db = fd08t._db()
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    fd08t._grant(db, OWNER, user_id="rider-1")                               # an earlier lease, no terms
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.LEASE_AGREEMENT_ACTIVATION)
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    _put(db, OWNER, gid, LEASE_A)
    _signed_copy(db, MANAGER, gid)
    assert _permits(db, "rider-1", "visit") == {"restricted": False, "allowed": True, "role": "lessee"}
    assert _permits(db, "owner-1", "visit") == {"restricted": False, "allowed": True, "role": "owner"}
    assert _permits(db, "owner-1", "compete")["allowed"] is True


def test_the_panel_is_given_the_editor_options_the_owner_notices_and_the_disclosure_wording():
    db = fd08t._db()
    listing = fd08t._client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()
    options = listing["lease_terms_v2_options"]
    assert options["riding_modes"] == list(lease_terms.RIDING_MODES)
    assert options["cost_categories"] == ["board", "care", "training"]
    assert listing["disclosure_wording"] == lease_terms.DISCLOSURE_WORDING
    assert listing["standing_notices"] == list(lease_terms.STANDING_NOTICES)


def test_the_owner_may_agree_to_the_disclosure_while_approving_and_the_listing_says_who_acts_as_owner(storage):
    db = fd08t._db()
    assert fd08t._client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()["viewer_acts_as_owner"] is True
    assert fd08t._client(db, MANAGER).get("/api/horses/h-bella/leasee-grants").json()["viewer_acts_as_owner"] is False
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    _put(db, MANAGER, gid, {"rights": {"compete_and_haul": True, "riding": {"mode": "unlimited"}}})
    approved = fd08t._client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gid}/lease-terms/approve",
                                            json={"expected_version": 1, "agree_show_disclosure": True})
    assert approved.status_code == 200
    assert approved.json()["grant"]["show_disclosure"]["version"] == lease_terms.DISCLOSURE_VERSION
    _signed_copy(db, MANAGER, gid)
    assert _permits(db, "lessee-1", "compete")["allowed"] is True
