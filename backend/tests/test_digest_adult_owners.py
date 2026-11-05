"""The digest and recap reach every adult a horse's record names as owner, whatever their account role (founder, 4 Nov
2026), and nobody newly reaches a minor, or a rider's login or working student with no age on record. Another role with no
age counts as an adult (founder C26). Selected by the person, not the horse.

Real Mongo, private database.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import owner_digest as D
from test_digest_log_rows import _scenario


def person(uid, role, **extra):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": "barn_d",
            "email_verified": True, "account_status": "active", "role_status": "active", **extra}


def horse(hid, uid, field="owner_id"):
    return {"id": hid, "barn_id": "barn_d", "name": hid.title(), field: [uid] if field.endswith("_ids") else uid}


def event(hid):
    return {"id": f"ev_{hid}", "barn_id": "barn_d", "subject_horse_ids": [hid], "category": "vet", "event_type": "task.completed",
            "occurred_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(), "payload_snapshot": {"title": "Shots"}}


async def seed(db):
    await db.users.insert_many([
        person("coach", "trainer", minor_status="adult"),         # an adult owner holding another role
        person("manager", "barn_manager"),                        # no age on record: an adult's legacy account
        person("co", "groom", minor_status="adult"),              # named only in a list field
        person("onlycoach", "trainer", minor_status="adult"),     # owns nothing
        person("teen", "rider", minor_status="minor_13_to_17"),
        person("child", "rider", minor_status="under_13"),
        person("norecord", "rider"),                              # a rider's login with no age: unknown, not adult
        person("student", "working_student"),                     # often a minor, so no age means held
        person("grown", "working_student", minor_status="adult"),  # an adult on record is an adult
        person("gone", "trainer", minor_status="adult", account_status="closed"),
        person("paused", "trainer", minor_status="adult", role_status="suspended"),
        person("optout", "trainer", minor_status="adult"),
        person("noemail", "trainer", minor_status="adult"),       # turned all email off, and the digest is email
        person("ownernoemail", "horse_owner", minor_status="adult"),
    ])
    pairs = [("h_coach", "coach", "owner_id"), ("h_mgr", "manager", "primary_owner_id"), ("h_co", "co", "secondary_owner_ids"),
             ("h_teen", "teen", "owner_id"), ("h_child", "child", "owner_user_ids"), ("h_none", "norecord", "owner_id"),
             ("h_gone", "gone", "owner_id"), ("h_paused", "paused", "owner_id"), ("h_out", "optout", "owner_id"),
             ("h_student", "student", "owner_id"), ("h_grown", "grown", "owner_id"), ("h_noemail", "noemail", "owner_id"),
             ("h_ownernoemail", "ownernoemail", "owner_id")]
    await db.horses.insert_many([horse(h, u, f) for h, u, f in pairs])
    await db.horses.update_one({"id": "h_coach"}, {"$set": {"trainer_id": "onlycoach"}})
    await db.task_events.insert_many([event(h) for h, _u, _f in pairs])
    await db.notification_preferences.insert_one({"user_id": "optout", "digest_enabled": False})
    await db.notification_preferences.insert_many([{"user_id": "noemail", "email_enabled": False},
                                                   {"user_id": "ownernoemail", "email_enabled": False}])


REACHED = {"coach@example.test", "manager@example.test", "co@example.test", "grown@example.test"}


def test_the_daily_pass_reaches_adult_owners_of_any_role_and_nobody_else():
    async def check(db, mailer, mails):
        await seed(db)
        await D.run_daily_digest_pass(db, mailer)
        assert {m["to"] for m in mails} == REACHED
    _scenario(check)


def test_the_weekly_recap_reaches_the_same_people():
    async def check(db, mailer, mails):
        await seed(db)
        await D.run_weekly_recap_pass(db, mailer)
        assert {m["to"] for m in mails} == REACHED
    _scenario(check)


def test_a_membership_reader_who_owns_on_a_record_gets_the_care_sections_once(monkeypatch):
    # Someone in the updates-only group who is also an adult owner gets the full digest, and only one.
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger,owner_update_email")

    async def check(db, mailer, mails):
        await seed(db)
        await db.account_memberships.insert_one({"id": "m_coach", "user_id": "coach", "barn_id": "barn_d", "account_id": "barn_d",
                                                 "account_type": "facility", "role": "horse_owner", "membership_status": "active"})
        await D.run_daily_digest_pass(db, mailer)
        to_coach = [m for m in mails if m["to"] == "coach@example.test"]
        assert len(to_coach) == 1 and "H_Coach" in to_coach[0]["text"]
    _scenario(check)


def test_a_failure_in_this_selection_costs_nobody_else_their_digest(monkeypatch):
    async def broken(*_a, **_k):
        raise RuntimeError("the age read failed")
    monkeypatch.setattr("core.leasee_grants.known_minor", broken)

    async def check(db, mailer, mails):
        await seed(db)
        await db.horses.insert_one({"id": "h_own1", "barn_id": "barn-a", "name": "Own", "owner_id": "own1"})
        await db.task_events.insert_one({**event("h_own1"), "id": "ev_own1", "barn_id": "barn-a"})
        await D.run_daily_digest_pass(db, mailer)
        assert {m["to"] for m in mails} == {"own1@example.com"}   # fails closed: unconfirmed people stay out
    _scenario(check)


@pytest.mark.parametrize("role,age,chosen", [
    ("trainer", {"minor_status": ""}, True), ("trainer", {"minor_status": None}, True),   # no age: an adult's account (C26)
    ("trainer", {"minor_status": "unknown"}, False),                                      # an explicit unknown fails closed
    ("working_student", {"minor_status": ""}, False), ("working_student", {"minor_status": None}, False),
    ("working_student", {"minor_status": "unknown"}, False), ("working_student", {"minor_status": " "}, False),
    ("working_student", {"birthdate": " "}, False),
    ("rider", {"minor_status": ""}, False), ("rider", {"minor_status": "unknown"}, False),
])
def test_a_blank_age_is_no_age_and_an_explicit_unknown_fails_closed(role, age, chosen):
    async def check(db, mailer, mails):
        await db.users.insert_one(person("someone", role, **age))
        await db.horses.insert_one(horse("h_someone", "someone"))
        assert ("someone" in {p["id"] for p in await D._record_owners(db, set())}) is chosen
    _scenario(check)


def test_selection_itself_keeps_out_minors_and_riders_with_no_age():
    # Asserted on the selection, not the mail: the send path holds these people too, and would hide a gap here.
    async def check(db, mailer, mails):
        await seed(db)
        chosen = {p["id"] for p in await D._record_owners(db, set())}
        assert chosen == {"coach", "manager", "co", "optout", "noemail", "ownernoemail", "grown"}   # preferences are the send's to honour
        assert {p["id"] for p in await D._record_owners(db, {"coach"})} == {"manager", "co", "optout", "noemail", "ownernoemail", "grown"}
    _scenario(check)


# The Email switch governs mail to that person (lead, 4 Nov 2026).

async def family(db, *, status="minor_13_to_17", guardians=("mum",)):
    await db.users.insert_one(person("kid", "horse_owner", minor_status=status, student_profile_id="sp_kid"))
    await db.student_profiles.insert_one({"id": "sp_kid", "barn_id": "barn_d", "minor_status": status, "linked_user_id": "kid"})
    for uid in guardians:
        await db.users.insert_one(person(uid, "parent", minor_status="adult"))
        await db.guardian_links.insert_one({"id": f"gl_{uid}", "guardian_user_id": uid, "student_profile_id": "sp_kid", "barn_id": "barn_d",
                                            "status": "active", "authority_scopes": ["COMMUNICATION"]})
    await db.horses.insert_one(horse("h_kid", "kid"))
    await db.task_events.insert_one(event("h_kid"))


async def email_off(db, *uids, switch="email_enabled"):
    await db.notification_preferences.insert_many([{"user_id": uid, switch: False} for uid in uids])


@pytest.mark.parametrize("off,reached", [
    ((), {"kid", "mum"}),             # a 13 to 17 owner, with their guardian copied
    (("kid",), {"mum"}),              # the minor's switch leaves the guardian's copy alone
    (("mum",), set()),                # no guardian copied, so the minor is held too
    (("kid", "mum"), set()),
])
@pytest.mark.parametrize("switch", ["email_enabled", "digest_enabled"])
@pytest.mark.parametrize("run", [D.run_daily_digest_pass, D.run_weekly_recap_pass])
def test_a_minor_owner_and_their_guardian_each_have_their_own_switch(run, switch, off, reached):
    async def check(db, mailer, mails):
        await family(db)
        if off:
            await email_off(db, *off, switch=switch)
        await run(db, mailer)
        assert {m["to"] for m in mails} == {f"{uid}@example.test" for uid in reached}
    _scenario(check)


@pytest.mark.parametrize("off,reached", [((), {"mum"}), (("kid",), {"mum"}), (("mum",), set())])
@pytest.mark.parametrize("switch", ["email_enabled", "digest_enabled"])
def test_an_under_13_owners_guardian_receives_it_in_their_place(switch, off, reached):
    async def check(db, mailer, mails):
        await family(db, status="under_13")
        if off:
            await email_off(db, *off, switch=switch)
        await D.run_daily_digest_pass(db, mailer)
        assert {m["to"] for m in mails} == {f"{uid}@example.test" for uid in reached}
    _scenario(check)


@pytest.mark.parametrize("switch", ["email_enabled", "digest_enabled"])
def test_one_guardian_with_their_switch_off_leaves_the_other_copied(switch):
    async def check(db, mailer, mails):
        await family(db, guardians=("mum", "dad"))
        await email_off(db, "mum", switch=switch)
        await D.run_daily_digest_pass(db, mailer)
        assert {m["to"] for m in mails} == {"kid@example.test", "dad@example.test"}
    _scenario(check)


@pytest.mark.parametrize("status,sent,held", [("minor_13_to_17", False, "held_guardian_undeliverable"),
                                              ("under_13", False, "held_guardian_undeliverable")])
def test_a_minors_send_me_doesnt_reach_a_guardian_who_turned_email_off(status, sent, held):
    # The guardian asked for nothing, so their switch stands, and a 13 to 17 owner isn't mailed without them.
    async def check(db, mailer, mails):
        await family(db, status=status)
        await email_off(db, "mum")
        out = await D.send_digest_to_owner(db, mailer, "kid")
        assert mails == [] and out["sent"] is sent and out["reason"] == held
    _scenario(check)


@pytest.mark.parametrize("switch", ["email_enabled", "digest_enabled"])
def test_a_minors_send_me_stands_over_their_own_switch(switch):
    async def check(db, mailer, mails):
        await family(db)
        await email_off(db, "kid", switch=switch)
        await D.send_digest_to_owner(db, mailer, "kid")
        assert {m["to"] for m in mails} == {"kid@example.test", "mum@example.test"}
    _scenario(check)


def test_the_delivery_record_says_what_really_happened():
    # The record is written before the send, so the switch is read before it, not after.
    async def check(db, mailer, mails):
        await family(db)
        await email_off(db, "mum")
        out = await D._resolve_owner_email(db, "kid", "owner_digest", recurring=True)
        assert out["deliveries"] == [] and out["policy"]["delivered_user_ids"] == []
        assert out["policy"]["applied"][0]["outcome"] == "held_guardian_undeliverable"
        await email_off(db, "kid")
        await db.notification_preferences.delete_one({"user_id": "mum"})
        out = await D._resolve_owner_email(db, "kid", "owner_digest", recurring=True)
        assert [d["user_id"] for d in out["deliveries"]] == ["mum"] and {"user_id": "kid", "reason": "held_switched_off"} in out["held"]
    _scenario(check)


def test_a_guardian_who_paused_the_digest_isnt_copied_on_a_wards_send_me():
    async def check(db, mailer, mails):
        await family(db)
        await email_off(db, "mum", switch="digest_enabled")
        assert (await D.send_digest_to_owner(db, mailer, "kid"))["reason"] == "held_guardian_undeliverable" and mails == []
    _scenario(check)


@pytest.mark.parametrize("switch", ["email_enabled", "digest_enabled"])
def test_the_switches_stop_only_a_digest_not_other_mail_through_the_chokepoint(switch):
    from core.minor_communication import resolve_delivery_recipients

    async def check(db, mailer, mails):
        await family(db)
        await email_off(db, "kid", switch=switch)
        out = await resolve_delivery_recipients(db, channel="email", recipient_user_ids=["kid"], source={"kind": "other", "id": "kid"})
        assert {d["user_id"] for d in out["deliveries"]} == {"kid", "mum"}
    _scenario(check)


def test_a_send_that_reaches_nobody_writes_no_log_so_a_same_day_resume_still_sends():
    async def check(db, mailer, mails):
        await db.users.insert_one(person("own", "horse_owner", minor_status="adult"))
        await db.horses.insert_one(horse("h_own", "own"))
        await db.task_events.insert_one(event("h_own"))
        await email_off(db, "own", switch="digest_enabled")
        await D.run_daily_digest_pass(db, mailer)
        assert mails == [] and await db.notification_digest_log.count_documents({"owner_user_id": "own"}) == 0
        await db.notification_preferences.update_one({"user_id": "own"}, {"$set": {"digest_enabled": True}})
        await D.run_daily_digest_pass(db, mailer)
        assert [m["to"] for m in mails] == ["own@example.test"]
    _scenario(check)


def test_send_me_is_a_request_so_the_switch_doesnt_stop_it():
    async def check(db, mailer, mails):
        await db.users.insert_one(person("own", "horse_owner", minor_status="adult"))
        await db.horses.insert_one(horse("h_own", "own"))
        await db.task_events.insert_one(event("h_own"))
        await email_off(db, "own")
        assert (await D.send_digest_to_owner(db, mailer, "own"))["sent"] is True
    _scenario(check)


def test_an_owner_of_any_role_gets_a_link_their_role_can_open():
    app = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.js").read_text()
    assert '<Route path="/dashboard" element={<DashboardResolver />} />' in app    # no role list: every role lands somewhere
    payload = {"sections": [], "owner_updates": [{"title": "New update", "horse_name": "Halo"}]}
    html, text = D.render_digest_html(payload, app_base_url="https://app.example"), D.render_digest_text(payload)
    assert 'href="https://app.example/dashboard"' in html and "/my-horses" not in html and "Open EquineSync" in text

