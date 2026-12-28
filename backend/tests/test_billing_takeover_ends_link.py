"""Turning 18 PR 3 (#1672): a guardian link ends once the adult rider takes over their own billing.

The product decisions of 21 and 24 December 2026, and the Care and Safety lead's 7904482934 and 8019522190:
- turning 18 ends no link; the rider taking over the billing does (core.rider_billing.guardian_stops, #2204);
- a parent who still pays stays: their own accepted, current record for the rider, or the account the barn bills;
- ``riders.account_user_id`` never ends a link (staff set it; the rider accepts nothing);
- a failed read raises and ends nothing, and is retried; adult riders only.

It runs where the rider's own acceptance is recorded (a billing responsibility, a trainer agreement), and in a bounded
sweep for acceptances made before it. Behind IDENTITY_FEATURES=billing_takeover_ends_link. Real app and MongoDB,
synthetic people only."""
from __future__ import annotations

import asyncio
import os

import motor.motor_asyncio
import pytest

from core import billing_takeover as bt
from core import rider_billing
from core.auth import create_token

BARN, OTHER_BARN = "barn_bt", "barn_bt_other"
RIDER, MUM, DAD = "rider_bt", "mum_bt", "dad_bt"
PROFILE, RIDER_ROW = "sp_bt", "r_bt"
LINKS = {MUM: "gl_bt_mum", DAD: "gl_bt_dad"}


def _on(monkeypatch):
    monkeypatch.setenv(bt.ENV_VAR, bt.FEATURE)


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "North barn"}, {"id": OTHER_BARN, "name": "South barn"}])
    people = ((RIDER, "rider", "Robin Vale"), (MUM, "parent", "Morgan Vale"), (DAD, "parent", "Dale Vale"))
    for uid, role, name in people:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    db.student_profiles.insert_one({"id": PROFILE, "barn_id": BARN, "minor_status": "adult", "linked_user_id": RIDER,
                                    "display_name": "Robin"})
    db.riders.insert_one({"id": RIDER_ROW, "barn_id": BARN, "full_name": "Robin Vale", "student_profile_id": PROFILE})
    for guardian, link in LINKS.items():
        db.guardian_links.insert_one({"id": link, "barn_id": BARN, "student_profile_id": PROFILE,
                                      "guardian_user_id": guardian, "status": "active", "version": 1,
                                      "authority_scopes": ["LESSON_PARTICIPATION", "COMMUNICATION"]})
        db.guardian_workflow_consents.insert_one({"id": f"gc_{guardian}", "barn_id": BARN,
                                                  "student_profile_id": PROFILE,
                                                  "guardian_user_id": guardian, "workflow": "lesson_ready",
                                                  "status": "granted", "version": 1})
    db.horses.insert_one({"id": "h_bt", "barn_id": BARN, "name": "Comet", "owner_user_id": RIDER,
                          "guardian_user_ids": [MUM, DAD], "guardian_user_id": MUM})
    return db


def responsibility(db, payer=RIDER, *, status="active", **changes):
    """An accepted, current billing responsibility for the rider, as #2204's tests seed one."""
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": RIDER_ROW, "student_profile_id": None,
        "horse_id": None, "status": status, "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None, **changes})


def _run(db, work):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(client[db.name])
        finally:
            client.close()
    return asyncio.run(go())


def _settle(db):
    return _run(db, lambda m: _profile_then(m, bt.settle))


async def _profile_then(m, fn):
    return await fn(m, await m.student_profiles.find_one({"id": PROFILE}, {"_id": 0}))


def _link(db, guardian):
    return db.guardian_links.find_one({"id": LINKS[guardian]}, {"_id": 0})


def _notices(db, user_id):
    return [(n["title"], n["summary"]) for n in db.notifications.find({"user_id": user_id}, {"_id": 0}).sort("id", 1)]


def _ended(db, guardian):
    link = _link(db, guardian)
    return link["status"] == "revoked" and link.get("revoked_reason") == bt.REASON


def _consent(db, guardian):
    return db.guardian_workflow_consents.find_one({"id": f"gc_{guardian}"})["status"]


# --- the rule ---------------------------------------------------------------------------------------------------------

def test_once_the_rider_takes_over_the_billing_a_guardian_who_pays_nothing_is_ended(world):
    responsibility(world)
    out = _settle(world)
    assert sorted(out["ended"]) == sorted(LINKS.values())
    for guardian in (MUM, DAD):
        assert _ended(world, guardian), guardian
        assert _link(world, guardian)["version"] == 2
        assert _consent(world, guardian) == "revoked", guardian
    horse = world.horses.find_one({"id": "h_bt"})
    assert horse.get("guardian_user_ids") == [] and horse.get("guardian_user_id") is None


@pytest.mark.parametrize("field", ["secondary_owner_ids", "owner_user_ids"])
def test_a_horse_the_rider_only_co_owns_loses_the_ended_guardian(world, field):
    """The lead on #2307, 8059928967: a co-owner list counts as ownership (leasee_grants.OWNER_LIST_FIELDS), so a horse
    the rider only co-owns loses the ended guardian too. A horse the rider has no share in keeps its guardians."""
    other = "someone_else_bt"
    world.horses.insert_many([
        {"id": "h_bt_co", "barn_id": BARN, "name": "Juno", "owner_user_id": other, field: [RIDER],
         "guardian_user_ids": [MUM, DAD], "guardian_user_id": MUM},
        {"id": "h_bt_not", "barn_id": BARN, "name": "Pip", "owner_user_id": other, field: [other],
         "guardian_user_ids": [MUM, DAD], "guardian_user_id": MUM}])
    responsibility(world)
    _settle(world)
    co_owned = world.horses.find_one({"id": "h_bt_co"})
    assert co_owned.get("guardian_user_ids") == [] and co_owned.get("guardian_user_id") is None
    not_theirs = world.horses.find_one({"id": "h_bt_not"})
    assert not_theirs.get("guardian_user_ids") == [MUM, DAD] and not_theirs.get("guardian_user_id") == MUM


def test_a_guardian_stays_on_a_horse_shared_with_a_sibling_they_still_have_a_link_for(world):
    """The lead on #2307, 8059940132: a guardian who still has an active link at this barn for another rider who owns
    or co-owns the same horse (a younger sibling) stays on that horse, in both fields: their access there comes from
    that other link. A link at another barn doesn't count, and a horse the rider owns alone loses them, as before."""
    sibling, sibling_profile = "sib_bt", "sp_bt_sib"
    world.student_profiles.insert_one({"id": sibling_profile, "barn_id": BARN, "minor_status": "minor_13_to_17",
                                       "linked_user_id": sibling, "display_name": "Sky"})
    world.guardian_links.insert_many([
        {"id": "gl_bt_sib_mum", "barn_id": BARN, "student_profile_id": sibling_profile, "guardian_user_id": MUM,
         "status": "active", "version": 1},
        {"id": "gl_bt_sib_dad", "barn_id": OTHER_BARN, "student_profile_id": sibling_profile, "guardian_user_id": DAD,
         "status": "active", "version": 1}])
    world.horses.insert_one({"id": "h_bt_family", "barn_id": BARN, "name": "Bramble", "owner_user_id": RIDER,
                             "secondary_owner_ids": [sibling], "guardian_user_ids": [MUM, DAD],
                             "guardian_user_id": MUM})
    responsibility(world)
    out = _settle(world)
    assert sorted(out["ended"]) == sorted(LINKS.values())
    shared = world.horses.find_one({"id": "h_bt_family"})
    assert shared.get("guardian_user_ids") == [MUM] and shared.get("guardian_user_id") == MUM
    alone = world.horses.find_one({"id": "h_bt"})
    assert alone.get("guardian_user_ids") == [] and alone.get("guardian_user_id") is None


@pytest.mark.parametrize("field", ["owner_id", "primary_owner_id"])
def test_a_horse_the_rider_owns_through_either_other_owner_field_loses_the_ended_guardian(world, field):
    """The lead on #2307, 8061504833: every owner field counts, the single ones too (leasee_grants.OWNER_FIELDS)."""
    world.horses.insert_one({"id": "h_bt_owner", "barn_id": BARN, "name": "Ash", field: RIDER,
                             "guardian_user_ids": [MUM, DAD], "guardian_user_id": MUM})
    responsibility(world)
    _settle(world)
    horse = world.horses.find_one({"id": "h_bt_owner"})
    assert horse.get("guardian_user_ids") == [] and horse.get("guardian_user_id") is None


def test_a_horse_at_another_barn_keeps_its_guardians(world):
    """The lead on #2307, 8061504833: ending a link at this barn changes only this barn's horses."""
    world.horses.insert_one({"id": "h_bt_away", "barn_id": OTHER_BARN, "name": "Rook", "owner_user_id": RIDER,
                             "guardian_user_ids": [MUM, DAD], "guardian_user_id": MUM})
    responsibility(world)
    assert sorted(_settle(world)["ended"]) == sorted(LINKS.values())
    away = world.horses.find_one({"id": "h_bt_away"})
    assert away.get("guardian_user_ids") == [MUM, DAD] and away.get("guardian_user_id") == MUM


def test_a_guardian_who_still_pays_keeps_their_link(world):
    responsibility(world)
    responsibility(world, payer=MUM)
    out = _settle(world)
    assert out["ended"] == [LINKS[DAD]]
    assert _link(world, MUM)["status"] == "active" and _consent(world, MUM) == "granted"
    horse = world.horses.find_one({"id": "h_bt"})
    assert horse.get("guardian_user_ids") == [MUM] and horse.get("guardian_user_id") == MUM


def test_a_guardian_whose_account_the_barn_bills_keeps_their_link(world):
    responsibility(world)
    world.riders.update_one({"id": RIDER_ROW}, {"$set": {"account_user_id": MUM}})
    out = _settle(world)
    assert out["ended"] == [LINKS[DAD]]
    assert _link(world, MUM)["status"] == "active"


@pytest.mark.parametrize("change", ["nothing accepted", "staff made the rider's login the account", "a pending record",
                                    "the rider's record has ended"])
def test_nothing_ends_until_the_rider_has_taken_over(world, change):
    if change == "staff made the rider's login the account":
        world.riders.update_one({"id": RIDER_ROW}, {"$set": {"account_user_id": RIDER}})
    elif change == "a pending record":
        responsibility(world, status="pending")
    elif change == "the rider's record has ended":
        responsibility(world, effective_through="2026-02-01")
    out = _settle(world)
    assert out["ended"] == []
    assert not any(_ended(world, g) for g in (MUM, DAD))
    assert world.horses.find_one({"id": "h_bt"})["guardian_user_ids"] == [MUM, DAD]


@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13", "unknown", None])
def test_only_an_adult_rider_takes_a_link_away(world, status):
    responsibility(world)
    world.student_profiles.update_one({"id": PROFILE}, {"$set": {"minor_status": status}})
    assert _settle(world)["ended"] == []
    assert _link(world, MUM)["status"] == _link(world, DAD)["status"] == "active"


def test_each_guardian_is_asked_once_before_anything_is_written_and_a_failed_read_ends_nothing(world, monkeypatch):
    responsibility(world)
    asked = []
    real = rider_billing.guardian_stops

    async def stops(db, barn_id, student, guardian_user_id):
        asked.append(guardian_user_id)
        if guardian_user_id == DAD:
            raise ConnectionError("billing read failed")
        return await real(db, barn_id, student, guardian_user_id)

    monkeypatch.setattr(rider_billing, "guardian_stops", stops)
    with pytest.raises(ConnectionError):
        _settle(world)
    assert sorted(asked) == sorted([MUM, DAD])                  # once each
    assert not _ended(world, MUM) and not _ended(world, DAD)    # "not known": nothing ends, mum's yes included
    assert _notices(world, MUM) == _notices(world, RIDER) == []


def test_a_link_at_another_barn_is_asked_about_that_barns_billing(world):
    responsibility(world)
    world.guardian_links.insert_one({"id": "gl_bt_mum_south", "barn_id": OTHER_BARN, "student_profile_id": PROFILE,
                                     "guardian_user_id": MUM, "status": "active", "version": 1})
    _settle(world)
    assert _ended(world, MUM)
    assert world.guardian_links.find_one({"id": "gl_bt_mum_south"})["status"] == "active"   # nothing taken over there


def test_a_write_that_fails_before_the_link_ends_leaves_it_active_for_the_next_try(world, monkeypatch):
    """The consents and the horse's fields change first, the link last: a failure part-way leaves the link active, so
    the next settle (the hook's retry, or the sweep) finds it and finishes."""
    responsibility(world)
    collection = motor.motor_asyncio.AsyncIOMotorCollection
    real = collection.update_many

    async def failing(self, *args, **kwargs):
        if self.name == "guardian_workflow_consents":
            raise ConnectionError("consent write failed")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(collection, "update_many", failing)
    with pytest.raises(ConnectionError):
        _settle(world)
    assert _link(world, MUM)["status"] == _link(world, DAD)["status"] == "active"
    monkeypatch.setattr(collection, "update_many", real)
    assert sorted(_settle(world)["ended"]) == sorted(LINKS.values())
    assert _consent(world, MUM) == _consent(world, DAD) == "revoked"


def test_a_notice_that_fails_after_the_revoke_is_sent_by_the_next_sweep_once(world, monkeypatch):
    """The lead on #2307, 8061504833: the revoke marks the link as owing its notices and audit row; a failure after it
    leaves the mark, and the sweep finishes it. The notice ids are fixed and the audit row is named at the revoke, so
    each person is told once and each ended link is audited once."""
    from core import adulthood
    _on(monkeypatch)
    responsibility(world)
    real = adulthood._notify

    async def broken(*args, **kwargs):
        raise ConnectionError("notice store down")

    monkeypatch.setattr(adulthood, "_notify", broken)
    with pytest.raises(ConnectionError):
        _settle(world)
    revoked = [guardian for guardian in (MUM, DAD) if _ended(world, guardian)]
    assert len(revoked) == 1 and _link(world, revoked[0]).get("notice_owed") is True
    assert _notices(world, MUM) == _notices(world, DAD) == _notices(world, RIDER) == []
    monkeypatch.setattr(adulthood, "_notify", real)
    _run(world, lambda m: bt.sweep(m))
    _run(world, lambda m: bt.sweep(m))
    assert _ended(world, MUM) and _ended(world, DAD)
    assert _notices(world, MUM) == _notices(world, DAD) == [(GUARDIAN_TITLE, GUARDIAN_SUMMARY)]
    assert len(_notices(world, RIDER)) == 2
    assert all("notice_owed" not in _link(world, guardian) for guardian in (MUM, DAD))
    rows = list(world.audit_log.find({"action": bt.AUDIT_ACTION}, {"_id": 0}))
    assert sorted(r["resource_id"] for r in rows) == sorted(LINKS.values())


def test_an_audit_row_that_fails_after_the_revoke_is_written_by_the_next_sweep(world, monkeypatch):
    """The audit row is required (audit.record_required): a failed write keeps the link's owed mark, and the sweep
    writes the row. Nobody is told twice."""
    _on(monkeypatch)
    responsibility(world)
    collection = motor.motor_asyncio.AsyncIOMotorCollection
    real = collection.insert_one

    async def failing(self, *args, **kwargs):
        if self.name == "audit_log":
            raise ConnectionError("audit store down")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(collection, "insert_one", failing)
    with pytest.raises(Exception):
        _settle(world)
    revoked = [guardian for guardian in (MUM, DAD) if _ended(world, guardian)]
    assert len(revoked) == 1 and _link(world, revoked[0]).get("notice_owed") is True
    monkeypatch.setattr(collection, "insert_one", real)
    _run(world, lambda m: bt.sweep(m))
    rows = list(world.audit_log.find({"action": bt.AUDIT_ACTION}, {"_id": 0}))
    assert sorted(r["resource_id"] for r in rows) == sorted(LINKS.values())
    assert _notices(world, MUM) == _notices(world, DAD) == [(GUARDIAN_TITLE, GUARDIAN_SUMMARY)]


def test_a_mark_that_cannot_be_cleared_is_finished_again_without_a_second_audit_row(world, monkeypatch):
    """The audit row is named at the revoke, so finishing a link again after its mark failed to clear stores no
    second row."""
    _on(monkeypatch)
    responsibility(world)
    collection = motor.motor_asyncio.AsyncIOMotorCollection
    real = collection.update_one
    failures = []

    async def failing(self, query, update, *args, **kwargs):
        if self.name == "guardian_links" and "notice_owed" in (update.get("$unset") or {}) and not failures:
            failures.append(query)
            raise ConnectionError("link write failed")
        return await real(self, query, update, *args, **kwargs)

    monkeypatch.setattr(collection, "update_one", failing)
    with pytest.raises(ConnectionError):
        _settle(world)
    monkeypatch.setattr(collection, "update_one", real)
    _run(world, lambda m: bt.sweep(m))
    _run(world, lambda m: bt.sweep(m))
    assert failures and _ended(world, MUM) and _ended(world, DAD)
    rows = list(world.audit_log.find({"action": bt.AUDIT_ACTION}, {"_id": 0}))
    assert sorted(r["resource_id"] for r in rows) == sorted(LINKS.values())
    assert all("notice_owed" not in _link(world, guardian) for guardian in (MUM, DAD))


def test_settling_again_changes_nothing_and_tells_nobody_twice(world):
    responsibility(world)
    _settle(world)
    first = (_link(world, MUM), _notices(world, MUM), _notices(world, RIDER))
    assert _settle(world)["ended"] == []
    assert (_link(world, MUM), _notices(world, MUM), _notices(world, RIDER)) == first


# --- the words (for the words card) -----------------------------------------------------------------------------------

GUARDIAN_TITLE = "Robin's guardian access has ended"
GUARDIAN_SUMMARY = "Robin has taken over their own billing, so your guardian access has ended."
RIDER_TITLE = "A guardian's access has ended"


def test_both_people_are_told(world):
    responsibility(world)
    _settle(world)
    assert _notices(world, MUM) == _notices(world, DAD) == [(GUARDIAN_TITLE, GUARDIAN_SUMMARY)]
    assert sorted(_notices(world, RIDER)) == sorted([
        (RIDER_TITLE, "You've taken over your own billing, so Dale Vale's guardian access has ended."),
        (RIDER_TITLE, "You've taken over your own billing, so Morgan Vale's guardian access has ended.")])


RIDER_SUMMARY_UNNAMED = "You've taken over your own billing, so a guardian's access has ended."


def test_with_no_name_stored_the_rider_is_told_in_a_sentence_of_its_own(world):
    """The lead on #2307, 8059361493: a guardian whose account stores no name, or who is no longer in users, is never
    named as "A guardian's guardian access". The named sentence (test_both_people_are_told) stays as it is."""
    responsibility(world)
    world.users.update_one({"id": DAD}, {"$unset": {"full_name": "", "display_name": ""}})
    world.users.delete_one({"id": MUM})
    _settle(world)
    assert _notices(world, RIDER) == [(RIDER_TITLE, RIDER_SUMMARY_UNNAMED)] * 2


def test_a_guardian_withheld_by_a_protected_report_is_ended_but_not_told(world, monkeypatch):
    from core import adulthood
    responsibility(world)

    async def withheld(db, profile):
        return {MUM}

    monkeypatch.setattr(adulthood, "_withheld_for", withheld)
    _settle(world)
    assert _ended(world, MUM) and _notices(world, MUM) == []
    assert _notices(world, DAD) == [(GUARDIAN_TITLE, GUARDIAN_SUMMARY)]


def test_each_ended_link_is_audited(world):
    responsibility(world)
    _settle(world)
    rows = list(world.audit_log.find({"action": "identity.guardian_link.ended_billing_takeover"}, {"_id": 0}))
    assert sorted(r["resource_id"] for r in rows) == sorted(LINKS.values())
    assert all(r["metadata"]["reason"] == bt.REASON and r["metadata"]["student_profile_id"] == PROFILE for r in rows)


# --- where it runs: the rider's own acceptance ------------------------------------------------------------------------

def _headers(uid=RIDER, role="rider"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "Content-Type": "application/json"}


def _accept(client, world):
    responsibility(world, status="pending", accepted_version=None)
    return client.post(f"/api/billing/responsibilities/br_{RIDER}/accept", headers=_headers(),
                       json={"version": 1, "accept_responsibility": True})


def test_the_rider_accepting_a_billing_responsibility_ends_the_guardians_who_pay_nothing(client, world, monkeypatch):
    _on(monkeypatch)
    resp = _accept(client, world)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "active"
    assert _ended(world, MUM) and _ended(world, DAD)


def test_with_the_switch_off_accepting_ends_nothing(client, world, monkeypatch):
    monkeypatch.delenv(bt.ENV_VAR, raising=False)
    assert _accept(client, world).status_code == 200
    assert _link(world, MUM)["status"] == _link(world, DAD)["status"] == "active"
    assert _notices(world, MUM) == []


def test_a_failed_read_after_the_acceptance_keeps_the_acceptance_and_the_sweep_ends_the_link_later(
        client, world, monkeypatch):
    _on(monkeypatch)

    async def broken(*_args, **_kwargs):
        raise ConnectionError("billing read failed")

    real = rider_billing.guardian_stops
    monkeypatch.setattr(rider_billing, "guardian_stops", broken)
    resp = _accept(client, world)
    assert resp.status_code == 200, resp.text                    # the acceptance stands
    assert world.billing_responsibilities.find_one({"id": f"br_{RIDER}"})["status"] == "active"
    assert _link(world, MUM)["status"] == "active"
    monkeypatch.setattr(rider_billing, "guardian_stops", real)
    counts = _run(world, lambda m: bt.sweep(m))
    assert counts["ended"] == 2 and _ended(world, MUM) and _ended(world, DAD)


def test_a_parent_accepting_for_the_rider_ends_nobody(client, world, monkeypatch):
    _on(monkeypatch)
    responsibility(world, payer=MUM, status="pending", accepted_version=None)
    resp = client.post(f"/api/billing/responsibilities/br_{MUM}/accept", headers=_headers(MUM, "parent"),
                       json={"version": 1, "accept_responsibility": True})
    assert resp.status_code == 200, resp.text
    assert _link(world, MUM)["status"] == _link(world, DAD)["status"] == "active"


def test_the_rider_accepting_a_trainer_agreement_ends_the_guardians_who_pay_nothing(monkeypatch):
    """The trainer agreement route (routes/trainer_billing_authority), through the billing router the authority's own
    tests build. Its world: the payer is the rider, an adult with a login, a profile and two guardians."""
    import test_trainer_billing_authority as tba_tests
    _on(monkeypatch)

    async def run(c, db, actors, holder):
        await db.student_profiles.insert_one({"id": "sp_payer", "barn_id": "barn", "minor_status": "adult",
                                              "linked_user_id": "payer", "display_name": "Pat"})
        await db.riders.update_one({"id": "rider"},
                                   {"$set": {"student_profile_id": "sp_payer", "account_user_id": None}})
        await db.guardian_links.insert_one({"id": "gl_payer", "barn_id": "barn", "student_profile_id": "sp_payer",
                                            "guardian_user_id": "guardian", "status": "active", "version": 1})
        await tba_tests.accepted(c, actors, holder)
        link = await db.guardian_links.find_one({"id": "gl_payer"})
        assert (link["status"], link.get("revoked_reason")) == ("revoked", bt.REASON)
    asyncio.run(tba_tests.scenario(run, monkeypatch))


# --- the sweep: acceptances made before this -------------------------------------------------------------------------

def test_the_sweep_ends_a_link_for_an_acceptance_made_before_this(world, monkeypatch):
    _on(monkeypatch)
    responsibility(world)
    counts = _run(world, lambda m: bt.sweep(m))
    assert counts["ended"] == 2 and _ended(world, MUM) and _ended(world, DAD)


def test_the_sweep_is_bounded_and_comes_round_to_every_rider(world, monkeypatch):
    _on(monkeypatch)
    responsibility(world)
    world.student_profiles.insert_one({"id": "sp_bt2", "barn_id": BARN, "minor_status": "adult", "display_name": "Sky"})
    world.guardian_links.insert_one({"id": "gl_bt2", "barn_id": BARN, "student_profile_id": "sp_bt2",
                                     "guardian_user_id": DAD, "status": "active", "version": 1})
    first = _run(world, lambda m: bt.sweep(m, limit=1))
    second = _run(world, lambda m: bt.sweep(m, limit=1))
    assert first["checked"] == second["checked"] == 1
    assert _ended(world, MUM) and _ended(world, DAD)             # one pass reached Robin, whichever came first
    assert world.guardian_links.find_one({"id": "gl_bt2"})["status"] == "active"   # Sky took over nothing


def test_the_sweep_counts_a_failed_read_and_comes_back_to_it_first(world, monkeypatch):
    """Robin's read fails and isn't marked asked; Ash's succeeds and is. The next pass of one comes back to Robin,
    though Ash's id sorts first."""
    _on(monkeypatch)
    responsibility(world)
    world.student_profiles.insert_one({"id": "sp_ash", "barn_id": BARN, "minor_status": "adult", "display_name": "Ash"})
    world.guardian_links.insert_one({"id": "gl_ash", "barn_id": BARN, "student_profile_id": "sp_ash",
                                     "guardian_user_id": DAD, "status": "active", "version": 1})
    real = rider_billing.guardian_stops

    async def broken_for_robin(db, barn_id, student, guardian_user_id):
        if student["id"] == PROFILE:
            raise ConnectionError("billing read failed")
        return await real(db, barn_id, student, guardian_user_id)

    monkeypatch.setattr(rider_billing, "guardian_stops", broken_for_robin)
    first = _run(world, lambda m: bt.sweep(m))
    assert (first["checked"], first["unknown"], first["ended"]) == (2, 1, 0)
    monkeypatch.setattr(rider_billing, "guardian_stops", real)
    assert _run(world, lambda m: bt.sweep(m, limit=1))["ended"] == 2
    assert _ended(world, MUM) and _ended(world, DAD)


def test_a_pass_reaches_an_adult_rider_however_many_minors_have_links(world, monkeypatch):
    """The lead on #2307, 8061504833: only adult riders' profiles take a place in a pass; an unknown age counts as a
    minor. The minors' ids sort ahead of the rider's, so a pass that counted them would never reach the rider."""
    _on(monkeypatch)
    responsibility(world)
    for n, status in enumerate(["minor_13_to_17", "under_13", None]):
        world.student_profiles.insert_one({"id": f"sp_aa_minor{n}", "barn_id": BARN, "minor_status": status,
                                           "display_name": f"Kid {n}"})
        world.guardian_links.insert_one({"id": f"gl_aa_minor{n}", "barn_id": BARN, "guardian_user_id": MUM,
                                         "student_profile_id": f"sp_aa_minor{n}", "status": "active", "version": 1})
    counts = _run(world, lambda m: bt.sweep(m, limit=2))
    assert (counts["checked"], counts["ended"]) == (1, 2)
    assert _ended(world, MUM) and _ended(world, DAD)


def test_with_the_switch_off_the_sweep_does_nothing(world, monkeypatch):
    monkeypatch.delenv(bt.ENV_VAR, raising=False)
    responsibility(world)
    assert _run(world, lambda m: bt.sweep(m)) == {}
    assert _link(world, MUM)["status"] == "active"
