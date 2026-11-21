"""Founder 14b and the lead's six conditions (9 Nov 2026, 19:52Z): barn management invites an owner record's owner, and
accepting links the record to their account (core/owner_record_links.py), the first writer of that link.

1. Only by accepting an invitation from that record: single-use, bound to the record and barn, expiring; an account
   with the same email never links on its own.
2. The accepting account's verified email equals the record's email at sending (trimmed, lowercased); a changed email
   kills the invitation; never by name.
3. Link and unlink are audited.
4. Barn management sees and undoes the link, and the owner's decision rights go with it.
5. One account per record; an invitation to a linked record is refused, naming who at the barn can act.
6. Behind HLC_FEATURES=owner_invitations (off).
Real app and Mongo. No mail is sent (the key is blanked; the mailer only logs, so the test reads the dev link).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from core import hlc_features
from core import owner_record_links as links
from test_ff06_r002_identity_requests import ADMIN, BARN, URL, _admin, _ask, _headers, _rid, _seed, _trainer

PAT = "r002_pat"
EMAIL = "pat.owner@example.com"


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "owner_invitations,identity_authority")
    monkeypatch.setenv("RESEND_API_KEY", "")


def _world(db, *, pat_email=EMAIL, verified=True):
    _seed(db, owner="own_rec")
    db.users.update_one({"id": ADMIN}, {"$set": {"full_name": "Ada Admin"}})
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN, "full_name": "Pat Owner", "email": "  Pat.Owner@Example.com "})
    db.users.insert_one({"id": PAT, "email": pat_email, "full_name": "Pat Owner", "role": "horse_owner", "barn_id": "pat_home",
                         "email_verified": verified, "account_status": "active", "role_status": "active", "minor_status": "adult"})


def _private(db):
    db.users.update_one({"id": PAT}, {"$set": {"barn_id": f"acct_owner_{PAT}", "workspace": "private"}})


def _memberships(db, barn=BARN):
    return list(db.account_memberships.find({"user_id": PAT, "barn_id": barn}, {"_id": 0}))


def _invite(client, headers=None):
    return client.post("/api/owners/own_rec/invitations", headers=headers or _admin())


def _token(sent):
    return parse_qs(urlparse(sent.json()["dev_accept_url"]).query)["token"][0]


def _accept(client, token, uid=PAT):
    return client.post("/api/owner-invitations/accept", json={"token": token}, headers=_headers(uid, "horse_owner"))


def _audits(db, action):
    return list(db.audit_log.find({"action": action, "resource_id": "own_rec"}, {"_id": 0}))


def test_with_the_switch_off_nothing_is_offered(client, isolated_app_database, monkeypatch):
    _world(isolated_app_database)
    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    assert _invite(client).status_code == 404
    assert client.post("/api/owner-invitations/accept", json={"token": "x"}, headers=_headers(PAT, "horse_owner")).status_code == 404
    # Every route, before anything else is checked: no body, or no sign-in, is still a plain 404.
    assert client.post("/api/owner-invitations/accept", headers=_headers(PAT, "horse_owner")).status_code == 404
    assert client.post("/api/owner-invitations/accept", json={"token": "x"}).status_code == 404
    assert client.get("/api/owners/own_rec/link").status_code == 404


def test_the_invited_verified_owner_links_the_record_once_and_it_is_audited(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    sent = _invite(client)
    assert sent.status_code == 200, sent.text
    assert sent.json()["email"] == EMAIL   # trimmed and lowercased at sending
    token = _token(sent)
    stored = db[links.COLLECTION].find_one({"id": sent.json()["id"]}, {"_id": 0})
    assert "token" not in stored and stored["token_hash"] == links.hash_token(token) and stored["owner_record_id"] == "own_rec"
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None   # an account with the email: still not linked
    accepted = _accept(client, token)
    assert accepted.status_code == 200, accepted.text
    record = db.owners.find_one({"id": "own_rec"}, {"_id": 0})
    assert record["linked_user_id"] == PAT and record["linked_via_invitation_id"] == sent.json()["id"]
    [linked] = _audits(db, "owner_record.linked")
    assert linked["actor_user_id"] == PAT and linked["metadata"]["invitation_id"] == sent.json()["id"]
    assert _audits(db, "owner_record.invitation_sent")[0]["actor_user_id"] == ADMIN
    assert _accept(client, token).status_code == 404   # single use
    view = client.get("/api/owners/own_rec/link", headers=_admin()).json()
    assert view["linked_user_id"] == PAT and view["linked_name"] == "Pat Owner"


@pytest.mark.parametrize("pat_email,verified", [("someone.else@example.com", True), (EMAIL, False)])
def test_only_the_invited_verified_inbox_links_it(client, isolated_app_database, pat_email, verified):
    db = isolated_app_database
    _world(db, pat_email=pat_email, verified=verified)
    refused = _accept(client, _token(_invite(client)))
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "owner_invitation_wrong_account"
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def test_a_record_email_changed_after_sending_kills_the_invitation(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    token = _token(_invite(client))
    db.owners.update_one({"id": "own_rec"}, {"$set": {"email": "new.address@example.com"}})
    assert _accept(client, token).status_code == 404
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def test_an_expired_invitation_links_nothing(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    token = _token(_invite(client))
    gone = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db[links.COLLECTION].update_one({"owner_record_id": "own_rec"}, {"$set": {"expires_at": gone}})
    assert _accept(client, token).status_code == 404


def test_a_new_invitation_replaces_the_one_before(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    first = _token(_invite(client))
    second = _token(_invite(client))
    assert _accept(client, first).status_code == 404
    assert _accept(client, second).status_code == 200


def test_a_linked_record_refuses_another_invitation_and_names_who_can_act(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    assert _accept(client, _token(_invite(client))).status_code == 200
    again = _invite(client)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "owner_record_linked"
    assert "Ada Admin at the barn can undo the link" in again.json()["detail"]["message"]


def test_only_barn_management_invites_reads_or_undoes_the_link(client, isolated_app_database):
    _world(isolated_app_database)
    assert _invite(client, _trainer()).status_code == 403
    assert client.get("/api/owners/own_rec/link", headers=_trainer()).status_code == 403
    assert client.post("/api/owners/own_rec/unlink", headers=_trainer()).status_code == 403


def test_the_linked_owner_decides_and_undoing_the_link_takes_that_away(client, isolated_app_database):
    """Founder 14b end to end: a request waiting on an owner nobody could reach is sent to them once they link; they
    decide as the owner; after the barn undoes the link they can't, and the unlink is audited."""
    db = isolated_app_database
    _world(db)
    # Pat signed up on their own (a private workspace): accepting makes them a member of the barn (the lead, 21:31Z).
    _private(db)
    db.users.delete_one({"id": ADMIN})   # nobody at the barn either, so the request waits unnotified
    db.users.insert_one({"id": "r002_mgr", "email": "mgr@example.com", "full_name": "Mo Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    manager = _headers("r002_mgr", "barn_manager")
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _accept(client, _token(_invite(client, manager))).status_code == 200
    told = db.notifications.find_one({"user_id": PAT, "event_type": "horse_identity.requested"})
    assert told, "the waiting request reaches the newly linked owner"
    pat = _headers(PAT, "horse_owner")
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "Papers say Morgan"}, headers=pat).status_code == 200
    rid2 = _rid(_ask(client, _trainer(), {"color": "Bay"}))
    assert client.post("/api/owners/own_rec/unlink", headers=manager).status_code == 200
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None
    assert client.post(f"{URL}/requests/{rid2}/accept", json={}, headers=pat).status_code in (403, 404)
    [unlinked] = _audits(db, "owner_record.unlinked")
    assert unlinked["actor_user_id"] == "r002_mgr" and unlinked["metadata"]["user_id"] == PAT


def test_a_record_naming_any_account_counts_as_linked(client, isolated_app_database):
    """Condition 5 counts every field a reader takes as an account, account_user_id included (care_item_instructions,
    horse_owner_needed and the owners list read it), so such a record is never linked to a second account."""
    db = isolated_app_database
    _world(db)
    db.owners.update_one({"id": "own_rec"}, {"$set": {"account_user_id": "someone_paying"}})
    refused = _invite(client)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "owner_record_linked"


def test_the_owner_picker_stops_saying_no_account_once_linked(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    label = lambda: next(o["label"] for o in client.get("/api/horses/owner-options", headers=_admin()).json()
                         if o["id"] == "own_rec")
    assert label() == "Pat Owner (no account yet)"
    assert _accept(client, _token(_invite(client))).status_code == 200
    assert label() == "Pat Owner (owner record)"


def test_an_invitation_claimed_by_another_request_meanwhile_links_nothing(client, isolated_app_database, monkeypatch):
    """Condition 1, single use under a race: if another request claims the invitation after this one read it as
    pending, the claim (filtered on pending) fails and this request links nothing."""
    db = isolated_app_database
    _world(db)
    token = _token(_invite(client))
    real = links.refuse_if_linked

    async def claimed_meanwhile(app_db, record):
        await app_db[links.COLLECTION].update_one({"owner_record_id": "own_rec", "status": links.PENDING},
                                                  {"$set": {"status": links.ACCEPTED, "accepted_by_user_id": "other"}})
        return await real(app_db, record)

    monkeypatch.setattr(links, "refuse_if_linked", claimed_meanwhile)
    assert _accept(client, token).status_code == 404
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def test_accepting_from_a_private_workspace_joins_the_barn_as_an_owner(client, isolated_app_database):
    """The lead's ruling (9 Nov 21:31Z): accepting makes the owner a member of the record's barn with the owner role a
    barn's owner invitation grants, so they can open the horse; the membership is on the link's audit row."""
    db = isolated_app_database
    _world(db)
    _private(db)
    pat = _headers(PAT, "horse_owner")
    assert client.get("/api/horses/h_comet", headers=pat).status_code in (403, 404)
    accepted = _accept(client, _token(_invite(client)))
    assert accepted.status_code == 200 and accepted.json()["joined_barn"] is True
    user = db.users.find_one({"id": PAT})
    assert (user["barn_id"], user["role"], user["workspace"]) == (BARN, "horse_owner", "barn")
    [row] = _memberships(db)
    assert (row["role"], row["membership_status"], row["is_primary"]) == ("horse_owner", "active", True)
    [linked] = _audits(db, "owner_record.linked")
    assert linked["metadata"]["membership"]["attached"] is True and linked["metadata"]["membership"]["role"] == "horse_owner"
    assert client.get("/api/horses/h_comet", headers=pat).status_code == 200


def test_an_account_in_another_barn_keeps_it_and_gains_this_one(client, isolated_app_database):
    db = isolated_app_database
    _world(db)   # Pat's account belongs to "pat_home"
    assert _accept(client, _token(_invite(client))).status_code == 200
    user = db.users.find_one({"id": PAT})
    assert (user["barn_id"], user["role"]) == ("pat_home", "horse_owner")
    [row] = _memberships(db)
    assert (row["role"], row["is_primary"]) == ("horse_owner", False)


def test_a_member_of_the_barn_keeps_their_role_and_nothing_is_added(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.users.update_one({"id": PAT}, {"$set": {"barn_id": BARN, "role": "rider"}})   # a client of the barn, not staff
    assert _accept(client, _token(_invite(client))).status_code == 200
    assert db.users.find_one({"id": PAT})["role"] == "rider"
    assert _memberships(db) == []
    [linked] = _audits(db, "owner_record.linked")
    assert linked["metadata"]["membership"] == {"attached": False, "barn_id": BARN, "role": "rider", "home_barn": True}


def test_undoing_the_link_leaves_the_membership_and_says_who_can_remove_it(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _private(db)
    assert _accept(client, _token(_invite(client))).status_code == 200
    undone = client.post("/api/owners/own_rec/unlink", headers=_admin())
    assert undone.status_code == 200
    assert "Pat Owner no longer decides" in undone.json()["message"]
    assert "stays a member of the barn. Ada Admin can remove them from the barn's members." in undone.json()["message"]
    assert db.users.find_one({"id": PAT})["barn_id"] == BARN and _memberships(db)[0]["membership_status"] == "active"


def test_a_failed_membership_undoes_the_link(client, isolated_app_database, monkeypatch):
    """Never linked to a barn the owner can't open: if joining fails, the link and the invitation go with it."""
    db = isolated_app_database
    _world(db)
    token = _token(_invite(client))

    async def broken(*args, **kwargs):
        raise RuntimeError("membership store unavailable")

    monkeypatch.setattr(links, "join_barn", broken)
    with pytest.raises(RuntimeError):
        _accept(client, token)
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None
    assert db[links.COLLECTION].find_one({"owner_record_id": "own_rec"})["status"] == links.REVOKED


@pytest.mark.parametrize("who", ["sender", "barn_trainer", "manager_by_membership"])
def test_no_one_at_the_barn_can_stand_in_for_the_owner(client, isolated_app_database, who):
    """Founder 14b is the owner reviewing the barn's requests. Even with the record's email set to their own, the
    sender, staff of the barn, or management by an added membership can't accept and then decide as the owner."""
    db = isolated_app_database
    _world(db)
    if who == "sender":
        db.users.update_one({"id": ADMIN}, {"$set": {"email": EMAIL, "email_verified": True}})
        uid, role = ADMIN, "admin"
    else:
        uid, role = PAT, "horse_owner"
        if who == "barn_trainer":
            db.users.update_one({"id": PAT}, {"$set": {"barn_id": BARN, "role": "trainer"}})
        else:
            db.account_memberships.insert_one({"id": "m_pat", "user_id": PAT, "barn_id": BARN, "role": "barn_manager",
                                               "membership_status": "active", "account_type": "facility"})
    token = _token(_invite(client))
    refused = client.post("/api/owner-invitations/accept", json={"token": token}, headers=_headers(uid, role))
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "owner_invitation_barn_staff"
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def test_a_record_email_edited_during_accepting_links_nothing(client, isolated_app_database, monkeypatch):
    """Condition 2 under a race: the email is edited after this request checked it; the link write (filtered on the
    email it read) links nothing."""
    db = isolated_app_database
    _world(db)
    token = _token(_invite(client))
    real = links.refuse_if_linked

    async def edited_meanwhile(app_db, record):
        await app_db.owners.update_one({"id": "own_rec"}, {"$set": {"email": "someone.new@example.com"}})
        return await real(app_db, record)

    monkeypatch.setattr(links, "refuse_if_linked", edited_meanwhile)
    assert _accept(client, token).status_code == 404
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def test_an_account_with_no_verification_flag_counts_as_its_inbox(client, isolated_app_database):
    """core/config.inbox_proven, the codebase's rule for binding anything addressed to an email: a missing flag is a
    legacy account or one made by accepting an emailed barn invite; only an explicit False is unproven."""
    db = isolated_app_database
    _world(db)
    db.users.update_one({"id": PAT}, {"$unset": {"email_verified": ""}})
    assert _accept(client, _token(_invite(client))).status_code == 200


def _elsewhere(db):
    db.barns.insert_one({"id": "other_b", "name": "Other Barn", "status": "active"})
    db.account_memberships.insert_one({"id": "m_other", "user_id": PAT, "barn_id": "other_b", "role": "horse_owner",
                                       "membership_status": "active", "account_type": "facility", "source": "invite"})


def test_a_member_switched_to_another_barn_still_keeps_their_role(client, isolated_app_database):
    """Membership is judged on the account as stored, never the request's active-barn view."""
    db = isolated_app_database
    _world(db)
    db.users.update_one({"id": PAT}, {"$set": {"barn_id": BARN, "role": "rider"}})
    _elsewhere(db)
    accepted = client.post("/api/owner-invitations/accept", json={"token": _token(_invite(client))},
                           headers={**_headers(PAT, "rider"), "X-Active-Barn": "other_b"})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["joined_barn"] is False and accepted.json()["home_barn"] is True
    assert _memberships(db) == [] and db.users.find_one({"id": PAT})["role"] == "rider"


def test_staff_switched_to_another_barn_are_still_refused(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.users.update_one({"id": PAT}, {"$set": {"barn_id": BARN, "role": "trainer"}})
    _elsewhere(db)
    refused = client.post("/api/owner-invitations/accept", json={"token": _token(_invite(client))},
                          headers={**_headers(PAT, "trainer"), "X-Active-Barn": "other_b"})
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "owner_invitation_barn_staff"


def test_a_failed_membership_puts_a_moved_account_back(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    _private(db)
    token = _token(_invite(client))
    from core import account_memberships

    async def broken(*args, **kwargs):
        raise RuntimeError("membership store unavailable")

    monkeypatch.setattr(account_memberships, "upsert_invite_membership", broken)
    with pytest.raises(RuntimeError):
        _accept(client, token)
    user = db.users.find_one({"id": PAT})
    assert (user["barn_id"], user["role"], user["workspace"]) == (f"acct_owner_{PAT}", "horse_owner", "private")
    assert "joined_via_invite_id" not in user
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def test_a_dead_invitation_is_not_shown_as_waiting(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _invite(client)
    assert client.get("/api/owners/own_rec/link", headers=_admin()).json()["invitation"]["email"] == EMAIL
    db.owners.update_one({"id": "own_rec"}, {"$set": {"email": "new.address@example.com"}})
    assert client.get("/api/owners/own_rec/link", headers=_admin()).json()["invitation"] is None


def _second_manager(db):
    db.users.insert_one({"id": "r002_mgr2", "email": "mgr2@example.com", "full_name": "Mo Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})


def test_each_link_is_told_to_the_barns_other_management(client, isolated_app_database):
    """The lead (9 Nov 21:58Z): a second pair of eyes at the barn. The barn's other management hears of each link,
    with the horses, the linked account's name and email, and who sent the invitation; the sender isn't told."""
    db = isolated_app_database
    _world(db)
    _second_manager(db)
    sent = _invite(client)
    assert _accept(client, _token(sent)).status_code == 200
    [notice] = list(db.notifications.find({"event_type": "owner_record.linked"}, {"_id": 0}))
    assert notice["user_id"] == "r002_mgr2" and notice["link"] == "/owners"
    assert "Pat Owner (pat.owner@example.com) accepted the owner invitation Ada Admin sent" in notice["summary"]
    assert "h_comet" in notice["subject_horse_ids"] and "was added on" not in notice["summary"]
    [linked] = _audits(db, "owner_record.linked")
    assert linked["metadata"]["second_reviewer"] == "told the barn's other management"
    assert linked["metadata"]["told_user_ids"] == ["r002_mgr2"]


def test_a_sender_who_is_the_only_manager_is_recorded_as_no_second_reviewer(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    assert _accept(client, _token(_invite(client))).status_code == 200
    assert db.notifications.count_documents({"event_type": "owner_record.linked"}) == 0
    [linked] = _audits(db, "owner_record.linked")
    assert linked["metadata"]["second_reviewer"] == "no second reviewer at the barn"


def test_a_record_added_lately_says_when_its_email_was_set(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _second_manager(db)
    db.owners.update_one({"id": "own_rec"}, {"$set": {"created_at": datetime.now(timezone.utc).isoformat()}})
    assert _accept(client, _token(_invite(client))).status_code == 200
    [notice] = list(db.notifications.find({"event_type": "owner_record.linked"}, {"_id": 0}))
    assert "The owner record, and so its email, was added on" in notice["summary"]


def test_a_record_added_lately_by_quick_add_names_who_added_it(client, isolated_app_database):
    """A record added from the Owners page goes through Quick Add: its _id names the receipt, which keeps who added
    it. The notice says who set the email and when, from that existing record only."""
    db = isolated_app_database
    _world(db)
    _second_manager(db)
    row = db.owners.find_one({"id": "own_rec"}, {"_id": 0})
    db.owners.delete_one({"id": "own_rec"})
    db.owners.insert_one({**row, "_id": "quickadd:rcpt_1", "created_at": datetime.now(timezone.utc).isoformat()})
    db.quick_add_command_receipts.insert_one({"_id": "rcpt_1", "actor_id": ADMIN, "barn_id": BARN, "adapter": "quick_add_owner"})
    assert _accept(client, _token(_invite(client))).status_code == 200
    [notice] = list(db.notifications.find({"event_type": "owner_record.linked"}, {"_id": 0}))
    assert "The owner record, and so its email, was added by Ada Admin on" in notice["summary"]


def test_a_link_made_another_way_is_not_this_screens_to_undo(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.owners.update_one({"id": "own_rec"}, {"$set": {"linked_user_id": PAT}})   # not by an invitation
    view = client.get("/api/owners/own_rec/link", headers=_admin()).json()
    assert view["linked_user_id"] is None and view["other_links"] == [PAT]
    assert client.post("/api/owners/own_rec/unlink", headers=_admin()).status_code == 409
    assert db.owners.find_one({"id": "own_rec"})["linked_user_id"] == PAT


def test_undoing_fails_closed_when_the_audit_cannot_be_written(client, isolated_app_database, monkeypatch):
    """Condition 3: the audit row is the only trace of who removed a link, so with no audit nothing is removed."""
    db = isolated_app_database
    _world(db)
    assert _accept(client, _token(_invite(client))).status_code == 200
    from core import audit

    async def down(*args, **kwargs):
        raise audit.AuditUnavailable("owner_record.unlinked")

    monkeypatch.setattr(audit, "record_required", down)
    assert client.post("/api/owners/own_rec/unlink", headers=_admin()).status_code == 503
    assert db.owners.find_one({"id": "own_rec"})["linked_user_id"] == PAT


def test_a_childs_login_a_guardian_manages_is_refused(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    monkeypatch.setenv("IDENTITY_FEATURES", "under_13_guardian_profiles")
    from core import guardian_managed_login

    real = guardian_managed_login.guardian_managed

    async def managed(db_, user, **kwargs):   # only the accept's own check, not the sign-in gate
        import inspect
        if any(frame.filename.endswith("owner_record_links.py") for frame in inspect.stack()):
            return user.get("id") == PAT
        return await real(db_, user, **kwargs)

    monkeypatch.setattr(guardian_managed_login, "guardian_managed", managed)
    refused = _accept(client, _token(_invite(client)))
    assert refused.status_code == 403 and "parent or guardian" in refused.text
    [blocked] = list(db.audit_log.find({"action": "owner_invitation.accept_blocked"}, {"_id": 0}))
    assert blocked["metadata"]["reason_code"] == "guardian_managed"
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") is None


def _maker(db):
    from core import horse_profile_creators as creators
    db.users.insert_one({"id": "r002_maker", "email": "maker@example.com", "full_name": "Mae Maker", "role": "trainer",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    db[creators.COLLECTION].insert_one({"horse_id": "h_comet", "barn_id": BARN, "created_by_user_id": "r002_maker",
                                        "created_by_role": "trainer", "created_at": "2026-11-01T00:00:00+00:00"})


def _told(db, uid, rid):
    return db.notifications.find_one({"user_id": uid, "event_type": "horse_identity.requested", "event_id": {"$regex": rid}})


def test_a_request_the_profile_manager_held_goes_to_the_owner_once_linked(client, isolated_app_database):
    """Founder answer 18 (#1331): with the owner unreachable, the profile's manager is told and decides. Once the record
    is linked the owner decides, so they are told; the manager isn't told again, and the request says it reached them."""
    db = isolated_app_database
    _world(db)
    _private(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    held = db.horse_identity_requests.find_one({"id": rid})
    assert held["notification"].get("via") == "profile_manager" and _told(db, "r002_maker", rid)
    assert _accept(client, _token(_invite(client))).status_code == 200
    assert _told(db, PAT, rid), "the newly linked owner is told"
    after = db.horse_identity_requests.find_one({"id": rid})
    assert after["notification"]["state"] == "notified" and "via" not in after["notification"]
    assert db.notifications.count_documents({"user_id": "r002_maker", "event_type": "horse_identity.requested"}) == 1


def test_undoing_the_link_hands_waiting_requests_back_to_who_decides_now(client, isolated_app_database):
    """After an unlink the owner can't decide; the profile's manager does again, and is told."""
    db = isolated_app_database
    _world(db)
    _private(db)
    _maker(db)
    assert _accept(client, _token(_invite(client))).status_code == 200
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, PAT, rid) and not _told(db, "r002_maker", rid)
    assert client.post("/api/owners/own_rec/unlink", headers=_admin()).status_code == 200
    assert _told(db, "r002_maker", rid), "the profile's manager decides again, and is told"
    assert db.horse_identity_requests.find_one({"id": rid})["notification"].get("via") == "profile_manager"


def _join_requests(db):
    """Pat's own request to join this barn, Pat's to another barn, and someone else's to this barn, all pending."""
    db.barn_join_requests.insert_many([
        {"id": "bjr_pat_here", "user_id": PAT, "barn_id": BARN, "status": "pending", "requested_role": "horse_owner"},
        {"id": "bjr_pat_other", "user_id": PAT, "barn_id": "other_barn", "status": "pending", "requested_role": "horse_owner"},
        {"id": "bjr_someone", "user_id": "someone_else", "barn_id": BARN, "status": "pending", "requested_role": "rider"},
    ])


def _status(db, rid):
    return db.barn_join_requests.find_one({"id": rid}, {"_id": 0, "status": 1, "decided_at": 1})


def test_joining_by_an_owner_invitation_withdraws_the_persons_own_request_to_that_barn(client, isolated_app_database):
    """The lead, 15 Nov 2026, after 21n (#1479): accepting answers the person's own request to join that barn, so it does
    not linger, as a barn's invitation now does. Their request to another barn, and anyone else's, stay as they are."""
    db = isolated_app_database
    _world(db)
    _private(db)
    _join_requests(db)
    assert _accept(client, _token(_invite(client))).json()["joined_barn"] is True
    here = _status(db, "bjr_pat_here")
    assert here["status"] == "withdrawn" and here["decided_at"]
    assert _status(db, "bjr_pat_other")["status"] == "pending"
    assert _status(db, "bjr_someone")["status"] == "pending"


def test_an_account_in_another_barn_gaining_this_one_withdraws_its_request_here_too(client, isolated_app_database):
    db = isolated_app_database
    _world(db)   # Pat's account belongs to "pat_home"; this barn is added
    _join_requests(db)
    assert _accept(client, _token(_invite(client))).status_code == 200
    assert _status(db, "bjr_pat_here")["status"] == "withdrawn"
    assert _status(db, "bjr_pat_other")["status"] == "pending"


def test_an_earlier_decided_request_to_that_barn_is_left_as_it_was(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _private(db)
    db.barn_join_requests.insert_one({"id": "bjr_pat_declined", "user_id": PAT, "barn_id": BARN, "status": "declined",
                                      "decided_at": "2026-10-01T00:00:00+00:00", "requested_role": "horse_owner"})
    assert _accept(client, _token(_invite(client))).status_code == 200
    assert _status(db, "bjr_pat_declined") == {"status": "declined", "decided_at": "2026-10-01T00:00:00+00:00"}


def test_a_failed_withdrawal_never_fails_the_acceptance(client, isolated_app_database, monkeypatch):
    """Withdrawing the stale request is clean-up: if it fails, the person stays linked and a member, the invitation is
    accepted, and the request is simply left pending (an independent review of #1487)."""
    db = isolated_app_database
    _world(db)
    _private(db)
    _join_requests(db)

    async def broken(*args, **kwargs):
        raise RuntimeError("join requests store unavailable")

    monkeypatch.setattr(links, "withdraw_own_join_requests", broken)
    accepted = _accept(client, _token(_invite(client)))
    assert accepted.status_code == 200 and accepted.json()["joined_barn"] is True
    assert db.owners.find_one({"id": "own_rec"}).get("linked_user_id") == PAT
    assert db[links.COLLECTION].find_one({"owner_record_id": "own_rec"})["status"] == links.ACCEPTED
    assert _status(db, "bjr_pat_here")["status"] == "pending"


@pytest.mark.parametrize("role", ["trainer", "rider", "service_provider"])
def test_an_owner_invitation_never_overwrites_the_accounts_role(client, isolated_app_database, role):
    """The lead, 15 Nov 2026 (before HLC_FEATURES=owner_invitations goes on): only an account that is already a horse
    owner, or has no role yet, moves into the barn. A trainer, rider or provider keeps their role and private workspace
    and gains the barn as an added owner membership; the record is linked as for anyone."""
    db = isolated_app_database
    _world(db)
    _private(db)
    db.users.update_one({"id": PAT}, {"$set": {"role": role}})
    accepted = client.post("/api/owner-invitations/accept", json={"token": _token(_invite(client))},
                           headers=_headers(PAT, role))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["joined_barn"] is True
    user = db.users.find_one({"id": PAT})
    assert (user["role"], user["barn_id"], user["workspace"]) == (role, f"acct_owner_{PAT}", "private")
    assert "joined_via_invite_id" not in user
    [row] = _memberships(db)
    assert (row["role"], row["membership_status"], row["is_primary"]) == ("horse_owner", "active", False)
    assert db.owners.find_one({"id": "own_rec"})["linked_user_id"] == PAT


def test_an_account_with_no_role_yet_moves_in_as_the_owner(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _private(db)
    db.users.update_one({"id": PAT}, {"$unset": {"role": ""}})
    assert _accept(client, _token(_invite(client))).json()["joined_barn"] is True
    user = db.users.find_one({"id": PAT})
    assert (user["role"], user["barn_id"], user["workspace"]) == ("horse_owner", BARN, "barn")
    [row] = _memberships(db)
    assert row["is_primary"] is True


def test_a_fourth_invitation_to_one_address_in_a_day_is_refused_writing_nothing_and_a_failed_send_counts_for_nothing(
        client, isolated_app_database, monkeypatch):
    """The lead, 15 Nov 2026 (owner_invitations check 7, before promotion 78): with the R1 limits as shipped (three mails
    to one address in 24 hours, #1461), a send the mail provider refuses is given back; three sends are accepted; the
    fourth is refused before anything is written, and the invitation already sent stays the live one."""
    import mailer
    for name in ("OUTBOUND_INVITE_ADDRESS_CAP", "OUTBOUND_INVITE_PERSON_CAP", "OUTBOUND_INVITE_BARN_CAP",
                 "OUTBOUND_INVITE_NEVER_PAID_CAP", "OUTBOUND_INVITE_WINDOW_HOURS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    db = isolated_app_database
    _world(db)
    real_send = mailer.send

    async def provider_refuses(**kwargs):
        return {"status": "error"}

    monkeypatch.setattr(mailer, "send", provider_refuses)
    failed = _invite(client)
    assert failed.status_code == 200 and failed.json()["sent"] == "error"   # refused by the provider: given back
    monkeypatch.setattr(mailer, "send", real_send)
    for _ in range(3):                                                     # so three more still go out
        assert _invite(client).status_code == 200
    live = db[links.COLLECTION].find_one({"owner_record_id": "own_rec", "status": links.PENDING}, {"_id": 0})
    rows, sent = db[links.COLLECTION].count_documents({"owner_record_id": "own_rec"}), len(_audits(db, "owner_record.invitation_sent"))

    fourth = _invite(client)
    assert fourth.status_code == 429, fourth.text
    detail = fourth.json()["detail"]
    assert detail["code"] == "invitation_mail_limit" and detail["scope"] == "address"
    assert 0 < int(fourth.headers["Retry-After"]) <= 24 * 3600
    # Nothing written: no new invitation, the live one not revoked or replaced, no audit row.
    assert db[links.COLLECTION].count_documents({"owner_record_id": "own_rec"}) == rows
    assert db[links.COLLECTION].find_one({"id": live["id"]}, {"_id": 0})["status"] == links.PENDING
    assert len(_audits(db, "owner_record.invitation_sent")) == sent
