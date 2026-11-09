"""Founder item 11c, PR C2: in-app notices for a training hand-over (core.handover_notices).

Real app and MongoDB, on the hand-over fixtures (h1, "Apple", runs in trainer_tp's program; the target is trainer_2's
"Jumping program"). Each test reads the notices a hand-over leaves, who they reach and in what words.
"""
from __future__ import annotations

import pytest

from core import handover_notices as hn
from tests.test_training_enrollment_handover import _hand, _passed, _row, _trainer, running, switch  # noqa: F401
from tests.test_training_programs import BARN, ROLES, code, db, decide, h, ok, on, person, program, propose  # noqa: F401


def _told(db, op):
    return {r["user_id"]: r for r in db.notifications.find({"event_type": f"training_handover.{op}"}, {"_id": 0})}


def _words(key, new, horse="Apple", program="Jumping program"):
    title, summary = hn.TEXTS[key]
    words = {"horse": horse, "program": program, "date": hn._day(new["effective_from"])}
    return title.format(**words), summary.format(**words)


def _reads(row, key, new, link, **words):
    assert (row["title"], row["summary"]) == _words(key, new, **words), row
    assert row.get("link") == link and row["barn_id"] == BARN and row["category"] == "training"


def _owes_nothing(db, enrollment_id):
    assert not _row(db, enrollment_id).get("notice_outbox")


def _sweep(db, **kwargs):
    """Run the background retry against this test's database."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hn.sweep(mongo[db.name], **kwargs)
        finally:
            mongo.close()
    return asyncio.run(run())


# ---------------------------------------------------------------- sent

def test_the_owners_hand_over_asks_the_receiving_trainer_and_tells_the_old_one(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    told = _told(db, "sent")
    assert set(told) == {"trainer_2", "trainer_tp"}   # never the owner who sent it
    _reads(told["trainer_2"], "act_trainer", new, "/horses/h1")
    _reads(told["trainer_tp"], "proposed", new, "/horses/h1")
    assert told["trainer_2"]["id"] == f"handover-{new['id']}-sent-{new['id']}-trainer_2"
    _owes_nothing(db, new["id"])
    ok(_hand(client, old, target, "owner_tp"))   # an exact replay owes nothing more
    assert db.notifications.count_documents({"event_type": "training_handover.sent"}) == 2


def test_the_old_trainers_hand_over_asks_the_owner_and_the_receiving_trainer(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    told = _told(db, "sent")
    assert set(told) == {"owner_tp", "trainer_2"}
    _reads(told["owner_tp"], "act_owner", new, "/owner/horses/h1")
    _reads(told["trainer_2"], "act_trainer", new, "/horses/h1")


def test_a_co_owner_is_told_not_asked_when_the_owner_side_sent_it(client, db, running):
    old, target = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["owner_other"]}})   # owns it with owner_tp
    new = ok(_hand(client, old, target, "owner_tp"))["to"]   # the owner side agreed by sending
    told = _told(db, "sent")
    assert set(told) == {"owner_other", "trainer_2", "trainer_tp"}
    _reads(told["owner_other"], "proposed", new, "/owner/horses/h1")


def test_a_trainer_moving_it_to_their_own_program_asks_only_the_owner(client, db, running):
    old, _ = running
    mine = ok(program(client, rid="tp-prog-mine", name="Second program"))
    new = ok(_hand(client, old, mine, "trainer_tp"))["to"]
    told = _told(db, "sent")
    assert set(told) == {"owner_tp"}
    _reads(told["owner_tp"], "act_owner", new, "/owner/horses/h1", program="Second program")


# ---------------------------------------------------------------- finished, declined

def test_finishing_tells_everyone_but_whoever_finished_it_and_a_half_acceptance_tells_no_one(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    halfway = ok(decide(client, new, rid="tp-dec-ho"))
    assert db.notifications.count_documents({"event_type": {"$ne": "training_handover.sent"}}) == 0
    ok(_trainer(client, halfway))
    told = _told(db, "handed_over")
    assert set(told) == {"owner_tp", "trainer_tp"}
    _reads(told["owner_tp"], "handed_over", new, "/owner/horses/h1")
    _reads(told["trainer_tp"], "handed_over", new, "/horses/h1")
    _owes_nothing(db, new["id"])


def test_a_hand_over_finished_at_once_tells_the_others_it_is_done(client, db, running):
    old, target = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_2"]}})   # both sides at once
    new = ok(_hand(client, old, target, "trainer_2"))["to"]
    assert new["state"] == "accepted" and not _told(db, "sent")
    told = _told(db, "handed_over")
    assert set(told) == {"owner_tp", "trainer_tp"}
    _reads(told["owner_tp"], "handed_over", new, "/owner/horses/h1")


@pytest.mark.parametrize("by", ["owner", "trainer"])
def test_a_decline_tells_the_others(client, db, running, by):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    ok(decide(client, new, decision="decline", rid="tp-dec-no") if by == "owner"
       else _trainer(client, new, decision="decline", rid="tp-hd-no"))
    told = _told(db, "declined")
    assert set(told) == ({"trainer_2", "trainer_tp"} if by == "owner" else {"owner_tp", "trainer_tp"})
    for uid, row in told.items():
        _reads(row, "declined", new, "/owner/horses/h1" if uid == "owner_tp" else "/horses/h1")
    _owes_nothing(db, new["id"])


def test_a_plain_proposal_owes_no_hand_over_notice(client, db, switch):
    enr = ok(propose(client, ok(program(client))))
    ok(decide(client, enr, decision="decline"))
    assert db.notifications.count_documents({"event_type": {"$regex": "^training_handover"}}) == 0
    assert not _row(db, enr["id"]).get("notice_outbox")


# ---------------------------------------------------------------- who may be asked

def test_a_trainer_who_no_longer_works_here_is_not_told(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"barn_id": "barn_tp_other"}})   # left for another barn
    ok(_trainer(client, ok(decide(client, new, rid="tp-dec-ho"))))
    assert set(_told(db, "handed_over")) == {"owner_tp"}


def test_a_suspended_trainer_and_a_closed_owner_are_not_told(client, db, running):
    old, target = running
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    db.users.update_one({"id": "owner_tp"}, {"$set": {"account_status": "closed"}})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["owner_other"]}})
    ok(_hand(client, old, target, "owner_other"))
    assert set(_told(db, "sent")) == {"trainer_2"}


def _kid_horse(client, db, person):
    person("kid_tp", "horse_owner", minor_status="minor_13_to_17")
    person("parent_tp", "parent")
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_tp", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_tp"),
                         json={"guardian_user_id": "parent_tp", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    # Accepted while an adult owned it, then made the minor's: the order a sale or gift to a young rider takes.
    db.horses.insert_one({"id": "h4", "barn_id": BARN, "name": "Dapple", "owner_id": "owner_tp"})
    old = ok(decide(client, ok(propose(client, ok(program(client)), horse="h4"))))
    db.horses.update_one({"id": "h4"}, {"$set": {"owner_id": "kid_tp"}})
    return old, ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))


def test_a_closed_minor_owners_guardian_is_still_asked_since_they_still_act_for_them(client, db, switch, person):
    old, target = _kid_horse(client, db, person)
    db.users.update_one({"id": "kid_tp"}, {"$set": {"account_status": "closed"}})
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    told = _told(db, "sent")
    assert set(told) == {"parent_tp", "trainer_2"}   # never the closed account itself
    assert (told["parent_tp"]["title"], told["parent_tp"]["summary"]) == hn.GUARDIAN_ACTS
    assert told["parent_tp"]["link"] == "/owner/horses/h4"
    # ...and the guardian can indeed act for them: their acceptance stands.
    assert ok(decide(client, new, rid="tp-dec-parent", user="parent_tp"))["owner_accepted_at"]


def test_a_guardian_who_is_not_current_is_not_told(client, db, switch, person):
    old, target = _kid_horse(client, db, person)
    db.users.update_one({"id": "parent_tp"}, {"$set": {"account_status": "closed"}})
    ok(_hand(client, old, target, "trainer_tp"))
    assert "parent_tp" not in _told(db, "sent")


def test_a_minor_owner_is_told_and_only_their_guardian_is_asked(client, db, switch, person):
    old, target = _kid_horse(client, db, person)
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    told = _told(db, "sent")
    assert set(told) == {"kid_tp", "parent_tp", "trainer_2"}
    _reads(told["kid_tp"], "proposed", new, "/owner/horses/h4", horse="Dapple")   # a minor can't accept, so isn't asked
    assert (told["parent_tp"]["title"], told["parent_tp"]["summary"]) == hn.GUARDIAN_ACTS
    assert told["parent_tp"]["link"] == "/owner/horses/h4"
    _reads(told["trainer_2"], "act_trainer", new, "/horses/h4", horse="Dapple")


def test_a_guardian_told_of_what_needs_nothing_from_them_reads_the_general_guardian_notice(client, db, switch, person):
    from core.hlc_notices import GUARDIAN_TEXT
    old, target = _kid_horse(client, db, person)
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    ok(_trainer(client, ok(decide(client, new, rid="tp-dec-parent", user="parent_tp"))))   # the guardian accepts for them
    told = _told(db, "handed_over")
    assert set(told) == {"kid_tp", "parent_tp", "trainer_tp"}
    assert (told["parent_tp"]["title"], told["parent_tp"]["summary"]) == GUARDIAN_TEXT and "link" not in told["parent_tp"]
    _reads(told["kid_tp"], "handed_over", new, "/owner/horses/h4", horse="Dapple")


def test_the_owner_now_is_asked_when_the_agreement_it_held_has_lapsed(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_other"}})   # sold
    waiting = ok(_trainer(client, new))
    told = _told(db, "owner_needed")
    assert set(told) == {"owner_other"}   # not the old owner, nor the trainer it moves from
    _reads(told["owner_other"], "act_owner", new, "/owner/horses/h1")
    assert told["owner_other"]["id"] == f"handover-{new['id']}-owner_needed-v{new['version']}-owner_other"
    ok(decide(client, waiting, rid="tp-dec-new-owner", user="owner_other"))
    assert set(_told(db, "handed_over")) == {"trainer_2", "trainer_tp"}


def test_an_owner_whose_membership_here_ended_is_told_not_asked(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    # Since agreeing, their home barn is elsewhere and their facility membership here is suspended: a request they
    # made here would be refused, so their agreement lapses and they aren't asked to give it again.
    db.users.update_one({"id": "owner_tp"}, {"$set": {"barn_id": "barn_tp_other"}})
    db.account_memberships.insert_one({"id": "m_ho", "user_id": "owner_tp", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "membership_status": "active", "source": "invite",
                                       "role": "horse_owner", "role_status": "suspended"})
    ok(_trainer(client, new))
    assert set(_told(db, "owner_needed")) == {"owner_tp"}
    row = _told(db, "owner_needed")["owner_tp"]
    title, summary = _words("proposed", new)
    # Their home barn is elsewhere now, so the one notice writer names this barn (in_app_notices._named).
    assert (row["title"], row["summary"]) == (f"TP Barn: {title}", f"TP Barn: {summary}")


# ---------------------------------------------------------------- closed once the start passed (L3)

@pytest.mark.parametrize("sender", ["owner_tp", "trainer_tp"])
def test_a_hand_over_closed_for_a_passed_start_tells_the_others_and_asks_its_sender_to_send_again(
        client, db, running, monkeypatch, sender):
    old, target = running
    new = ok(_hand(client, old, target, sender))["to"]
    _passed(monkeypatch)
    refused = _trainer(client, new, rid="tp-hd-late")   # refused, so the retry job delivers the close
    assert code(refused) == "start_passed" and not _told(db, "closed")
    assert _sweep(db)["sent"] == 2
    told = _told(db, "closed")
    other = "trainer_tp" if sender == "owner_tp" else "owner_tp"
    assert set(told) == {sender, other}   # not the receiving trainer, whose request closed it
    _reads(told[sender], "closed_resend", new, "/owner/horses/h1" if sender == "owner_tp" else "/horses/h1")
    _reads(told[other], "closed_start", new, "/owner/horses/h1" if other == "owner_tp" else "/horses/h1")
    assert told[sender]["id"] == f"handover-{new['id']}-closed-start-{sender}"
    _owes_nothing(db, new["id"])


def test_a_sender_who_closes_their_own_stale_hand_over_by_sending_again_is_not_told(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    _passed(monkeypatch, today="2099-01-05")
    ok(_hand(client, old, target, "owner_tp", rid="tp-ho-again", effective_from="2099-02-01"))
    _sweep(db)
    told = _told(db, "closed")
    assert set(told) == {"trainer_2", "trainer_tp"}
    _reads(told["trainer_2"], "closed_start", new, "/horses/h1")


def test_a_proposal_that_takes_the_place_tells_the_sender_without_asking_them_to_send_again(client, db, running,
                                                                                            monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    _passed(monkeypatch, today="2099-01-05")
    ok(propose(client, target, rid="tp-enr-plain", user="trainer_2", effective_from="2099-02-01"))
    _sweep(db)
    told = _told(db, "closed")
    assert set(told) == {"owner_tp", "trainer_tp"}   # not the proposer
    _reads(told["owner_tp"], "closed_start", new, "/owner/horses/h1")   # the place is taken: sending again would fail
    _owes_nothing(db, new["id"])


def test_a_trainer_sender_who_moved_barns_is_not_told_to_send_again(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"barn_id": "barn_tp_other"}})   # a trainer at another barn now
    _passed(monkeypatch)
    _trainer(client, new, rid="tp-hd-late")
    _sweep(db)
    told = _told(db, "closed")
    assert set(told) == {"owner_tp"}   # not the trainer who left, by any role
    _reads(told["owner_tp"], "closed_start", new, "/owner/horses/h1")


def test_ending_a_waiting_hand_over_tells_the_others_it_was_withdrawn(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    ok(client.post(f"/api/training-enrollments/{new['id']}/end", headers=h("owner_tp"), json={
        "request_id": "tp-end-ho", "version": new["version"], "effective_to": new["effective_from"],
        "reason": "Not now"}))
    told = _told(db, "closed")   # delivered by the end route
    assert set(told) == {"trainer_2", "trainer_tp"}
    _reads(told["trainer_2"], "closed_withdrawn", new, "/horses/h1")
    assert told["trainer_2"]["id"] == f"handover-{new['id']}-closed-withdrawn-trainer_2"
    _owes_nothing(db, new["id"])


@pytest.mark.parametrize("why", ["sold", "handover_off", "programs_off"])
def test_a_sender_who_can_no_longer_send_is_not_told_to(client, db, running, monkeypatch, why):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    if why == "sold":
        db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_other"}})
    _passed(monkeypatch)
    _trainer(client, new, rid="tp-hd-late")
    # Switched off after the close, before the retry job delivers it: either way "send it again" would answer 404.
    if why == "handover_off":
        monkeypatch.setenv("TRAINING_FEATURES", "programs")
    elif why == "programs_off":
        monkeypatch.setenv("TRAINING_FEATURES", "enrollment_handover")
    _sweep(db)
    told = _told(db, "closed")
    assert all(row["title"] and "Send it again" not in row["summary"] for row in told.values())
    if why == "sold":
        assert set(told) == {"owner_other", "trainer_tp"}   # the owner now, told; the seller isn't
    else:
        _reads(told["owner_tp"], "closed_start", new, "/owner/horses/h1")


# ---------------------------------------------------------------- closed because the old training stopped

def test_finishing_one_hand_over_tells_those_waiting_on_another_that_it_closed(client, db, running):
    old, target = running
    waiting = ok(_hand(client, old, target, "trainer_tp"))["to"]
    third = ok(program(client, rid="tp-prog-c", user="trainer_2", name="Hacking program"))
    other = ok(_hand(client, old, third, "owner_tp", rid="tp-ho-owner"))["to"]
    ok(_trainer(client, other, rid="tp-hd-other"))   # finishes the other; the waiting one closes with it
    _sweep(db)
    told = {u: r for u, r in _told(db, "closed").items()}
    assert set(told) == {"owner_tp", "trainer_tp"}   # trainer_2 finished it
    _reads(told["owner_tp"], "closed_source", waiting, "/owner/horses/h1")
    assert told["owner_tp"]["event_id"] == waiting["id"]


def test_ending_the_old_training_tells_those_waiting_on_its_hand_over(client, db, running):
    old, target = running
    waiting = ok(_hand(client, old, target, "trainer_tp"))["to"]
    ok(client.post(f"/api/training-enrollments/{old['id']}/end", headers=h("owner_tp"), json={
        "request_id": "tp-end-old", "version": old["version"], "effective_to": "2098-12-31", "reason": "Season over"}))
    _sweep(db)
    told = _told(db, "closed")
    assert set(told) == {"trainer_2", "trainer_tp"}   # not the owner who ended it
    _reads(told["trainer_2"], "closed_source", waiting, "/horses/h1")


# ---------------------------------------------------------------- asked only while they can act

def _failing_writes(monkeypatch):
    from core import in_app_notices
    real = in_app_notices.update_one

    async def failing(*args, **kwargs):
        raise RuntimeError("notifications unavailable")
    monkeypatch.setattr(in_app_notices, "update_one", failing)
    return lambda: monkeypatch.setattr(in_app_notices, "update_one", real)


def test_a_side_that_agreed_before_a_late_delivery_is_not_asked(client, db, running, monkeypatch):
    old, target = running
    restore = _failing_writes(monkeypatch)
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]   # its "sent" notices fail, so stay owed
    restore()
    ok(_trainer(client, new))   # the receiving trainer agrees; their route delivers what is owed
    told = _told(db, "sent")
    _reads(told["trainer_2"], "proposed", new, "/horses/h1")   # told, not asked: they have agreed
    _reads(told["owner_tp"], "act_owner", new, "/owner/horses/h1")


def test_a_receiving_trainer_without_a_trainer_role_here_is_told_not_asked(client, db, running, monkeypatch):
    old, target = running
    restore = _failing_writes(monkeypatch)
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    restore()
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role": "groom"}})   # still works here, can't accept
    _sweep(db)
    _reads(_told(db, "sent")["trainer_2"], "proposed", new, "/horses/h1")


def test_a_route_that_drains_the_outbox_clears_the_retry_stamp(client, db, running, monkeypatch):
    old, target = running
    restore = _failing_writes(monkeypatch)
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert _sweep(db)["failed"] == 1 and _row(db, new["id"]).get(hn.TRIED)
    restore()
    ok(decide(client, new, decision="decline", rid="tp-dec-no"))   # the route delivers (and drops the stale "sent")
    _owes_nothing(db, new["id"])
    assert not _row(db, new["id"]).get(hn.TRIED)


# ---------------------------------------------------------------- owed, retried, dropped

def test_a_notice_that_cannot_be_written_stays_owed_and_the_sweep_sends_it_once(client, db, running, monkeypatch):
    from core import in_app_notices
    old, target = running
    real = in_app_notices.update_one

    async def failing(*args, **kwargs):
        raise RuntimeError("notifications unavailable")
    monkeypatch.setattr(in_app_notices, "update_one", failing)
    new = ok(_hand(client, old, target, "owner_tp"))["to"]   # the hand-over stands
    assert not _told(db, "sent") and _row(db, new["id"])["notice_outbox"][0]["op"] == "sent"
    first = _sweep(db)
    assert first["failed"] == 1 and first["owed"] == 1 and first["stuck"] == 0
    assert _row(db, new["id"]).get(hn.TRIED)
    assert _sweep(db)["stuck"] == 1   # still owed after an earlier try: shows in readiness
    monkeypatch.setattr(in_app_notices, "update_one", real)
    assert _sweep(db)["sent"] == 2 and set(_told(db, "sent")) == {"trainer_2", "trainer_tp"}
    _owes_nothing(db, new["id"])
    assert not _row(db, new["id"]).get(hn.TRIED)
    assert _sweep(db)["rows"] == 0


def test_a_sent_notice_still_owed_once_the_hand_over_is_decided_is_dropped(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    stale = hn.entry(hn.SENT, "again", "trainer_tp", ("owner",))
    db.training_enrollments.update_one({"id": new["id"]}, {"$set": {"state": "declined"}, "$push": {"notice_outbox": stale}})
    assert _sweep(db)["sent"] == 0
    assert db.notifications.find_one({"id": f"handover-{new['id']}-sent-again-owner_tp"}) is None
    _owes_nothing(db, new["id"])


def test_an_unreadable_entry_is_dropped_rather_than_kept_for_ever(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    db.training_enrollments.update_one({"id": new["id"]}, {"$push": {"notice_outbox": {"op": "unknown", "ref": "x"}}})
    assert _sweep(db)["sent"] == 0
    _owes_nothing(db, new["id"])


def test_the_owner_never_sees_the_outbox(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    db.training_enrollments.update_one({"id": new["id"]}, {"$push": {"notice_outbox": hn.entry(hn.SENT, "x", None)}})
    items = ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]
    assert all("notice_outbox" not in item for item in items)
