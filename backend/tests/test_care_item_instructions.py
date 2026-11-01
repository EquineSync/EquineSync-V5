"""Care instructions from recommended purchases (FF-11-R003, founder B7-4),
behind CARE_ITEM_INSTRUCTIONS_ENABLED. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import care_item_instructions as cii
from routes.care_item_instructions import build_router

from .test_community_help import GROOM, MANAGER, OWNER, PARENT, RIDER, TRAINER, _capture_audit, _seeded_db, _user

BARN = "barn-1"
REC = "crec_0123456789abcdef0123456789abcdef"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cii.ENV, "1")


def run(coro):
    return asyncio.run(coro)


def _recommend(db, recommender=TRAINER, rec=REC, **over):
    args = {"horse_id": "horse-2", "kind": "supplement", "item_name": "Biotin hoof supplement",
            "instructions": "One scoop in the morning feed", "frequency": "Daily"}
    args.update(over)
    return run(cii.record_recommendation(db, barn_id=BARN, recommender=recommender,
                                         facilities_recommendation_id=rec, **args))


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def test_off_records_nothing(monkeypatch):
    monkeypatch.delenv(cii.ENV, raising=False)
    db = _seeded_db()
    assert _recommend(db) == {"instruction": None, "replayed": False, "care": "off"}
    assert run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))["care"] == "off"
    assert db[cii.COLLECTION].rows == []


def test_a_supplement_goes_drafted_pending_then_active_on_delivery(on):
    db = _seeded_db()
    rec = _recommend(db)["instruction"]
    assert rec["state"] == cii.DRAFTED and rec["instructions"] == "One scoop in the morning feed"
    bought = run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))["instruction"]
    assert bought["state"] == cii.PENDING and bought["purchased_at"]
    delivered = run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert delivered["instruction"]["state"] == cii.ACTIVE and delivered["instruction"]["active_since"]
    assert db.written == {cii.COLLECTION}  # no task, no ration, no medication record


def test_staff_can_confirm_delivery_too(on):
    db = _seeded_db()
    _recommend(db)
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    r = run(cii.confirm_delivery(db, barn_id=BARN, actor=GROOM, facilities_recommendation_id=REC))
    assert r["instruction"]["state"] == cii.ACTIVE


def _bought_medication(db):
    iid = _recommend(db, kind="medication", item_name="Bute paste", instructions="As the vet directs")["instruction"]["id"]
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    return iid


def test_a_medication_waits_for_management_or_the_care_lead(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    iid = _bought_medication(db)
    held = run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))["instruction"]
    assert held["state"] == cii.PENDING and held["held_reason"] == cii.MEDICATION_HOLD
    assert held["delivery_reported_at"] and held["delivered_at"] is None  # the owner's word is only a report
    groom = run(cii.confirm_delivery(db, barn_id=BARN, actor=GROOM, facilities_recommendation_id=REC))
    assert groom["replayed"] is True and groom["instruction"]["state"] == cii.PENDING
    url = f"/api/care-item-instructions/{iid}/confirm-medication"
    assert _client(db, GROOM).post(url).status_code == 403
    assert _client(db, OWNER).post(url).status_code == 403
    assert db[cii.COLLECTION].rows[0]["state"] == cii.PENDING
    ok = _client(db, TRAINER).post(url)
    assert ok.status_code == 200 and ok.json()["instruction"]["state"] == cii.ACTIVE
    assert ok.json()["instruction"]["held_reason"] is None and ok.json()["instruction"]["delivered_at"]
    assert _client(db, MANAGER).post(url).json()["replayed"] is True


def test_an_owner_confirming_a_medication_is_refused(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    iid = _bought_medication(db)
    with pytest.raises(HTTPException) as err:
        run(cii.confirm_medication(db, barn_id=BARN, actor=OWNER, instruction_id=iid))
    assert err.value.status_code == 403
    run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert db[cii.COLLECTION].rows[0]["state"] == cii.PENDING and db[cii.COLLECTION].rows[0]["active_since"] is None


def test_a_lead_confirming_delivery_through_facilities_activates_a_medication(on):
    db = _seeded_db()
    _bought_medication(db)
    d = run(cii.confirm_delivery(db, barn_id=BARN, actor=MANAGER, facilities_recommendation_id=REC))["instruction"]
    assert d["state"] == cii.ACTIVE and d["delivered_at"] and d["held_reason"] is None
    late = run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert late["replayed"] is True and late["instruction"]["state"] == cii.ACTIVE


def test_a_medication_cannot_be_confirmed_before_it_is_bought_or_after_it_is_withdrawn(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    iid = _recommend(db, kind="medication", item_name="Bute", instructions="As the vet directs")["instruction"]["id"]
    url = f"/api/care-item-instructions/{iid}/confirm-medication"
    drafted = _client(db, MANAGER).post(url)
    assert drafted.status_code == 409 and drafted.json()["detail"]["code"] == "care_instruction_out_of_order"
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    run(cii.withdraw(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC, reason="Vet changed plan"))
    assert _client(db, MANAGER).post(url).status_code == 409
    assert db[cii.COLLECTION].rows[0]["state"] == cii.WITHDRAWN


def test_another_barns_lead_cannot_confirm_a_medication(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    iid = _bought_medication(db)
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    assert _client(db, other).post(f"/api/care-item-instructions/{iid}/confirm-medication").status_code == 404
    with pytest.raises(HTTPException) as err:
        run(cii.confirm_medication(db, barn_id=BARN, actor=other, instruction_id=iid))
    assert err.value.status_code == 403
    assert db[cii.COLLECTION].rows[0]["state"] == cii.PENDING


def test_a_pending_medication_can_be_withdrawn_before_or_after_the_owners_report(on):
    db = _seeded_db()
    _bought_medication(db)
    assert run(cii.withdraw(db, barn_id=BARN, actor=GROOM, facilities_recommendation_id=REC,
                            reason="Not needed"))["instruction"]["state"] == cii.WITHDRAWN
    rec2 = REC[:-1] + "1"
    _recommend(db, rec=rec2, kind="medication", item_name="Bute", instructions="As the vet directs")
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=rec2))
    run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=rec2))
    assert run(cii.withdraw(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=rec2,
                            reason="Vet changed plan"))["instruction"]["state"] == cii.WITHDRAWN


def test_a_supplement_never_needs_the_medication_confirmation(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    iid = _recommend(db)["instruction"]["id"]
    assert _client(db, MANAGER).post(f"/api/care-item-instructions/{iid}/confirm-medication").status_code == 422


def test_every_event_is_idempotent_and_out_of_order_is_refused(on):
    db = _seeded_db()
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert err.value.detail["code"] == "care_instruction_not_recommended"
    assert _recommend(db)["replayed"] is False and _recommend(db)["replayed"] is True
    with pytest.raises(HTTPException) as err:
        _recommend(db, instructions="Two scoops")
    assert err.value.detail["code"] == "care_instruction_recommendation_reused"
    with pytest.raises(HTTPException) as err:
        run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert err.value.detail["code"] == "care_instruction_out_of_order"  # not bought yet
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))["replayed"] is True
    run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))["replayed"] is True
    assert len(db[cii.COLLECTION].rows) == 1


def test_withdraw_by_owner_side_or_staff_and_never_after_active(on):
    db = _seeded_db()
    _recommend(db)
    w = run(cii.withdraw(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC, reason="Not needed"))
    assert w["instruction"]["state"] == cii.WITHDRAWN
    assert run(cii.withdraw(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC,
                            reason="Not needed"))["replayed"] is True
    for late in (cii.mark_purchased, cii.confirm_delivery):
        with pytest.raises(HTTPException) as err:
            run(late(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
        assert err.value.detail["code"] == "care_instruction_out_of_order"
    rec2 = REC[:-1] + "0"
    _recommend(db, rec=rec2)
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=rec2))
    run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=rec2))
    with pytest.raises(HTTPException) as err:
        run(cii.withdraw(db, barn_id=BARN, actor=MANAGER, facilities_recommendation_id=rec2, reason="x"))
    assert err.value.status_code == 409


def test_who_may_act(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-g", "barn_id": BARN, "guardian_user_ids": ["parent-1"]}])
    with pytest.raises(HTTPException) as err:
        _recommend(db, recommender=OWNER)  # owners do not recommend care
    assert err.value.status_code == 403
    with pytest.raises(HTTPException):
        _recommend(db, recommender=_user("trainer-b2", "trainer", barn_id="barn-2"))  # another barn's staff
    _recommend(db)
    for stranger in (RIDER, _user("owner-2", "horse_owner")):
        with pytest.raises(HTTPException) as err:
            run(cii.mark_purchased(db, barn_id=BARN, actor=stranger, facilities_recommendation_id=REC))
        assert err.value.status_code == 403
    with pytest.raises(HTTPException):
        run(cii.mark_purchased(db, barn_id=BARN, actor=GROOM, facilities_recommendation_id=REC))  # staff don't buy
    gid = REC[:-2] + "99"
    _recommend(db, rec=gid, horse_id="horse-g")
    with pytest.raises(HTTPException) as err:  # a guardian named on the horse alone is not a verified link (B7-5)
        run(cii.mark_purchased(db, barn_id=BARN, actor=PARENT, facilities_recommendation_id=gid))
    assert err.value.status_code == 403


def test_a_minor_owner_is_refused(on, monkeypatch):
    db = _seeded_db()
    _recommend(db)

    async def minors(db_, *, barn_id, user_ids):
        return [{"user_id": "owner-1"}]

    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", minors)
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert err.value.status_code == 403


def test_the_horses_instructions_are_read_by_staff_and_its_owner_side(on):
    db = _seeded_db()
    _recommend(db)
    assert [i["item_name"] for i in _client(db, GROOM).get("/api/horses/horse-2/care-item-instructions").json()["items"]] \
        == ["Biotin hoof supplement"]
    assert _client(db, OWNER).get("/api/horses/horse-2/care-item-instructions").status_code == 200
    assert _client(db, RIDER).get("/api/horses/horse-2/care-item-instructions").status_code == 404
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    assert _client(db, other).get("/api/horses/horse-2/care-item-instructions").status_code == 404
    run(cii.withdraw(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC, reason="Not needed"))
    assert _client(db, GROOM).get("/api/horses/horse-2/care-item-instructions").json()["items"] == []


def _stale_reads(db, monkeypatch, *, times, stale):
    """The first ``times`` reads of the instruction return ``stale(row)``, as if another event landed after them."""
    coll = type(db[cii.COLLECTION])
    real_find = coll.find_one
    left = {"n": times}

    async def find_one(self, query, *a, **k):
        row = await real_find(self, query, *a, **k)
        if row and self.name == cii.COLLECTION and left["n"] > 0:
            left["n"] -= 1
            return stale(row)
        return row

    monkeypatch.setattr(coll, "find_one", find_one)


def test_a_lost_race_is_judged_again_on_the_fresh_record(on, monkeypatch):
    db = _seeded_db()
    _bought_medication(db)
    # The owner read the medication before a lead confirmed it; on the fresh record it is a replay, not 409.
    run(cii.confirm_medication(db, barn_id=BARN, actor=MANAGER, instruction_id=db[cii.COLLECTION].rows[0]["_id"]))
    before = {"state": cii.PENDING, "revision": 1, "delivered_at": None, "active_since": None, "held_reason": None}
    _stale_reads(db, monkeypatch, times=1, stale=lambda row: {**row, **before, "history": row["history"][:2]})
    r = run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert r["replayed"] is True and r["instruction"]["state"] == cii.ACTIVE
    row = db[cii.COLLECTION].rows[0]
    assert row["revision"] == 2 and [h["event"] for h in row["history"]] == ["recommended", "purchased", "delivered"]


def test_a_withdraw_that_loses_to_activation_does_not_land(on, monkeypatch):
    db = _seeded_db()
    _recommend(db)
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    run(cii.confirm_delivery(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    pending = {"state": cii.PENDING, "revision": 1, "active_since": None}
    _stale_reads(db, monkeypatch, times=1, stale=lambda row: {**row, **pending, "history": row["history"][:2]})
    with pytest.raises(HTTPException) as err:
        run(cii.withdraw(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC, reason="Changed mind"))
    assert err.value.detail["code"] == "care_instruction_out_of_order"
    assert db[cii.COLLECTION].rows[0]["state"] == cii.ACTIVE and db[cii.COLLECTION].rows[0]["revision"] == 2


def test_a_record_that_keeps_changing_answers_busy(on, monkeypatch):
    db = _seeded_db()
    _recommend(db)
    _stale_reads(db, monkeypatch, times=99, stale=lambda row: {**row, "revision": -1})
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert err.value.detail["code"] == "care_instruction_busy"
    assert db[cii.COLLECTION].rows[0]["state"] == cii.DRAFTED


def test_another_barns_staff_cannot_confirm_delivery(on):
    db = _seeded_db()
    _recommend(db)
    run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    with pytest.raises(HTTPException) as err:
        run(cii.confirm_delivery(db, barn_id=BARN, actor=_user("groom-b2", "groom", barn_id="barn-2"),
                                 facilities_recommendation_id=REC))
    assert err.value.status_code == 403


def _minor_owner(owner_id="owner-1", guardians=("parent-1",)):
    """A minor owner whose guardians are verified: each holds a guardian link that stands (active, scoped, same barn)."""
    async def resolve(db_, *, barn_id, user_ids):
        if owner_id not in list(user_ids):
            return []
        sp = f"sp-{owner_id}"
        if not await db_.student_profiles.find_one({"id": sp}):
            db_.seed("student_profiles", [{"id": sp, "barn_id": BARN, "user_id": owner_id}])
            db_.seed("guardian_links", [{"id": f"gl-{sp}-{g}", "student_profile_id": sp, "guardian_user_id": g,
                                         "barn_id": BARN, "status": "active", "authority_scopes": ["COMMUNICATION"]}
                                        for g in guardians])
        return [{"user_id": owner_id, "student_profile_id": sp, "guardian_user_ids": list(guardians)}]
    return resolve


def test_a_minor_owners_verified_guardian_speaks_for_the_horse(on, monkeypatch):
    db = _seeded_db()
    _recommend(db)  # horse-2, owned by owner-1
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner())
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=OWNER, facilities_recommendation_id=REC))
    assert err.value.status_code == 403  # the minor does not answer for themself
    other_parent = _user("parent-9", "parent")
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=other_parent, facilities_recommendation_id=REC))
    assert err.value.status_code == 403  # a guardian of someone else
    bought = run(cii.mark_purchased(db, barn_id=BARN, actor=PARENT, facilities_recommendation_id=REC))
    assert bought["instruction"]["state"] == cii.PENDING
    assert _client(db, PARENT).get("/api/horses/horse-2/care-item-instructions").status_code == 200
    assert _client(db, other_parent).get("/api/horses/horse-2/care-item-instructions").status_code == 404


def test_an_adult_owners_account_link_is_not_a_guardian(on, monkeypatch):
    db = _seeded_db()
    _recommend(db)
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("someone-else"))
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=PARENT, facilities_recommendation_id=REC))
    assert err.value.status_code == 403


def test_a_trainer_who_owns_the_horse_may_confirm_its_medication(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-t", "barn_id": BARN, "owner_id": "trainer-1"}])
    _recommend(db, recommender=MANAGER, horse_id="horse-t", kind="medication", item_name="Bute",
               instructions="As the vet directs")
    run(cii.mark_purchased(db, barn_id=BARN, actor=TRAINER, facilities_recommendation_id=REC))
    d = run(cii.confirm_delivery(db, barn_id=BARN, actor=TRAINER, facilities_recommendation_id=REC))["instruction"]
    assert d["state"] == cii.ACTIVE and d["delivered_at"]  # founder, 29 Oct 2026: "Yes, trainer counts"


def test_a_minor_owning_through_an_owner_record_has_their_guardian_act(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-r", "barn_id": BARN, "owner_id": "own-rec-1"}])
    db.seed("owners", [{"id": "own-rec-1", "barn_id": BARN, "user_id": "minor-1", "account_user_id": "payer-1"},
                       {"id": "own-rec-2", "barn_id": BARN, "account_user_id": "minor-2"}])
    db.seed("users", [_user("minor-1", "rider"), _user("payer-1", "parent")])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("minor-1"))
    _recommend(db, horse_id="horse-r")
    assert run(cii.mark_purchased(db, barn_id=BARN, actor=PARENT,
                                  facilities_recommendation_id=REC))["instruction"]["state"] == cii.PENDING


def test_an_owner_records_account_link_is_not_the_owner(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-a", "barn_id": BARN, "owner_id": "own-rec-2"}])
    db.seed("owners", [{"id": "own-rec-2", "barn_id": BARN, "account_user_id": "minor-2"}])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("minor-2"))
    _recommend(db, horse_id="horse-a")
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=PARENT, facilities_recommendation_id=REC))
    assert err.value.status_code == 403


def test_an_ended_minor_account_has_no_guardian_say(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-e", "barn_id": BARN, "owner_id": "minor-3"}])
    db.seed("users", [_user("minor-3", "rider", disabled=True)])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("minor-3"))
    _recommend(db, horse_id="horse-e")
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=PARENT, facilities_recommendation_id=REC))
    assert err.value.status_code == 403


def test_a_payer_linked_to_a_minors_owner_record_does_not_speak_for_the_horse(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-r", "barn_id": BARN, "owner_id": "own-rec-1"}])
    db.seed("owners", [{"id": "own-rec-1", "barn_id": BARN, "user_id": "minor-1", "account_user_id": "payer-1"},
                       {"id": "own-rec-9", "barn_id": BARN, "user_id": "adult-9", "account_user_id": "adult-9"}])
    payer = _user("payer-1", "parent")
    db.seed("users", [_user("minor-1", "rider"), payer])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("minor-1"))
    _recommend(db, horse_id="horse-r")
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=payer, facilities_recommendation_id=REC))
    assert err.value.status_code == 403
    assert _client(db, payer).get("/api/horses/horse-r/care-item-instructions").status_code == 404
    # an adult linked to their own owner record by account still speaks for their horse
    db.seed("horses", [{"id": "horse-9", "barn_id": BARN, "owner_id": "own-rec-9"}])
    adult = _user("adult-9", "horse_owner")
    rec9 = REC[:-1] + "9"
    _recommend(db, rec=rec9, horse_id="horse-9")
    assert run(cii.mark_purchased(db, barn_id=BARN, actor=adult, facilities_recommendation_id=rec9))["instruction"]


def test_the_people_on_a_minors_owner_record_keep_their_place(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-j", "barn_id": BARN, "owner_id": "own-rec-j"}])
    db.seed("owners", [{"id": "own-rec-j", "barn_id": BARN, "user_ids": ["minor-1", "coowner-1"],
                        "account_user_id": "payer-1"}])
    minor, coowner, payer = _user("minor-1", "rider"), _user("coowner-1", "horse_owner"), _user("payer-1", "parent")
    db.seed("users", [minor, coowner, payer])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("minor-1"))
    _recommend(db, horse_id="horse-j")
    url = "/api/horses/horse-j/care-item-instructions"
    assert _client(db, minor).get(url).status_code == 200  # the minor reads their horse's instructions
    with pytest.raises(HTTPException) as err:
        run(cii.mark_purchased(db, barn_id=BARN, actor=minor, facilities_recommendation_id=REC))
    assert err.value.status_code == 403  # but does not act
    assert _client(db, payer).get(url).status_code == 404
    assert run(cii.mark_purchased(db, barn_id=BARN, actor=coowner, facilities_recommendation_id=REC))["instruction"]


def test_owner_records_still_count_after_the_horse_moves_barns(on, monkeypatch):
    """Horse moves keep owner records in the barn they were written in (Providers' #810 review, 31 Oct)."""
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-m", "barn_id": BARN, "owner_id": "own-old-1"},
                       {"id": "horse-n", "barn_id": BARN, "owner_id": "own-old-2"}])
    db.seed("owners", [{"id": "own-old-1", "barn_id": "barn-old", "user_id": "owner-rec-user"},
                       {"id": "own-old-2", "barn_id": "barn-old", "user_id": "minor-1", "account_user_id": "payer-1"}])
    adult = _user("owner-rec-user", "horse_owner")
    payer = _user("payer-1", "parent")
    db.seed("users", [adult, _user("minor-1", "rider"), payer])
    horse_m = next(h for h in db.horses.rows if h["id"] == "horse-m")
    assert run(cii.speaks_for_horse(db, adult, horse_m, BARN)) is True  # the record's own person, after the move
    assert run(cii.speaks_for_horse(db, _user("someone", "horse_owner"), horse_m, BARN)) is False
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", _minor_owner("minor-1"))
    horse_n = next(h for h in db.horses.rows if h["id"] == "horse-n")
    assert run(cii.speaks_for_horse(db, PARENT, horse_n, BARN)) is True  # the minor's verified guardian
    assert run(cii.speaks_for_horse(db, payer, horse_n, BARN)) is False  # a payer on the minor's record, still not


def test_an_owner_record_the_horse_does_not_name_gives_nothing(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-z", "barn_id": BARN, "owner_id": "own-z"}])
    db.seed("owners", [{"id": "own-z", "barn_id": BARN, "user_id": "real-owner"},
                       {"id": "own-other", "barn_id": "barn-old", "user_id": "stranger"}])
    horse = next(h for h in db.horses.rows if h["id"] == "horse-z")
    assert run(cii.speaks_for_horse(db, _user("stranger", "horse_owner"), horse, BARN)) is False


def test_an_adult_records_account_holder_named_as_a_secondary_owner_counts_after_a_move(on):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-s", "barn_id": BARN, "owner_id": "someone-else", "secondary_owner_ids": ["own-old-3"]}])
    db.seed("owners", [{"id": "own-old-3", "barn_id": "barn-old", "account_user_id": "adult-x"}])
    adult = _user("adult-x", "horse_owner")
    db.seed("users", [adult])
    horse = next(h for h in db.horses.rows if h["id"] == "horse-s")
    assert run(cii.speaks_for_horse(db, adult, horse, BARN)) is True
