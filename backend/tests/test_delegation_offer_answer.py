"""FF-04-R004 PR 2 (Identity plan #1672, row 3): an offer is answered on the card, and the delegate is told of it.

With ``IDENTITY_FEATURES=delegation_acceptance`` on:
- **Acceptance re-checks the delegator** (the lead's ruling 6, #1672 comment 7246444357). Accepting makes the same check
  ``grant`` made, for the delegator at the moment of acceptance: a current member at this barn, in a role that
  delegates, holding each capability now (by role, or by a delegation of their own), each still delegable. If any of
  that no longer holds, accepting answers 409 "This offer can no longer be accepted" and changes nothing. Declining is
  not re-checked.
- **The delegate is told.** A new offer writes one in-app notice to the person it names, through the one notice
  writer, so C47 routes a minor's notice with their guardian. A notice that cannot be written leaves the offer
  standing.
- **The listing says who may answer.** The response carries ``acceptance_required``; an offer not yet answered carries
  ``can_respond`` (for the person it names, until it lapses) and ``can_withdraw`` (for the delegator or a manager).

With the switch off, no notice is written and the listing is unchanged; an offer left from a time the switch was on
carries ``can_withdraw`` (it can still be withdrawn) and never ``can_respond``.

Run in-process through the real app, on real MongoDB."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from core import delegation as dlg
from core.auth import create_token

BARN = "barn_r004b"
OTHER_BARN = "barn_r004b_other"
SWITCH = "delegation_acceptance"
CAP = "incident:resolve"
REASON = "Cover while away"

ADMIN = ("o_admin", "admin")
MANAGER = ("o_manager", "barn_manager")
TRAINER = ("o_trainer", "trainer")
GROOM = ("o_groom", "groom")
OWNER = ("o_owner", "barn_owner")
TEEN = ("o_teen", "groom")
PARENT = ("o_parent", "parent")
NOT_ANSWERABLE = "This offer can no longer be accepted"


def _switch(monkeypatch, on: bool) -> None:
    """Add or remove only this row's token, so any other identity switch the run has set is left as it was."""
    tokens = [t.strip() for t in os.environ.get("IDENTITY_FEATURES", "").split(",") if t.strip() and t.strip() != SWITCH]
    if on:
        tokens.append(SWITCH)
    if tokens:
        monkeypatch.setenv("IDENTITY_FEATURES", ",".join(tokens))
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


def _headers(who):
    uid, role = who
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "R004 Barn", "status": "active"},
                          {"id": OTHER_BARN, "name": "Other Barn", "status": "active"}])
    for (uid, role), name in ((ADMIN, "Ada Admin"), (MANAGER, "Max Manager"), (TRAINER, "Tess Trainer"),
                              (GROOM, "Gus Groom"), (OWNER, "Bea Owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})


def _offer(client, *, by=ADMIN, to=GROOM[0], cap=CAP, ends_at=None):
    end = ends_at or (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    r = client.post("/api/delegations", headers=_headers(by),
                    json={"to_user_id": to, "capabilities": [cap], "ends_at": end, "reason": REASON})
    assert r.status_code == 201, r.text
    return r.json()


def _respond(client, delegation_id, decision, *, who=GROOM):
    return client.post(f"/api/delegations/{delegation_id}/respond", headers=_headers(who), json={"decision": decision})


def _listing(client, who):
    r = client.get("/api/delegations", headers=_headers(who))
    assert r.status_code == 200, r.text
    return r.json()


def _row(db, delegation_id):
    return db.delegations.find_one({"id": delegation_id}, {"_id": 0})


def _audited(db, delegation_id):
    return [a["action"] for a in db.audit_log.find({"resource_type": "delegation", "resource_id": delegation_id})]


def _notices(db):
    return list(db.notifications.find({"event_type": "delegation.offered"}, {"_id": 0}))


# ----------------------------------------------------------------------------- the re-check at acceptance


def _role(db, who, role):
    db.users.update_one({"id": who[0]}, {"$set": {"role": role}})


CHANGES = {
    # The delegator's role here no longer holds the capability (safety_stop:lift is admin and barn_manager only).
    "their role no longer holds it": (MANAGER, "safety_stop:lift", lambda db, mp: _role(db, MANAGER, "trainer")),
    # Their role still holds it (a groom holds operations:write) but is no longer one that delegates.
    "their role no longer delegates": (TRAINER, "operations:write", lambda db, mp: _role(db, TRAINER, "groom")),
    "their role here is suspended": (TRAINER, CAP, lambda db, mp: db.users.update_one(
        {"id": TRAINER[0]}, {"$set": {"role_status": "suspended"}})),
    "their account is suspended": (TRAINER, CAP, lambda db, mp: db.users.update_one(
        {"id": TRAINER[0]}, {"$set": {"account_status": "suspended"}})),
    "they moved to another barn": (TRAINER, CAP, lambda db, mp: db.users.update_one(
        {"id": TRAINER[0]}, {"$set": {"barn_id": OTHER_BARN}})),
    "the capability is no longer delegable": (TRAINER, CAP, lambda db, mp: mp.setattr(
        dlg, "DELEGABLE_CAPABILITIES", tuple(c for c in dlg.DELEGABLE_CAPABILITIES if c != CAP))),
}


@pytest.mark.parametrize("change", list(CHANGES))
def test_accepting_an_offer_whose_delegator_no_longer_qualifies_is_refused_and_changes_nothing(
        client, isolated_app_database, monkeypatch, change):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    by, cap, apply = CHANGES[change]
    offered = _offer(client, by=by, cap=cap)
    before = _row(db, offered["id"])
    apply(db, monkeypatch)
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 409, (change, r.text)
    assert r.json()["detail"] == NOT_ANSWERABLE, (change, r.text)
    assert _row(db, offered["id"]) == before, change
    assert _audited(db, offered["id"]) == ["delegation.offered"], change
    assert _listing(client, GROOM)["active_for_me"] == [], change


@pytest.mark.parametrize("theirs", ["stands", "was revoked"])
def test_a_delegator_who_holds_the_capability_by_a_delegation_qualifies_while_it_stands(
        client, isolated_app_database, monkeypatch, theirs):
    """grant lets someone in a delegating role pass on a capability delegated to them; the re-check counts it the
    same way, and only while their own delegation stands."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    upstream = _offer(client, by=MANAGER, to=TRAINER[0], cap="safety_stop:lift")
    assert _respond(client, upstream["id"], "accept", who=TRAINER).status_code == 200
    offered = _offer(client, by=TRAINER, to=GROOM[0], cap="safety_stop:lift")
    if theirs == "was revoked":
        r = client.post(f"/api/delegations/{upstream['id']}/revoke", headers=_headers(MANAGER),
                        json={"reason": "Back from leave"})
        assert r.status_code == 200, r.text
    before = _row(db, offered["id"])
    r = _respond(client, offered["id"], "accept")
    if theirs == "stands":
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "active"
        assert _listing(client, GROOM)["active_for_me"] == ["safety_stop:lift"]
    else:
        assert r.status_code == 409 and r.json()["detail"] == NOT_ANSWERABLE, r.text
        assert _row(db, offered["id"]) == before


def test_declining_is_not_re_checked(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client, by=TRAINER)
    db.users.update_one({"id": TRAINER[0]}, {"$set": {"role_status": "suspended"}})
    r = _respond(client, offered["id"], "decline")
    assert r.status_code == 200, r.text
    assert _row(db, offered["id"])["status"] == "declined"
    assert _audited(db, offered["id"]) == ["delegation.offered", "delegation.declined"]


# ----------------------------------------------------------------------------- the notice to the delegate


def test_an_offer_tells_the_person_it_names_in_app(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client, by=TRAINER)
    rows = list(db.notifications.find({}, {"_id": 0}))
    assert len(rows) == 1, rows
    notice = rows[0]
    assert notice["user_id"] == GROOM[0] and notice["event_type"] == "delegation.offered"
    assert notice["event_id"] == offered["id"] and notice["barn_id"] == BARN and notice["read_at"] is None
    assert notice["title"] == "Delegation offered: incident resolve"
    assert notice["summary"] == ("Tess Trainer offers you incident resolve. It grants nothing until you accept it. "
                                 "Accept or decline it in Settings, under Delegation, before it ends.")
    assert notice["link"] == "/settings"
    # Answering writes no further notice.
    assert _respond(client, offered["id"], "accept").status_code == 200
    assert len(_notices(db)) == 1


def test_with_the_switch_off_a_delegation_writes_no_notice(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, False)
    granted = _offer(client, by=TRAINER)
    assert granted["status"] == "active"
    assert db.notifications.count_documents({}) == 0


def test_a_notice_that_cannot_be_written_leaves_the_offer_standing(client, isolated_app_database, monkeypatch):
    from core import in_app_notices

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)

    async def broken(*args, **kwargs):
        raise RuntimeError("notice store unavailable")

    monkeypatch.setattr(in_app_notices, "insert_one", broken)
    r = client.post("/api/delegations", headers=_headers(TRAINER),
                    json={"to_user_id": GROOM[0], "capabilities": [CAP], "reason": REASON,
                          "ends_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()})
    assert r.status_code == 201, r.text
    assert _row(db, r.json()["id"])["status"] == "pending"
    assert _audited(db, r.json()["id"]) == ["delegation.offered"]
    assert db.notifications.count_documents({}) == 0


def test_a_minor_delegates_notice_goes_with_their_guardian(client, isolated_app_database, monkeypatch):
    """C47: a 13-to-17-year-old keeps the notice and their guardian gets a copy."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db.users.insert_many([
        {"id": TEEN[0], "email": "teen@example.test", "full_name": "Tia Teen", "role": TEEN[1], "barn_id": BARN,
         "email_verified": True, "account_status": "active", "role_status": "active", "birthdate": "2011-05-01",
         "minor_status": "minor_13_to_17"},
        {"id": PARENT[0], "email": "parent@example.test", "full_name": "Pat Parent", "role": PARENT[1], "barn_id": BARN,
         "email_verified": True, "account_status": "active", "birthdate": "1980-01-01", "minor_status": "adult"}])
    db.student_profiles.insert_one({"id": "sp_teen", "barn_id": BARN, "user_id": TEEN[0], "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": "gl_teen", "barn_id": BARN, "student_profile_id": "sp_teen",
                                  "guardian_user_id": PARENT[0], "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})
    _offer(client, by=TRAINER, to=TEEN[0])
    rows = _notices(db)
    assert sorted(r["user_id"] for r in rows) == sorted([TEEN[0], PARENT[0]]), rows
    assert all(r.get("guardian_copy_for") == TEEN[0] for r in rows if r["user_id"] == PARENT[0])


# ----------------------------------------------------------------------------- the listing


def test_the_listing_says_who_may_answer_or_withdraw_an_offer(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client, by=TRAINER)
    lapsing = _offer(client, by=TRAINER, ends_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
    answered = _offer(client, by=TRAINER)
    assert _respond(client, answered["id"], "accept").status_code == 200
    db.delegations.update_one({"id": lapsing["id"]},
                              {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})

    def flags(who):
        listing = _listing(client, who)
        assert listing["acceptance_required"] is True, who
        rows = {d["id"]: d for d in listing["delegations"]}
        return {key: {k: rows[key].get(k) for k in ("can_respond", "can_withdraw")}
                for key in (offered["id"], lapsing["id"], answered["id"])}

    assert flags(GROOM) == {offered["id"]: {"can_respond": True, "can_withdraw": False},
                            lapsing["id"]: {"can_respond": False, "can_withdraw": False},
                            answered["id"]: {"can_respond": None, "can_withdraw": None}}
    for who in (TRAINER, MANAGER, ADMIN):
        assert flags(who) == {offered["id"]: {"can_respond": False, "can_withdraw": True},
                              lapsing["id"]: {"can_respond": False, "can_withdraw": True},
                              answered["id"]: {"can_respond": None, "can_withdraw": None}}, who


def test_with_the_switch_off_the_listing_is_unchanged_and_a_left_over_offer_can_only_be_withdrawn(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    left_over = _offer(client, by=TRAINER)
    _switch(monkeypatch, False)
    granted = _offer(client, by=TRAINER)
    for who in (GROOM, TRAINER):
        listing = _listing(client, who)
        assert "acceptance_required" not in listing, who
        rows = {d["id"]: d for d in listing["delegations"]}
        assert set(rows[granted["id"]]) == set(_row(db, granted["id"])) | {"live"}, who
        assert rows[left_over["id"]].get("can_respond") is False, who
        assert rows[left_over["id"]].get("can_withdraw") is (who == TRAINER), who
