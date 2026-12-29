"""FF-24-R003: the person who raised a restock request is told, in the app and by email, when it is declined or
cancelled, with the reason as written (core/restock_notices.py). So is everyone whose request was combined into it, in
the same words and under the same rules. Real app, real dispatcher, MongoDB."""
from __future__ import annotations

import asyncio
import os
import pathlib
import re

import pytest

import notifications as N
from core import restock_notices
from core.auth import create_token
from core.mongo import mongo_client_kwargs
from core.notification_links import with_link

BARN = "barn_rstn"
ROOT = "/api/restock-requests"
MGR, MGR2, GROOM = ("mgr_rstn", "barn_manager"), ("mgr2_rstn", "barn_manager"), ("groom_rstn", "groom")
REASON = "Already have <b>two</b>\n  spares in the tack room"
ONE_LINE = "Already have <b>two</b> spares in the tack room"


def h(user, role):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "restock_requests")

    async def idle(*_args, **_kwargs):
        return 0
    # The app's background dispatcher (notifications.start_dispatcher, every POLL_INTERVAL_SECONDS) would otherwise
    # take an event between the decision and the test's own dispatch, with the configured mailer, not the recording one.
    monkeypatch.setattr(N, "drain_once", idle)
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Notice Barn", "status": "active"})
    for uid, role in (MGR, MGR2, GROOM):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    return db


def raise_(client, by, rid="rstn-req-0001", item="Broom"):
    made = client.post(ROOT, headers=h(*by), json={"request_id": rid, "kind": "equipment", "item_label": item})
    assert made.status_code == 200, made.text
    return made.json()


def act(client, row, action, by=MGR, **extra):
    return client.post(f"{ROOT}/{row['id']}/actions", headers=h(*by),
                       json={"action": action, "version": row["version"], **extra})


def combine(client, row, into):
    combined = act(client, row, "combine", into_id=into["id"])
    assert combined.status_code == 200 and combined.json()["status"] == "combined", combined.text
    return combined.json()


HOW = ["raised", "combined"]


def decline_the_groom_s(client, db, how):
    """MGR declines the groom's request: the one the groom raised, or the one theirs was combined into (MGR2's). Either
    way the groom has an event of their own, so a test that finds them told nothing shows the dispatcher held it."""
    row = raise_(client, GROOM)
    if how == "combined":
        into = raise_(client, MGR2, "rstn-req-0002")
        combine(client, row, into)
        row = into
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    assert db.task_events.count_documents({"recipient_user_ids": GROOM[0]}) == 1


def not_mgr2(sent):
    """The emails other than MGR2's own, which a combined case also sends (MGR2 raised the request declined)."""
    return [e for e in sent if e["to"] != f"{MGR2[0]}@example.test"]


def run(scenario):
    """Run ``scenario(mdb)`` against the app's database through Motor, as the dispatcher reads it."""
    from motor.motor_asyncio import AsyncIOMotorClient
    url = os.environ.get("MONGO_URL", "mongodb://localhost:27017")

    async def go():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(url))
        try:
            return await scenario(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(go())


def dispatch(sent):
    """Dispatch every waiting event once, with a mailer that records each send."""
    def send(**kwargs):
        sent.append(kwargs)
        return {"id": f"msg-{len(sent)}"}

    async def scenario(mdb):
        for row in await mdb.task_events.find({"dispatched_at": {"$exists": False}}, {"_id": 0, "id": 1}).to_list(None):
            await N.dispatch_now(mdb, row["id"], mailer={"send": send})
    run(scenario)


def bells(db, uid):
    return list(db.notifications.find({"user_id": uid}, {"_id": 0}))


def only(rows):
    """The one row a test expects, by an assert, so a fault that leaves none or several fails the test here."""
    assert len(rows) == 1, rows
    return rows[0]


def test_a_declined_request_tells_the_requester_in_the_bell_and_by_email_with_the_reason(client, db):
    row = raise_(client, MGR2)
    declined = act(client, row, "decline", reason=REASON)
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    events = list(db.task_events.find({"event_type": "restock_request.declined"}, {"_id": 0}))
    assert [e["recipient_user_ids"] for e in events] == [[MGR2[0]]]
    sent = []
    dispatch(sent)
    bell = only(bells(db, MGR2[0]))
    assert bell["title"] == "Restock Request Declined"
    assert bell["summary"] == f"Your request for Broom was declined. Reason: {ONE_LINE}"
    linked = with_link(bell, {"id": MGR2[0], "role": "barn_manager"})
    assert (linked["link"], linked["link_label"]) == ("/inventory", "Open Inventory")
    assert bells(db, MGR[0]) == []   # the person who decided is not told
    email = only(sent)
    assert email["to"] == f"{MGR2[0]}@example.test"
    assert email["subject"] == f"EquineSync · {bell['summary']}"
    assert "Already have &lt;b&gt;two&lt;/b&gt; spares" in email["html"] and "<b>two</b>" not in email["html"]
    assert bell["summary"] in email["text"]


def test_a_cancelled_order_tells_the_groom_who_raised_it_without_a_link_they_cannot_open(client, db):
    row = raise_(client, GROOM)
    row = act(client, row, "approve").json()
    assert db.task_events.count_documents({}) == 0   # an approval tells no one here
    row = act(client, row, "order").json()
    assert act(client, row, "cancel", reason="Backordered until March").status_code == 200
    sent = []
    dispatch(sent)
    bell = only(bells(db, GROOM[0]))
    assert bell["title"] == "Restock Request Cancelled"
    assert bell["summary"] == "Your request for Broom was cancelled. Reason: Backordered until March"
    assert "link" not in with_link(bell, {"id": GROOM[0], "role": "groom"})
    assert [e["to"] for e in sent] == [f"{GROOM[0]}@example.test"]


def test_nobody_is_told_about_a_decision_on_their_own_request(client, db):
    row = raise_(client, MGR)
    assert act(client, row, "decline", reason="Not needed after all").status_code == 200
    assert db.task_events.count_documents({}) == 0


GROOM2 = ("groom2_rstn", "groom")


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_everyone_whose_request_was_combined_into_a_closed_one_is_told_in_the_same_words(client, db, action):
    """A request combined into another is part of it. When that one is declined or cancelled, each person whose request
    was combined into it, directly or through another combined request, gets the notice its requester gets, word for
    word: one each, however many of their requests it holds, and none for the person who decided."""
    db.users.insert_one({"id": GROOM2[0], "email": f"{GROOM2[0]}@example.test", "full_name": GROOM2[0], "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    main = raise_(client, MGR2)
    if action == "cancel":
        main = act(client, main, "approve").json()
    through = raise_(client, GROOM, "rstn-req-0002", item="Push broom")
    combine(client, raise_(client, GROOM2, "rstn-req-0003", item="Stable broom"), through)   # into the groom's,
    combine(client, through, main)                                                             # then into the main one
    combine(client, raise_(client, MGR2, "rstn-req-0004"), main)   # the requester's own second request
    combine(client, raise_(client, MGR, "rstn-req-0005"), main)    # the decider's
    main = db.restock_requests.find_one({"id": main["id"]}, {"_id": 0})
    assert act(client, main, action, reason=REASON).status_code == 200
    events = {e["recipient_user_ids"][0]: e["id"] for e in db.task_events.find({}, {"_id": 0})}
    assert events == {uid: restock_notices.event_id(main["id"], action, uid) for uid in (MGR2[0], GROOM[0], GROOM2[0])}
    sent = []
    dispatch(sent)
    said = "declined" if action == "decline" else "cancelled"
    words = f"Your request for Broom was {said}. Reason: {ONE_LINE}"
    for uid in (MGR2[0], GROOM[0], GROOM2[0]):
        bell = only(bells(db, uid))
        assert (bell["title"], bell["summary"]) == (restock_notices.TITLES[action], words)
    assert bells(db, MGR[0]) == []
    assert sorted(e["to"] for e in sent) == sorted(f"{uid}@example.test" for uid in (MGR2[0], GROOM[0], GROOM2[0]))
    assert {e["subject"] for e in sent} == {f"EquineSync · {words}"}


def test_a_request_combined_into_another_that_is_still_open_is_not_told(client, db):
    main = raise_(client, MGR2)
    combine(client, raise_(client, GROOM, "rstn-req-0002"), raise_(client, MGR2, "rstn-req-0003"))
    assert act(client, main, "decline", reason="Duplicate").status_code == 200
    assert [e["recipient_user_ids"] for e in db.task_events.find({}, {"_id": 0})] == [[MGR2[0]]]


def test_a_decision_on_one_s_own_request_still_tells_those_whose_requests_were_combined_into_it(client, db):
    main = raise_(client, MGR)
    combine(client, raise_(client, GROOM, "rstn-req-0002"), main)
    assert act(client, main, "decline", reason="Duplicate").status_code == 200   # MGR declines their own request
    sent = []
    dispatch(sent)
    assert len(bells(db, GROOM[0])) == 1 and bells(db, MGR[0]) == []
    assert [e["to"] for e in sent] == [f"{GROOM[0]}@example.test"]


def test_when_the_combined_requests_cannot_be_read_the_requester_is_still_told(client, db, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("combined requests unavailable")
    monkeypatch.setattr(restock_notices, "combined_requesters", broken)
    main = raise_(client, MGR2)
    combine(client, raise_(client, GROOM, "rstn-req-0002"), main)
    assert act(client, main, "decline", reason="Duplicate").status_code == 200
    assert [e["recipient_user_ids"] for e in db.task_events.find({}, {"_id": 0})] == [[MGR2[0]]]


def test_a_combine_undone_before_the_notice_is_sent_tells_that_person_nothing(client, db):
    """restock_requests.act undoes a combine whose target closed meanwhile. If the decision read that request while it
    was still combined, the dispatcher, which asks again when it sends, does not tell its requester."""
    main = raise_(client, MGR2)
    theirs = combine(client, raise_(client, GROOM, "rstn-req-0002"), main)
    assert act(client, main, "decline", reason="Duplicate").status_code == 200
    assert db.task_events.count_documents({"recipient_user_ids": GROOM[0]}) == 1   # written while it was combined
    # What the undo leaves (restock_requests.act, combine_target_closed): the status before, and no combined_into.
    db.restock_requests.update_one({"id": theirs["id"]}, {"$set": {"status": "requested", "combined_into": None},
                                                          "$inc": {"version": 1},
                                                          "$push": {"history": {"action": "combine_undone"}}})
    sent = []
    dispatch(sent)
    assert bells(db, GROOM[0]) == [] and len(bells(db, MGR2[0])) == 1
    assert [e["to"] for e in sent] == [f"{MGR2[0]}@example.test"]


def test_a_notice_that_cannot_be_written_for_one_person_is_still_written_for_the_others(client, db):
    main = raise_(client, MGR2)
    combine(client, raise_(client, GROOM, "rstn-req-0002"), main)
    assert act(client, main, "decline", reason="Duplicate").status_code == 200
    saved = db.restock_requests.find_one({"id": main["id"]}, {"_id": 0})
    db.task_events.delete_many({})
    refused = restock_notices.event_id(saved["id"], "decline", MGR2[0])

    async def scenario(mdb):
        class Events:
            async def update_one(self, selector, *args, **kwargs):
                if selector["_id"] == refused:
                    raise RuntimeError("write refused")
                return await mdb.task_events.update_one(selector, *args, **kwargs)

        class Db:
            task_events = Events()

            def __getitem__(self, name):
                return mdb[name]
        try:
            return await restock_notices.emit_closed(Db(), saved, "decline", {"id": MGR[0]})
        except Exception as error:   # it never raises: an error here is the answer, and the assert below says so
            return error
    assert run(scenario) == [restock_notices.event_id(saved["id"], "decline", GROOM[0])]
    assert [e["recipient_user_ids"] for e in db.task_events.find({}, {"_id": 0})] == [[GROOM[0]]]


def test_one_decision_is_one_notice_and_one_email_however_often_it_is_written_or_sent(client, db, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")   # the delivery ledger, which makes a second pass safe
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    saved = db.restock_requests.find_one({"id": row["id"]}, {"_id": 0})

    async def again(mdb):
        return [await restock_notices.emit_closed(mdb, saved, "decline", {"id": MGR[0]}) for _ in range(2)]
    first, second = run(again)
    assert first == second == [restock_notices.event_id(row["id"], "decline", MGR2[0])]
    assert db.task_events.count_documents({}) == 1
    sent = []
    dispatch(sent)
    # A second pass over the same event (a retry after a lost claim, say) finds the bell and the email already sent.
    db.task_events.update_many({}, {"$unset": {"dispatched_at": "", "inbox_delivered_at": ""}})
    dispatch(sent)
    assert len(bells(db, MGR2[0])) == 1 and len(sent) == 1


def test_the_dispatcher_never_tells_the_person_who_made_the_decision(client, db):
    """emit_closed writes no event for a decision on one's own request; the dispatcher also leaves the decider out of
    an event that names them, however it was written."""
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    db.task_events.update_many({}, {"$set": {"actor_user_id": MGR2[0]}})
    sent = []
    dispatch(sent)
    assert bells(db, MGR2[0]) == [] and sent == []


def test_the_notice_is_kept_out_of_staff_activity(client, db):
    """Its own tenant, as message and owner-update notices have: the task engine's default-tenant readers (staff
    activity, the task analytics) never list it."""
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    event = only(list(db.task_events.find({}, {"_id": 0, "tenant_id": 1})))
    assert event["tenant_id"] == restock_notices.TENANT != "default"
    activity = client.get(f"/api/staff/{MGR[0]}/activity", headers=h(*MGR))
    assert activity.status_code == 200 and activity.json()["items"] == []


def test_a_requester_from_another_barn_is_told_which_barn_it_is_about(client, db):
    """The bell row names the request's barn, so someone who works there as a second barn reads which one."""
    db.barns.insert_one({"id": "home_rstn", "name": "Home Barn", "status": "active"})
    db.users.insert_one({"id": "guest_rstn", "email": "guest_rstn@example.test", "full_name": "guest_rstn",
                         "role": "rider", "barn_id": "home_rstn", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": "m-rstn", "user_id": "guest_rstn", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "membership_status": "active", "source": "invite",
                                       "role": "groom"})
    row = raise_(client, MGR2)
    db.restock_requests.update_one({"id": row["id"]}, {"$set": {"requested_by.user_id": "guest_rstn"}})
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    sent = []
    dispatch(sent)
    bell = only(bells(db, "guest_rstn"))
    assert bell.get("barn_id") == BARN
    assert bell["title"] == "Notice Barn: Restock Request Declined"
    assert bell["summary"] == "Notice Barn: Your request for Broom was declined. Reason: Duplicate"


def test_email_off_sends_only_the_bell_and_a_rule_for_this_notice_still_decides(client, db):
    db.notification_preferences.insert_one({"user_id": MGR2[0], "email_enabled": False})
    db.notification_preferences.insert_one({"user_id": GROOM[0], "inbox_rules": {"restock_request.declined": []}})
    for by, rid in ((MGR2, "rstn-req-0001"), (GROOM, "rstn-req-0002")):
        assert act(client, raise_(client, by, rid), "decline", reason="No budget").status_code == 200
    sent = []
    dispatch(sent)
    assert len(bells(db, MGR2[0])) == 1 and bells(db, GROOM[0]) == []
    assert [e["to"] for e in sent] == [f"{GROOM[0]}@example.test"]


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("change", [{"account_status": "suspended"}, {"role": "owner"}],
                         ids=["account-suspended", "role-cannot-raise-requests"])
def test_a_requester_who_left_the_barn_or_can_no_longer_raise_requests_is_not_told(client, db, change, how):
    decline_the_groom_s(client, db, how)
    db.users.update_one({"id": GROOM[0]}, {"$set": change})
    sent = []
    dispatch(sent)
    assert bells(db, GROOM[0]) == [] and not_mgr2(sent) == []


AGES = {"under_13": "2018-05-01", "minor_13_to_17": "2011-05-01", "unknown": None}


def make_minor(db, status):
    """The groom as a young person the barn records, with a guardian whose link stands (the chokepoint tests' seed)."""
    db.users.update_one({"id": GROOM[0]}, {"$unset": {"minor_status": ""}})
    db.student_profiles.insert_one({"id": "sp-rstn", "barn_id": BARN, "user_id": GROOM[0], "minor_status": status,
                                    **({"birthdate": AGES[status]} if AGES[status] else {})})
    db.users.insert_one({"id": "mom_rstn", "email": "mom_rstn@example.test", "full_name": "Mo", "role": "parent",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult"})
    db.guardian_links.insert_one({"id": "gl-rstn", "barn_id": BARN, "student_profile_id": "sp-rstn",
                                  "guardian_user_id": "mom_rstn", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("c47", [False, True], ids=["c47-off", "c47-on"])
@pytest.mark.parametrize("status", sorted(AGES))
def test_a_young_requester_is_told_under_the_full_minor_rules(client, db, monkeypatch, status, c47, how):
    """The email always follows the full rules (it is not on the allowlist of schedule and system notices): under 13 or unknown age, the
    guardian instead; 13 to 17, the requester and a guardian copy. The bell row is written as every bell row is: as
    given with C47 off, and by the same rules with it on."""
    make_minor(db, status)
    if c47:
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    decline_the_groom_s(client, db, how)
    sent = []
    dispatch(sent)
    sent = not_mgr2(sent)
    teen = status == "minor_13_to_17"
    told = sorted(e["to"] for e in sent)
    assert told == sorted(["mom_rstn@example.test"] + ([f"{GROOM[0]}@example.test"] if teen else []))
    summary = "Your request for Broom was declined. Reason: Duplicate"
    for e in sent:
        # A guardian's copy says whose request it was, as their bell copy does; the requester's own reads as theirs.
        words = (f"For {GROOM[0]}: " if e["to"] == "mom_rstn@example.test" else "") + summary
        assert e["subject"] == f"EquineSync · {words}" and f"\n\n{words}\n\n" in e["text"]
    own = bells(db, GROOM[0])
    copies = bells(db, "mom_rstn")
    if not c47:
        assert [b["summary"] for b in own] == [summary] and copies == []
    else:
        assert [b["summary"] for b in own] == ([summary] if teen else [])
        assert [(b["guardian_copy_for"], b["summary"]) for b in copies] == [(GROOM[0], summary)]


def restrict(db, adult):
    """A guardian's active restriction on this adult contacting the groom (the shape minor_contact_restrictions stores)."""
    db.minor_contact_restrictions.insert_one({"id": "mcr-rstn", "barn_id": BARN, "student_profile_id": "sp-rstn",
                                              "scope": "adult", "adult_user_id": adult, "guardian_user_id": "mom_rstn",
                                              "status": "active"})


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("c47", [False, True], ids=["c47-off", "c47-on"])
@pytest.mark.parametrize("named", [MGR[0], MGR2[0]], ids=["the-decider", "someone-else"])
def test_a_guardian_s_contact_restriction_holds_the_bell_as_it_holds_the_email(client, db, monkeypatch, named, c47,
                                                                               how):
    """A decision by an adult the guardian has restricted from contacting the young requester reaches no one, in the
    app or by email, and the ledger says why. A restriction on someone else changes nothing."""
    make_minor(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger" + (",minor_sender_policy" if c47 else ""))
    restrict(db, named)
    decline_the_groom_s(client, db, how)   # MGR decides
    sent = []
    dispatch(sent)
    sent = not_mgr2(sent)
    if named == MGR[0]:
        assert bells(db, GROOM[0]) == [] and bells(db, "mom_rstn") == [] and sent == []
        held = sorted((d["channel"], d["reason"]) for d in db.notification_deliveries.find({"user_id": GROOM[0]}))
        assert held == [("email", "guardian_contact_restriction"), ("inbox", "guardian_contact_restriction")]
    else:
        assert len(bells(db, GROOM[0])) == 1
        assert sorted(e["to"] for e in sent) == ["groom_rstn@example.test", "mom_rstn@example.test"]


def guardian(db, uid, link_id):
    db.guardian_links.insert_one({"id": link_id, "barn_id": BARN, "student_profile_id": "sp-rstn",
                                  "guardian_user_id": uid, "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("c47", [False, True], ids=["c47-off", "c47-on"])
@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13"])
@pytest.mark.parametrize("another", [False, True], ids=["decider-only-guardian", "and-another-guardian"])
def test_a_decider_who_is_the_requester_s_guardian_gets_no_copy_and_the_requester_keeps_theirs(
        client, db, monkeypatch, status, c47, another, how):
    """The person who decided already knows: as the requester's guardian they get no copy, in the app or by email.
    They still count as a guardian who was told, so a 13 to 17 requester keeps their own bell and email even when the
    decider is their only guardian, and any other guardian is copied as always."""
    make_minor(db, status)
    if not another:
        db.guardian_links.delete_many({})
    guardian(db, MGR[0], "gl-rstn-mgr")
    if c47:
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    decline_the_groom_s(client, db, how)   # MGR, a guardian, decides
    sent = []
    dispatch(sent)
    sent = not_mgr2(sent)
    teen = status == "minor_13_to_17"
    assert sorted(e["to"] for e in sent) == sorted(([f"{GROOM[0]}@example.test"] if teen else [])
                                                   + (["mom_rstn@example.test"] if another else []))
    assert bells(db, MGR[0]) == []
    assert len(bells(db, GROOM[0])) == (1 if teen or not c47 else 0)
    assert [b["guardian_copy_for"] for b in bells(db, "mom_rstn")] == ([GROOM[0]] if c47 and another else [])
    # The email's stored record says the decider was told already, not that a copy went to them.
    policy = only(list(db.task_events.find({"recipient_user_ids": GROOM[0]},
                                           {"_id": 0, "delivery_recipient_policy": 1})))["delivery_recipient_policy"]
    assert MGR[0] not in policy["guardians_copied"] + policy["guardian_copies_added"] + policy["delivered_user_ids"]
    assert [a.get("guardians_already_told") for a in policy["applied"]] == [[MGR[0]]]
    outcome = {(True, False): "delivered_guardian_already_told", (True, True): "delivered_with_guardian_copy",
               (False, False): "guardians_already_told", (False, True): "guardians_in_place"}[(teen, another)]
    assert [a["outcome"] for a in policy["applied"]] == [outcome]


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13"])
def test_with_the_delivery_ledger_a_decider_who_is_the_only_guardian_is_counted_as_told_not_held(
        client, db, monkeypatch, status, how):
    """The ledger's path for the bell (an upsert). A 13 to 17 requester keeps their row. An under-13's row reaches no
    one, yet nothing is held, because their one guardian already knows. The routing audit row says so."""
    make_minor(db, status)
    db.guardian_links.delete_many({})
    guardian(db, MGR[0], "gl-rstn-mgr")
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger,minor_sender_policy")
    decline_the_groom_s(client, db, how)   # MGR, the only guardian, decides
    sent = []
    dispatch(sent)
    teen = status == "minor_13_to_17"
    assert len(bells(db, GROOM[0])) == (1 if teen else 0) and bells(db, MGR[0]) == []
    assert list(db.notification_deliveries.find({"user_id": GROOM[0], "channel": "inbox"}, {"_id": 0})) == []
    routed = [r["metadata"] for r in db.audit_log.find({"action": "minor_communication.in_app_notice_routed"})]
    assert routed == [{"event_type": "restock_request.declined", "guardian_copies": 0, "guardians_already_told": 1,
                       "outcome": "guardian_already_told" if teen else "guardian_only"}]


@pytest.mark.parametrize("how", HOW)
def test_a_barn_wide_restriction_is_read_at_the_request_s_barn_whichever_barn_is_the_decider_s_home(client, db, how):
    """An organization-wide restriction is the barn's: it holds the bell and the email of a decision made there, also
    when the decider's home is another barn."""
    make_minor(db, "minor_13_to_17")
    db.minor_contact_restrictions.insert_one({"id": "mcr-rstn-org", "barn_id": BARN, "student_profile_id": "sp-rstn",
                                              "scope": "organization", "guardian_user_id": "mom_rstn",
                                              "status": "active"})
    decline_the_groom_s(client, db, how)   # MGR decides, at BARN
    db.users.update_one({"id": MGR[0]}, {"$set": {"barn_id": "home_rstn"}})   # and their home is another barn
    sent = []
    dispatch(sent)
    assert bells(db, GROOM[0]) == [] and bells(db, "mom_rstn") == [] and not_mgr2(sent) == []


@pytest.mark.parametrize("how", HOW)
def test_a_barn_wide_restriction_at_the_decider_s_home_barn_does_not_hold_a_decision_made_at_another(client, db, how):
    make_minor(db, "minor_13_to_17")
    db.minor_contact_restrictions.insert_one({"id": "mcr-rstn-home", "barn_id": "home_rstn",
                                              "student_profile_id": "sp-rstn", "scope": "organization",
                                              "guardian_user_id": "mom_rstn", "status": "active"})
    decline_the_groom_s(client, db, how)   # MGR decides, at BARN
    db.users.update_one({"id": MGR[0]}, {"$set": {"barn_id": "home_rstn"}})   # the restricted barn is their home
    sent = []
    dispatch(sent)
    assert len(bells(db, GROOM[0])) == 1
    assert sorted(e["to"] for e in not_mgr2(sent)) == ["groom_rstn@example.test", "mom_rstn@example.test"]


def test_a_notice_that_cannot_be_written_leaves_the_decision_and_its_reply_as_they_were(client, db, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("notice words unavailable")
    monkeypatch.setattr(restock_notices, "summary", broken)
    # A server error comes back as the reply it would be (500), not raised into the test, so this test's own asserts
    # decide; the session's shared client is restored after the test.
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    row = raise_(client, MGR2)
    declined = act(client, row, "decline", reason="Duplicate")
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    assert set(declined.json()) == {"id", "item_label", "inventory_item_id", "kind", "quantity_text", "note", "status",
                                    "source", "requested_by", "assignee", "combined_into", "decline_reason",
                                    "cancel_reason", "history", "version", "created_at", "updated_at"}
    assert db.restock_requests.find_one({"id": row["id"]})["status"] == "declined"
    assert db.task_events.count_documents({}) == 0


def test_with_the_switch_off_no_notice_is_written(client, db, monkeypatch):
    row = raise_(client, MGR2)
    assert act(client, row, "decline", reason="Duplicate").status_code == 200
    saved = db.restock_requests.find_one({"id": row["id"]}, {"_id": 0})
    db.task_events.delete_many({})
    monkeypatch.setenv("FACILITY_FEATURES", "")
    assert run(lambda mdb: restock_notices.emit_closed(mdb, saved, "decline", {"id": MGR[0]})) == []
    assert db.task_events.count_documents({}) == 0


def test_the_roles_given_the_inventory_link_are_the_roles_app_js_lets_open_it():
    app = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.js").read_text()
    roles = re.search(r"inventoryWorkflow:\s*\[([^\]]*)\]", app).group(1)
    assert frozenset(re.findall(r'"([a-z_]+)"', roles)) == restock_notices.INVENTORY_PAGE_ROLES
    route = '<Route path="/inventory" element={permit(<Inventory />, BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow)} />'
    assert route in app
