"""Founder, 24 Dec 2026 ("Guardian agrees first"): a rider under 18 who already has a login, and accepts another barn's
invitation, joins only once a parent or guardian agrees, asked in the app and by email. Until then the barn sees an
invitation awaiting a guardian, and none of the rider's records. Behind IDENTITY_FEATURES=guardian_first_joins.

The Care and Safety lead's rulings (24 Dec 2026):
- Both ways in wait: a barn's invitation (POST /invites/accept) and an owner record's (POST /owner-invitations/accept).
- A minor by the terms hold's reading (terms_prompt.load_linked_age, then asked): an unknown age is not a minor, and a
  linked profile that can't be read refuses with a try-again sentence, writing nothing.
- With no guardian who counts (guardian_terms._counting_guardians), refuse with a sentence and write nothing; the
  invitation stays pending until it expires.
- Every guardian who counts is asked, once per wait, even on a repeated accept. The first agreement completes the
  join and the others' requests go. The first answer settles it: a decline closes the invitation, the barn sees only
  "declined", the rider is told it didn't go ahead, and a later agreement doesn't reopen it.
- The invitation's own expiry applies: nothing is granted and the request goes.
- An older app copy: a waiting accept answers 409 with a sentence, and every existing field stays.

Real app over a real MongoDB. Ages are read on 15 Dec 2026 (minor_safety._today_utc) and guardian links' dates
against the same day (guardian_terms._now); an invitation's deadline is read against the real clock, as the accept's
own claim reads it. No mail leaves: the mailer is replaced and records each send.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

import mailer
from core import guardian_first_joins as joins
from core import guardian_terms
from core import invite_acceptance
from core import minor_safety
from core import terms_prompt
from core.account_memberships import MEMBERSHIP_COLLECTION
from core.auth import create_token, hash_pwd
from core.in_app_notices import COLLECTION as NOTICES

HOME, OTHER = "gfj_home", "gfj_other"
BARN_NAME = "Willow Creek"
PASSWORD = "longenough1"
TEEN, ADULT = "2010-05-01", "1985-01-01"   # on 15 Dec 2026: 16 and 41
ASKS = "/api/invites/guardian-asks"
RIDER = "u_sp_robin"


@pytest.fixture(autouse=True)
def _switch_off_and_a_fixed_day(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setattr(terms_prompt, "_LOGGED", set())
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 15))
    monkeypatch.setattr(guardian_terms, "_now", lambda: datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc))


@pytest.fixture
def sent(monkeypatch):
    """Each email the mailer is asked to send; ``sent.fail = True`` makes every send fail."""
    seen = []

    async def _send(to, subject, text=None, html=None, **_kwargs):
        if _send.fail:
            raise RuntimeError("mail down")
        seen.append({"to": to, "subject": subject, "text": text, "html": html})
        return {"status": "sent"}

    _send.fail = False
    _send.seen = seen
    monkeypatch.setattr(mailer, "send", _send)
    return _send


def _on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "guardian_first_joins")


def _barns(db):
    for barn, name in ((HOME, "Home Barn"), (OTHER, BARN_NAME)):
        if not db.barns.find_one({"id": barn}):
            db.barns.insert_one({"id": barn, "name": name, "status": "active", "owner_user_id": "someone",
                                 "timezone": "America/Denver"})


def _adult(db, uid, *, role="parent", barn=HOME):
    _barns(db)
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                         "role": role, "barn_id": barn, "email_verified": True, "account_status": "active",
                         "role_status": "active", "birthdate": ADULT, "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _manager(db):
    if not db.users.find_one({"id": "gfj_mgr"}):
        return _adult(db, "gfj_mgr", role="barn_manager", barn=OTHER)
    return {"Authorization": f"Bearer {create_token('gfj_mgr', 'barn_manager', OTHER)}"}


def _rider(db, *, own_age=None, profile_age=None, **extra):
    """Robin's rider profile at the home barn and Robin's own login, linked both ways as issue-login writes them. Both
    record a 16-year-old's date of birth unless told otherwise."""
    _barns(db)
    db.student_profiles.insert_one({"id": "sp_robin", "barn_id": HOME, "display_name": "Robin Vale",
                                    "status": "lesson_ready", "linked_user_id": RIDER,
                                    **({"birthdate": TEEN} if profile_age is None else profile_age)})
    db.users.insert_one({"id": RIDER, "email": f"{RIDER}@example.test", "full_name": "Robin Vale", "role": "rider",
                         "barn_id": HOME, "student_profile_id": "sp_robin", "email_verified": True,
                         "account_status": "active", "role_status": "active", "password_hash": hash_pwd(PASSWORD),
                         **({"birthdate": TEEN} if own_age is None else own_age), **extra})


def _link(db, guardian, **change):
    db.guardian_links.insert_one({
        "id": f"gl_{guardian}", "guardian_user_id": guardian, "student_profile_id": "sp_robin", "barn_id": HOME,
        "status": "active", "authority_scopes": ["ACCOUNT_CREATION", "COMMUNICATION", "LESSON_PARTICIPATION"],
        "created_at": "2026-09-01T00:00:00+00:00", **change})


def _invitation(db, *, role="rider", days=1):
    from routes.invites import hash_token
    token, iid = uuid4().hex, f"inv_{uuid4().hex[:8]}"
    db.invites.insert_one({"id": iid, "token_hash": hash_token(token), "email": f"{RIDER}@example.test",
                           "full_name": "Robin Vale", "role": role, "barn_id": OTHER, "status": "pending",
                           "invited_by_id": "gfj_mgr", "invited_by_name": "Manager",
                           "created_at": datetime.now(timezone.utc).isoformat(),
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()})
    return iid, token


def _world(db, guardians=("pat_parent",)):
    """Robin, 16, with a login at the home barn, each guardian linked to Robin's profile, and Willow Creek's invitation
    to Robin's address."""
    _rider(db)
    headers = {}
    for guardian in guardians:
        headers[guardian] = _adult(db, guardian)
        _link(db, guardian)
    iid, token = _invitation(db)
    return iid, token, headers


def _accept(client, token):
    return client.post("/api/invites/accept", json={"token": token, "password": PASSWORD})


def _waits(db):
    return list(db[joins.COLLECTION].find({}, {"_id": 0}))


def _asks(client, headers):
    r = client.get(ASKS, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _answer(client, headers, wait_id, answer):
    return client.post(f"{ASKS}/{wait_id}/{answer}", headers=headers)


def _joined(db):
    return db[MEMBERSHIP_COLLECTION].count_documents({"user_id": RIDER, "barn_id": OTHER})


def _barn_row(client, db, iid):
    r = client.get("/api/invites", headers=_manager(db))
    assert r.status_code == 200, r.text
    [row] = [row for row in r.json() if row["id"] == iid]
    return row


def _owner_token(client, sent):
    """The owner invitation's token, from the link in the email it sent: what the invitee opens."""
    import re
    r = client.post("/api/owners/own_rec/invitations", headers=_owner_admin())
    assert r.status_code == 200, r.text
    [token] = {m for mail in sent.seen for m in re.findall(r"/owner-invitation\?token=([A-Za-z0-9_\-]+)",
                                                           f"{mail['text']} {mail['html']}")}
    return token


def _owner_admin():
    from test_owner_record_invitation import _admin
    return _admin()


def _asked_in_app(db):
    return list(db[NOTICES].find({"event_type": "guardian_join_ask"}, {"_id": 0}))


def _rider_told_of_lapse(db):
    return [(n["title"], n["summary"]) for n in db[NOTICES].find(
        {"user_id": RIDER, "event_type": "guardian_join_lapsed"}, {"_id": 0})]


# ---------------------------------------------------------------- the switch

def test_with_the_switch_off_a_minor_joins_as_before(client, isolated_app_database, sent):
    db = isolated_app_database
    iid, token, _ = _world(db)
    r = _accept(client, token)
    assert r.status_code == 200, r.text
    assert db.invites.find_one({"id": iid})["status"] == "accepted" and _joined(db) == 1
    assert _waits(db) == [] and _asked_in_app(db) == [] and sent.seen == []
    assert "guardian_first_joins" not in client.get("/api/auth/me", headers=_manager(db)).json()


def test_with_the_switch_off_the_guardian_routes_are_not_there(client, isolated_app_database):
    headers = _adult(isolated_app_database, "pat_parent")
    assert client.get(ASKS, headers=headers).status_code == 404
    assert _answer(client, headers, "gjw_x", "agree").status_code == 404


def test_the_app_is_told_the_switch_is_on(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    me = client.get("/api/auth/me", headers=_adult(isolated_app_database, "pat_parent"))
    assert me.status_code == 200 and me.json()["guardian_first_joins"] is True


# ---------------------------------------------------------------- the wait

def test_a_minors_accept_waits_and_the_barn_sees_only_that(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    r = _accept(client, token)
    assert r.status_code == 409, r.text
    # A sentence, as every other refusal on this route: an older app shows it as it is.
    assert r.json()["detail"] == joins.waiting_sentence(BARN_NAME)
    assert db.invites.find_one({"id": iid})["status"] == "pending"          # the claim was given back
    assert _joined(db) == 0                                                  # nothing granted
    assert db.users.find_one({"id": RIDER})["barn_id"] == HOME
    [wait] = _waits(db)
    assert (wait["status"], wait["asked"], wait["minor_user_id"], wait["barn_id"], wait["kind"]) == (
        "waiting", ["pat_parent"], RIDER, OTHER, joins.BARN_INVITE)
    # The page and the barn's list say an invitation is waiting for a guardian, and never who.
    verify = client.get("/api/invites/verify", params={"token": token})
    assert verify.status_code == 200 and verify.json()["awaiting_guardian"] is True
    row = _barn_row(client, db, iid)
    assert row["status"] == "pending" and row["awaiting_guardian"] is True
    others = {k: v for k, v in row.items() if k != "email"}   # the address the barn typed holds Robin's id
    assert "pat_parent" not in str(row) and wait["id"] not in str(row) and "sp_robin" not in str(others)
    assert [k for k in row if "guardian" in k] == ["awaiting_guardian"]
    # The guardian is asked once, in the app and by email; nothing goes to Robin.
    [notice] = _asked_in_app(db)
    assert (notice["user_id"], notice["title"], notice["summary"]) == (
        "pat_parent", joins.ask_title("Robin", BARN_NAME), joins.ask_summary("Robin", BARN_NAME))
    assert [m["to"] for m in sent.seen] == ["pat_parent@example.test"]
    assert sent.seen[0]["subject"] == joins.ask_title("Robin", BARN_NAME)
    assert "http" not in sent.seen[0]["text"] and "token" not in sent.seen[0]["html"]
    assert db[NOTICES].count_documents({"user_id": RIDER}) == 0
    held = db.audit_log.find_one({"action": "invite.accept_held"}, {"_id": 0})
    assert held["metadata"]["reason_code"] == "awaiting_guardian" and held["barn_id"] != OTHER


def test_a_repeated_accept_asks_no_one_twice(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, _ = _world(db)
    assert [_accept(client, token).status_code for _ in range(3)] == [409, 409, 409]
    assert len(_waits(db)) == 1 and len(_asked_in_app(db)) == 1 and len(sent.seen) == 1


@pytest.mark.parametrize("c47", ["off", "on"])
def test_the_asks_email_goes_where_the_delivery_rules_send_it(client, isolated_app_database, monkeypatch, sent, c47):
    """The ask's email goes through minor_communication.notice_addresses. A guardian whose own account is a rider with
    no age on file counts here (only a known minor doesn't), but the delivery rules (C47) read an unknown age as
    guardian-only: with no guardian of their own, their email is held, and the wait still stands. With C47 off they
    are emailed as anyone else, so the held send isn't a send that never ran."""
    _on(monkeypatch)
    if c47 == "on":
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    else:
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db = isolated_app_database
    _rider(db)
    db.users.insert_one({"id": "pat_rider", "email": "pat_rider@example.test", "full_name": "Pat Rider", "role": "rider",
                         "barn_id": HOME, "email_verified": True, "account_status": "active", "role_status": "active"})
    _link(db, "pat_rider")
    _, token = _invitation(db)
    assert _accept(client, token).status_code == 409
    [wait] = _waits(db)
    assert (wait["status"], wait["asked"]) == ("waiting", ["pat_rider"])
    assert [m["to"] for m in sent.seen] == ([] if c47 == "on" else ["pat_rider@example.test"])


def test_a_send_that_fails_leaves_the_wait_standing(client, isolated_app_database, monkeypatch, sent):
    """Two ways an ask's email can fail. Pat's fails at the mailer, which send_notice reports as a failed outcome.
    Sam's fails before that, at the recipient check, which raises out of the email step. Either way the accept
    answers 409, the wait stands and each guardian has the ask in their list."""
    from core import minor_communication
    _on(monkeypatch)
    db = isolated_app_database
    _, token, headers = _world(db, guardians=("pat_parent", "sam_parent"))
    sent.fail = True
    routed = minor_communication.notice_addresses

    async def _rules_unreadable(db_, *args, **kwargs):
        if kwargs.get("user_id") == "sam_parent":
            raise RuntimeError("the recipient rules can't be read")
        return await routed(db_, *args, **kwargs)

    monkeypatch.setattr(minor_communication, "notice_addresses", _rules_unreadable)
    try:
        r = _accept(client, token)
    except Exception as escaped:  # noqa: BLE001 - an error the email step lets out reaches the client; it fails below
        r = escaped
    assert getattr(r, "status_code", None) == 409, repr(r)
    [wait] = _waits(db)
    assert wait["status"] == "waiting" and wait["asked"] == ["pat_parent", "sam_parent"]
    for guardian in ("pat_parent", "sam_parent"):
        assert [a["id"] for a in _asks(client, headers[guardian])] == [wait["id"]]


# ---------------------------------------------------------------- who waits

@pytest.mark.parametrize(("own_age", "profile_age"), [
    ({"birthdate": ADULT, "minor_status": "adult"}, {"birthdate": ADULT}),
    ({}, {}),                                              # no age anywhere: not a minor
], ids=["adult", "unknown_age"])
def test_an_adult_or_an_unknown_age_joins_at_once(client, isolated_app_database, monkeypatch, sent, own_age, profile_age):
    _on(monkeypatch)
    db = isolated_app_database
    _rider(db, own_age=own_age, profile_age=profile_age)
    _adult(db, "pat_parent")
    _link(db, "pat_parent")
    iid, token = _invitation(db, role="horse_owner")    # an owner's invitation asks for no date of birth
    r = _accept(client, token)
    assert r.status_code == 200, r.text
    assert _joined(db) == 1 and _waits(db) == []


def test_an_age_only_on_the_linked_profile_counts(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _rider(db, own_age={})
    _adult(db, "pat_parent")
    _link(db, "pat_parent")
    _, token = _invitation(db, role="horse_owner")
    assert _accept(client, token).status_code == 409 and len(_waits(db)) == 1


def test_a_profile_that_cant_be_read_refuses_and_writes_nothing(client, isolated_app_database, monkeypatch, sent):
    from core import account_lifecycle
    _on(monkeypatch)
    db = isolated_app_database
    _rider(db, own_age={})
    _adult(db, "pat_parent")
    _link(db, "pat_parent")
    iid, token = _invitation(db, role="horse_owner")

    async def unreadable(_db, _user):
        raise RuntimeError("profiles unreachable")

    monkeypatch.setattr(account_lifecycle, "find_linked_minor_profile", unreadable)
    r = _accept(client, token)
    assert (r.status_code, r.json()["detail"]) == (503, joins.UNREADABLE)
    assert db.invites.find_one({"id": iid})["status"] == "pending"
    assert _waits(db) == [] and _joined(db) == 0 and sent.seen == []


@pytest.mark.parametrize("link", [None, {"status": "ended"}, {"authority_scopes": ["COMMUNICATION"]}],
                         ids=["no_link", "ended", "no_account_creation"])
def test_with_no_guardian_who_counts_the_accept_is_refused(client, isolated_app_database, monkeypatch, sent, link):
    _on(monkeypatch)
    db = isolated_app_database
    _rider(db)
    _adult(db, "pat_parent")
    if link is not None:
        _link(db, "pat_parent", **link)
    iid, token = _invitation(db)
    r = _accept(client, token)
    assert (r.status_code, r.json()["detail"]) == (403, joins.no_guardian_sentence(BARN_NAME))
    assert db.invites.find_one({"id": iid})["status"] == "pending"           # stays open until it expires
    assert _waits(db) == [] and _joined(db) == 0 and sent.seen == []


def test_a_minor_already_in_that_barn_is_not_held(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, _ = _world(db)
    db[MEMBERSHIP_COLLECTION].insert_one({"id": "m_robin_other", "user_id": RIDER, "barn_id": OTHER, "role": "rider",
                                          "membership_status": "active", "account_type": "facility"})
    assert _accept(client, token).status_code == 200 and _waits(db) == []


def test_a_minor_in_their_own_workspace_waits_for_a_first_barn(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, _ = _world(db)
    db.users.update_one({"id": RIDER}, {"$set": {"barn_id": f"acct_owner_{RIDER}", "workspace": "private"}})
    assert _accept(client, token).status_code == 409 and len(_waits(db)) == 1


# ---------------------------------------------------------------- the answer

def test_the_guardian_agrees_and_the_minor_joins(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    [ask] = _asks(client, headers["pat_parent"])
    assert (ask["child_name"], ask["barn_name"], ask["role"]) == ("Robin Vale", BARN_NAME, "rider")
    r = _answer(client, headers["pat_parent"], ask["id"], "agree")
    assert r.status_code == 200, r.text
    assert (r.json()["answer"], r.json()["child_name"], r.json()["items"]) == ("agreed", "Robin", [])
    stored = db.invites.find_one({"id": iid})
    assert (stored["status"], stored["accepted_user_id"], stored["accepted_after_guardian"]) == ("accepted", RIDER, True)
    assert db[MEMBERSHIP_COLLECTION].find_one({"user_id": RIDER, "barn_id": OTHER})["membership_status"] == "active"
    assert db.users.find_one({"id": RIDER})["barn_id"] == HOME              # their home barn stays theirs
    assert _waits(db)[0]["status"] == "agreed"
    # The barn's record names the rider who joined, never the guardian; the platform's says who agreed.
    joined = db.audit_log.find_one({"action": "invite.accepted", "barn_id": OTHER}, {"_id": 0})
    assert joined["metadata"]["after_guardian"] is True and "pat_parent" not in str(joined)
    answered = db.audit_log.find_one({"action": "guardian.join_answered"}, {"_id": 0})
    assert answered["barn_id"] != OTHER and answered["metadata"]["answer"] == "agreed"
    assert _barn_row(client, db, iid)["status"] == "accepted"
    # Robin's own accept is now answered as an accepted invitation is.
    assert _accept(client, token).status_code == 410


def test_two_guardians_are_both_asked_and_the_first_agreement_settles_it(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, headers = _world(db, guardians=("pat_parent", "sam_parent"))
    _accept(client, token)
    assert sorted(m["to"] for m in sent.seen) == ["pat_parent@example.test", "sam_parent@example.test"]
    [ask] = _asks(client, headers["sam_parent"])
    assert sorted(n["user_id"] for n in _asked_in_app(db)) == ["pat_parent", "sam_parent"]
    assert _answer(client, headers["pat_parent"], ask["id"], "agree").status_code == 200
    assert _asks(client, headers["sam_parent"]) == []                         # the other request goes
    assert _asked_in_app(db) == []                                            # and so do both asks in the app
    late = _answer(client, headers["sam_parent"], ask["id"], "decline")
    assert (late.status_code, late.json()["detail"]) == (409, joins.ANSWERED)
    assert _joined(db) == 1


def test_a_decline_closes_the_invitation_and_a_later_agreement_doesnt_reopen_it(
        client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db, guardians=("pat_parent", "sam_parent"))
    _accept(client, token)
    [ask] = _asks(client, headers["pat_parent"])
    r = _answer(client, headers["pat_parent"], ask["id"], "decline")
    assert r.status_code == 200 and r.json()["answer"] == "declined", r.text
    assert db.invites.find_one({"id": iid})["status"] == "declined" and _joined(db) == 0
    row = _barn_row(client, db, iid)
    assert row["status"] == "declined" and row["awaiting_guardian"] is False
    assert "pat_parent" not in str(row)
    # Robin is told it didn't go ahead, with no reason; the barn and the other guardian are told nothing more.
    told = list(db[NOTICES].find({"user_id": RIDER}, {"_id": 0}))
    assert len(told) == 1, told
    assert (told[0]["title"], told[0]["summary"]) == (joins.declined_title(BARN_NAME), joins.declined_summary(BARN_NAME))
    late = _answer(client, headers["sam_parent"], ask["id"], "agree")
    assert (late.status_code, late.json()["detail"]) == (409, joins.ANSWERED)
    # The accept route keeps its one answer for every link that can't be accepted; the link's page says why.
    again = _accept(client, token)
    assert (again.status_code, again.json()["detail"]) == (410, invite_acceptance.NO_LONGER_VALID)
    page = client.get("/api/invites/verify", params={"token": token})
    assert (page.status_code, page.json()["detail"]) == (410, "This invitation didn't go ahead. The barn can send a new one.")
    assert _joined(db) == 0


def test_only_a_guardian_who_was_asked_and_still_counts_can_answer(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, headers = _world(db)
    stranger = _adult(db, "lee_stranger")
    _accept(client, token)
    [wait] = _waits(db)
    assert _asks(client, stranger) == []
    refused = _answer(client, stranger, wait["id"], "agree")
    assert (refused.status_code, refused.json()["detail"]) == (404, joins.NOT_LISTED)
    db.guardian_links.update_one({"id": "gl_pat_parent"}, {"$set": {"status": "ended"}})   # the link ended since
    assert _asks(client, headers["pat_parent"]) == []
    assert _answer(client, headers["pat_parent"], wait["id"], "agree").status_code == 404
    assert _joined(db) == 0


def test_an_answer_being_recorded_holds_off_a_second(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, headers = _world(db)
    _accept(client, token)
    [wait] = _waits(db)
    until = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    db[joins.COLLECTION].update_one({"id": wait["id"]}, {"$set": {"answering": {"id": "other", "by": "x", "until": until}}})
    busy = _answer(client, headers["pat_parent"], wait["id"], "agree")
    assert (busy.status_code, busy.json()["detail"]) == (409, joins.BUSY) and _joined(db) == 0
    lapsed = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()   # a stopped process's lease runs out
    db[joins.COLLECTION].update_one({"id": wait["id"]}, {"$set": {"answering.until": lapsed}})
    assert _answer(client, headers["pat_parent"], wait["id"], "agree").status_code == 200 and _joined(db) == 1


# ---------------------------------------------------------------- the link closes

@pytest.mark.parametrize("closed", ["expired", "revoked"])
def test_an_invitation_that_closes_takes_its_request_with_it(client, isolated_app_database, monkeypatch, sent, closed):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    [wait] = _waits(db)
    change = ({"expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()} if closed == "expired"
              else {"status": "revoked"})
    db.invites.update_one({"id": iid}, {"$set": change})
    db[joins.COLLECTION].update_one({"id": wait["id"]}, {"$set": {"expires_at": change.get("expires_at", wait["expires_at"])}})
    assert [n["user_id"] for n in _asked_in_app(db)] == ["pat_parent"]
    assert _asks(client, headers["pat_parent"]) == []
    assert _asked_in_app(db) == []                                            # the ask in the app goes with it
    r = _answer(client, headers["pat_parent"], wait["id"], "agree")
    assert (r.status_code, r.json()["detail"]) == (410, joins.LAPSED_WORDS)
    assert _waits(db)[0]["status"] == "lapsed" and _joined(db) == 0
    # Robin is told once that it didn't go ahead, with no reason.
    assert _rider_told_of_lapse(db) == [(joins.lapsed_title(BARN_NAME), joins.lapsed_summary(BARN_NAME))]


def test_a_link_sent_again_starts_a_new_wait(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    [first] = _waits(db)
    from routes.invites import hash_token
    fresh = uuid4().hex
    db.invites.update_one({"id": iid}, {"$set": {"token_hash": hash_token(fresh), "expires_at": (
        datetime.now(timezone.utc) + timedelta(days=7)).isoformat()}})   # as resend writes it
    assert _barn_row(client, db, iid)["awaiting_guardian"] is False
    assert _asks(client, headers["pat_parent"]) == []
    assert _accept(client, fresh).status_code == 409
    statuses = {w["id"]: w["status"] for w in _waits(db)}
    assert statuses[first["id"]] == "lapsed" and sorted(statuses.values()) == ["lapsed", "waiting"]
    [ask] = _asks(client, headers["pat_parent"])
    assert ask["id"] != first["id"] and len(sent.seen) == 2


# ---------------------------------------------------------------- an owner record's invitation

def test_an_owner_records_invitation_waits_too(client, isolated_app_database, monkeypatch, sent):
    from core import hlc_features
    from test_owner_record_invitation import PAT, _accept as accept_owner, _admin, _world as owner_world
    monkeypatch.setenv(hlc_features.ENV_VAR, "owner_invitations,identity_authority")
    _on(monkeypatch)
    db = isolated_app_database
    owner_world(db)
    db.users.update_one({"id": PAT}, {"$set": {"birthdate": TEEN, "minor_status": "minor_13_to_17"}})
    db.student_profiles.insert_one({"id": "sp_pat", "barn_id": "pat_home", "display_name": "Pat Owner",
                                    "linked_user_id": PAT, "birthdate": TEEN})
    guardian = _adult(db, "pat_parent")
    db.guardian_links.insert_one({"id": "gl_pat", "guardian_user_id": "pat_parent", "student_profile_id": "sp_pat",
                                  "barn_id": "pat_home", "status": "active",
                                  "authority_scopes": ["ACCOUNT_CREATION", "COMMUNICATION"],
                                  "created_at": "2026-09-01T00:00:00+00:00"})
    token = _owner_token(client, sent)
    sent.seen.clear()
    r = accept_owner(client, token)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "awaiting_guardian"               # the page shows detail.message
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None
    link = client.get("/api/owners/own_rec/link", headers=_admin()).json()
    assert link["invitation"]["awaiting_guardian"] is True and "pat_parent" not in str(link)
    [ask] = _asks(client, guardian)
    assert ask["role"] == "horse_owner"
    agreed = _answer(client, guardian, ask["id"], "agree")
    assert agreed.status_code == 200, agreed.text
    assert db.owners.find_one({"id": "own_rec"})["linked_user_id"] == PAT
    [linked] = list(db.audit_log.find({"action": "owner_record.linked"}, {"_id": 0}))
    assert linked["actor_user_id"] == PAT and linked["barn_id"] == "barn_r002"    # as the owner's own accept files it
    assert "pat_parent" not in str(linked)


def test_an_owner_records_decline_is_shown_to_the_barn_without_who(client, isolated_app_database, monkeypatch, sent):
    from core import hlc_features
    from test_owner_record_invitation import PAT, _accept as accept_owner, _admin, _world as owner_world
    monkeypatch.setenv(hlc_features.ENV_VAR, "owner_invitations,identity_authority")
    _on(monkeypatch)
    db = isolated_app_database
    owner_world(db)
    db.users.update_one({"id": PAT}, {"$set": {"birthdate": TEEN, "minor_status": "minor_13_to_17"}})
    db.student_profiles.insert_one({"id": "sp_pat", "barn_id": "pat_home", "display_name": "Pat Owner",
                                    "linked_user_id": PAT, "birthdate": TEEN})
    guardian = _adult(db, "pat_parent")
    db.guardian_links.insert_one({"id": "gl_pat", "guardian_user_id": "pat_parent", "student_profile_id": "sp_pat",
                                  "barn_id": "pat_home", "status": "active",
                                  "authority_scopes": ["ACCOUNT_CREATION"], "created_at": "2026-09-01T00:00:00+00:00"})
    accept_owner(client, _owner_token(client, sent))
    [ask] = _asks(client, guardian)
    assert _answer(client, guardian, ask["id"], "decline").status_code == 200
    link = client.get("/api/owners/own_rec/link", headers=_admin()).json()
    assert link["invitation"] is None and link["invitation_declined_at"]
    assert "pat_parent" not in str(link)
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


# ---------------------------------------------------------------- startup

def test_startup_builds_the_one_open_wait_index():
    import ast
    from pathlib import Path
    from core import lifespan
    tree = ast.parse(Path(lifespan.__file__).read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
             and ast.unparse(node.value.func) == "guardian_first_joins.ensure_indexes"]
    assert len(calls) == 1


def test_a_double_press_opens_one_wait(isolated_app_database):
    """The index startup builds holds one open wait per invitation; a settled wait leaves it."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.errors import DuplicateKeyError
    db = isolated_app_database

    async def build():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await joins.ensure_indexes(mongo[db.name])
        finally:
            mongo.close()

    asyncio.run(build())
    row = {"kind": joins.BARN_INVITE, "invitation_id": "inv_1", "status": joins.WAITING}
    db[joins.COLLECTION].insert_one({"id": "gjw_1", **row})
    with pytest.raises(DuplicateKeyError):
        db[joins.COLLECTION].insert_one({"id": "gjw_2", **row})
    db[joins.COLLECTION].insert_one({"id": "gjw_3", **row, "status": joins.LAPSED})


# ---------------------------------------------------------------- the agreement checks again (Care and Safety, 24 Dec)
def _robin_changes(db, monkeypatch, case):
    if case == "account_not_current":
        db.users.update_one({"id": RIDER}, {"$set": {"account_status": "disabled"}})
    elif case == "address_moved":
        db.users.update_one({"id": RIDER}, {"$set": {"email": "robin.elsewhere@example.test"}})
    elif case == "barn_gone":
        db.barns.delete_one({"id": OTHER})
    elif case == "guardian_managed":
        from core import guardian_managed_login

        async def managed(_db, user):
            return user.get("id") == RIDER
        monkeypatch.setenv("IDENTITY_FEATURES", "guardian_first_joins,under_13_guardian_profiles")
        monkeypatch.setattr(guardian_managed_login, "guardian_managed", managed)


@pytest.mark.parametrize("case", ["account_not_current", "address_moved", "barn_gone", "guardian_managed"])
def test_an_agreement_runs_the_minors_own_checks_again_and_grants_nothing_when_one_fails(
        client, isolated_app_database, monkeypatch, sent, case):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    [ask] = _asks(client, headers["pat_parent"])
    _robin_changes(db, monkeypatch, case)
    r = _answer(client, headers["pat_parent"], ask["id"], "agree")
    words = ("This invitation's barn no longer exists. The barn can send a new invitation." if case == "barn_gone"
             else joins.cant_join_sentence("Robin", BARN_NAME))
    assert (r.status_code, r.json()["detail"]) == (409, words), r.text
    assert _joined(db) == 0 and db.invites.find_one({"id": iid})["status"] == "pending"
    [wait] = _waits(db)
    assert wait["status"] == "lapsed" and "answering" not in wait
    assert wait["lapsed_reason"] == {"account_not_current": "account_not_current", "barn_gone": "barn_gone"}.get(
        case, "account_changed")
    assert _asked_in_app(db) == []
    # Robin is told it didn't go ahead, by the barn's name even once the barn is gone.
    assert _rider_told_of_lapse(db) == [(joins.lapsed_title(BARN_NAME), joins.lapsed_summary(BARN_NAME))]


@pytest.mark.parametrize("answer", ["agree", "decline"])
def test_a_rider_no_longer_a_minor_decides_for_themselves(client, isolated_app_database, monkeypatch, sent, answer):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    [ask] = _asks(client, headers["pat_parent"])
    db.users.update_one({"id": RIDER}, {"$set": {"birthdate": ADULT}})
    db.student_profiles.update_one({"id": "sp_robin"}, {"$set": {"birthdate": ADULT}})
    r = _answer(client, headers["pat_parent"], ask["id"], answer)
    assert (r.status_code, r.json()["detail"]) == (409, joins.own_decision_sentence("Robin", BARN_NAME)), r.text
    assert db.invites.find_one({"id": iid})["status"] == "pending" and _joined(db) == 0   # neither granted nor closed
    assert _waits(db)[0]["status"] == "lapsed" and _waits(db)[0]["lapsed_reason"] == "no_longer_minor"
    assert _rider_told_of_lapse(db) == [(joins.own_accept_title(BARN_NAME), joins.own_accept_summary(BARN_NAME))]
    mine = _accept(client, token)                                                          # Robin's own accept
    assert mine.status_code == 200, mine.text
    assert _joined(db) == 1


def test_an_age_that_cant_be_read_at_the_agreement_writes_nothing(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    [ask] = _asks(client, headers["pat_parent"])

    async def unreadable(_db, _user):
        raise terms_prompt.LinkedAgeUnreadable()
    monkeypatch.setattr(joins, "is_minor", unreadable)
    r = _answer(client, headers["pat_parent"], ask["id"], "agree")
    assert (r.status_code, r.json()["detail"]) == (503, joins.UNREADABLE), r.text
    [wait] = _waits(db)
    assert wait["status"] == "waiting" and "answering" not in wait                    # the wait stands, free to answer
    assert _joined(db) == 0 and db.invites.find_one({"id": iid})["status"] == "pending"


def test_a_guardian_whose_link_ends_while_answering_is_refused(client, isolated_app_database, monkeypatch, sent):
    _on(monkeypatch)
    db = isolated_app_database
    _, token, headers = _world(db)
    _accept(client, token)
    [ask] = _asks(client, headers["pat_parent"])
    take = joins._take_lease

    async def ends_then_takes(_db, row, gid):
        db.guardian_links.update_one({"id": "gl_pat_parent"}, {"$set": {"status": "ended"}})
        return await take(_db, row, gid)
    monkeypatch.setattr(joins, "_take_lease", ends_then_takes)
    r = _answer(client, headers["pat_parent"], ask["id"], "agree")
    assert (r.status_code, r.json()["detail"]) == (404, joins.NOT_LISTED), r.text
    assert _joined(db) == 0 and "answering" not in _waits(db)[0]


def test_an_owner_records_agreement_checks_the_address_again(client, isolated_app_database, monkeypatch, sent):
    from core import hlc_features
    from test_owner_record_invitation import PAT, _accept as accept_owner, _world as owner_world
    monkeypatch.setenv(hlc_features.ENV_VAR, "owner_invitations,identity_authority")
    _on(monkeypatch)
    db = isolated_app_database
    owner_world(db)
    db.users.update_one({"id": PAT}, {"$set": {"birthdate": TEEN, "minor_status": "minor_13_to_17"}})
    db.student_profiles.insert_one({"id": "sp_pat", "barn_id": "pat_home", "display_name": "Pat Owner",
                                    "linked_user_id": PAT, "birthdate": TEEN})
    guardian = _adult(db, "pat_parent")
    db.guardian_links.insert_one({"id": "gl_pat", "guardian_user_id": "pat_parent", "student_profile_id": "sp_pat",
                                  "barn_id": "pat_home", "status": "active",
                                  "authority_scopes": ["ACCOUNT_CREATION", "COMMUNICATION"],
                                  "created_at": "2026-09-01T00:00:00+00:00"})
    assert accept_owner(client, _owner_token(client, sent)).status_code == 409
    [ask] = _asks(client, guardian)
    db.users.update_one({"id": PAT}, {"$set": {"email": "pat.elsewhere@example.test"}})
    r = _answer(client, guardian, ask["id"], "agree")
    pat = db.users.find_one({"id": PAT}, {"_id": 0})
    assert r.status_code == 409, r.text
    assert r.json()["detail"].startswith(f"{joins.first_name(pat)} can't join ") and "nothing was changed" in r.json()["detail"]
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None
    assert _waits(db)[0]["lapsed_reason"] == "account_changed"


def test_an_owner_records_agreement_links_nothing_while_owner_invitations_is_off(
        client, isolated_app_database, monkeypatch, sent):
    """The owner-record routes are behind owner_invitations, and so is the link a guardian's agreement makes. A wait
    opened with the switch on links nothing while it is off: the guardian is told it can't go ahead now, and the wait
    stands. With the switch on again, the same agreement links the record."""
    from core import hlc_features
    from test_owner_record_invitation import PAT, _accept as accept_owner, _memberships, _world as owner_world
    on, off = "owner_invitations,identity_authority", "identity_authority"
    monkeypatch.setenv(hlc_features.ENV_VAR, on)
    _on(monkeypatch)
    db = isolated_app_database
    owner_world(db)
    db.users.update_one({"id": PAT}, {"$set": {"birthdate": TEEN, "minor_status": "minor_13_to_17"}})
    db.student_profiles.insert_one({"id": "sp_pat", "barn_id": "pat_home", "display_name": "Pat Owner",
                                    "linked_user_id": PAT, "birthdate": TEEN})
    guardian = _adult(db, "pat_parent")
    db.guardian_links.insert_one({"id": "gl_pat", "guardian_user_id": "pat_parent", "student_profile_id": "sp_pat",
                                  "barn_id": "pat_home", "status": "active",
                                  "authority_scopes": ["ACCOUNT_CREATION", "COMMUNICATION"],
                                  "created_at": "2026-09-01T00:00:00+00:00"})
    assert accept_owner(client, _owner_token(client, sent)).status_code == 409
    [ask] = _asks(client, guardian)
    pat = db.users.find_one({"id": PAT}, {"_id": 0})

    monkeypatch.setenv(hlc_features.ENV_VAR, off)
    r = _answer(client, guardian, ask["id"], "agree")
    assert (r.status_code, r.json().get("detail")) == (409, joins.cant_join_sentence(joins.first_name(pat), "R002 Barn")), r.text
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None and _memberships(db) == []
    assert db.audit_log.find_one({"action": "owner_record.linked"}) is None
    [wait] = _waits(db)
    assert wait["status"] == "waiting" and "answering" not in wait and "lapsed_reason" not in wait

    monkeypatch.setenv(hlc_features.ENV_VAR, on)
    again = _answer(client, guardian, ask["id"], "agree")
    assert again.status_code == 200, again.text
    assert db.owners.find_one({"id": "own_rec"})["linked_user_id"] == PAT and _waits(db)[0]["status"] == "agreed"


@pytest.mark.parametrize("via", ["own_accept", "link_page", "guardian_list"])
def test_a_rider_who_turns_18_while_waiting_joins_by_their_own_accept(
        client, isolated_app_database, monkeypatch, sent, via):
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    assert len(_asked_in_app(db)) == 1
    db.users.update_one({"id": RIDER}, {"$set": {"birthdate": ADULT}})
    db.student_profiles.update_one({"id": "sp_robin"}, {"$set": {"birthdate": ADULT}})
    if via == "link_page":   # the link opens on the normal accept, not the wait
        page = client.get("/api/invites/verify", params={"token": token})
        assert page.status_code == 200 and page.json()["awaiting_guardian"] is False, page.text
    elif via == "guardian_list":
        assert _asks(client, headers["pat_parent"]) == []
    if via != "own_accept":   # read there, the wait lapsed, and Robin is told once that it's theirs to accept
        [wait] = _waits(db)
        assert (wait["status"], wait["lapsed_reason"]) == ("lapsed", joins.NO_LONGER_MINOR)
        assert _rider_told_of_lapse(db) == [(joins.own_accept_title(BARN_NAME), joins.own_accept_summary(BARN_NAME))]
    mine = _accept(client, token)
    assert mine.status_code == 200, mine.text
    assert _joined(db) == 1 and db.invites.find_one({"id": iid})["status"] == "accepted"
    [wait] = _waits(db)                                                       # closed, with no wait opened again
    assert wait["status"] == "lapsed" and wait["lapsed_reason"] == (
        "own_accept" if via == "own_accept" else joins.NO_LONGER_MINOR)
    assert _asked_in_app(db) == []
    if via == "own_accept":   # they joined: nothing to tell them
        assert _rider_told_of_lapse(db) == []


def test_two_lapses_at_once_lapse_the_wait_once_and_tell_the_rider_once(client, isolated_app_database, monkeypatch, sent):
    """A lapse made on a read is one compare-and-set write: of two at once, one lapses the wait, and only it tells."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    _on(monkeypatch)
    db = isolated_app_database
    _, token, _headers = _world(db)
    _accept(client, token)
    [wait] = _waits(db)
    told = []
    tell = joins._tell_minor_lapsed

    async def counted(_db, row, reason):
        told.append(reason)
        await tell(_db, row, reason)
    monkeypatch.setattr(joins, "_tell_minor_lapsed", counted)

    async def both():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:   # two reasons, so a second write that matched would change the row, and would tell
            await asyncio.gather(joins._lapse(mongo[db.name], wait, "invitation_closed"),
                                 joins._lapse(mongo[db.name], wait, joins.NO_LONGER_MINOR))
        finally:
            mongo.close()
    asyncio.run(both())
    [after] = _waits(db)
    assert after["status"] == "lapsed" and told == [after["lapsed_reason"]], told
    assert len(_rider_told_of_lapse(db)) == 1


def test_an_age_that_cant_be_read_on_a_list_leaves_the_wait_as_it_is(client, isolated_app_database, monkeypatch, sent):
    """Only the agreement and the accept answer 503; a list read keeps the wait, and the rest of the list answers."""
    _on(monkeypatch)
    db = isolated_app_database
    iid, token, headers = _world(db)
    _accept(client, token)
    other, _ = _invitation(db, role="parent")                                # another invitation on the barn's list

    async def unreadable(_db, _user):
        raise terms_prompt.LinkedAgeUnreadable()
    monkeypatch.setattr(joins, "is_minor", unreadable)
    listed = client.get("/api/invites", headers=_manager(db))
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()}
    assert rows[iid]["awaiting_guardian"] is True and rows[other]["awaiting_guardian"] is False
    [ask] = _asks(client, headers["pat_parent"])                              # the guardian's list answers too
    page = client.get("/api/invites/verify", params={"token": token})
    assert page.status_code == 200 and page.json()["awaiting_guardian"] is True
    [wait] = _waits(db)
    assert wait["status"] == "waiting" and ask["id"] == wait["id"]
    assert _rider_told_of_lapse(db) == [] and len(_asked_in_app(db)) == 1

