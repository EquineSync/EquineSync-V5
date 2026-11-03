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
