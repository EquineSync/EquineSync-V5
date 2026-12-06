"""FF-04-R004 PR 2 (Identity plan #1672, row 3): an offer is answered on the card, and the delegate is told of it.

With ``IDENTITY_FEATURES=delegation_acceptance`` on:
- **Acceptance re-checks the delegator** (the lead's ruling 6, #1672 comment 7246444357). Accepting makes the same check
  ``grant`` made, for the delegator at the moment of acceptance: a current member at this barn, in a role that
  delegates, holding each capability now (by role, or by a delegation of their own), each still delegable. If any of
  that no longer holds, accepting answers 409 "This offer can no longer be accepted" and changes nothing. Declining is
  not re-checked. ``grant`` makes the same check when it offers, so no offer starts out unacceptable.
- **The delegate is told.** A new offer writes one in-app notice to the person it names, through the one notice
  writer, so C47 routes a minor's notice with their guardian. The offer and its notice are written in one transaction:
  if either cannot be written, neither is. The notice names the delegate, so a guardian's copy is true for its reader,
  and it needs action in the bell only while the offer waits for the delegate's answer.
- **The listing says who may answer.** The response carries ``acceptance_required``; an offer not yet answered carries
  ``can_respond`` (for the person it names, until it lapses) and ``can_withdraw`` (for the delegator or a manager, while
  in a role that delegates, which the card's editor requires).

With the switch off, no notice is written and the listing is unchanged; an offer left from a time the switch was on
carries ``can_withdraw`` (it can still be withdrawn) and never ``can_respond``.

Run in-process through the real app, on real MongoDB."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest
from pymongo.errors import OperationFailure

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


def test_a_store_failure_reading_the_delegators_own_delegation_at_acceptance_is_not_read_as_unacceptable(
        client, isolated_app_database, monkeypatch):
    """The independent review of the lead's hold (6 Dec): at acceptance, a store failure reading the delegator's own
    delegation (behind a capability they hold only by it) is not read as their no longer qualifying, so the person is
    not told the offer can no longer be accepted. Nothing changes, and once the store answers it is accepted."""
    from pymongo.errors import ServerSelectionTimeoutError

    from test_delegation_acceptance_editor import _fail_own_delegations_read

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    upstream = _offer(client, by=MANAGER, to=TRAINER[0], cap="safety_stop:lift")
    assert _respond(client, upstream["id"], "accept", who=TRAINER).status_code == 200
    offered = _offer(client, by=TRAINER, to=GROOM[0], cap="safety_stop:lift")
    before = _row(db, offered["id"])
    with monkeypatch.context() as failing:
        _fail_own_delegations_read(failing, TRAINER[0])
        with pytest.raises(ServerSelectionTimeoutError):
            _respond(client, offered["id"], "accept")
    assert _row(db, offered["id"]) == before
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 200 and r.json()["status"] == "active", r.text


@pytest.mark.parametrize("membership", ["stands", "has ended", "is a groom's here, though a trainer at home"])
def test_a_delegator_who_works_here_by_membership_qualifies_while_it_stands(client, isolated_app_database, monkeypatch,
                                                                           membership):
    """Someone whose home barn is elsewhere and who works here by a facility membership: the re-check reads the
    membership's standing and role here, as their session here would, not their role at home."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    groom_here = membership.startswith("is a groom")
    db.users.insert_one({"id": "o_guest", "email": "guest@example.test", "full_name": "Gil Guest",
                         "role": "trainer" if groom_here else "groom",
                         "barn_id": OTHER_BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": "m-guest", "user_id": "o_guest", "barn_id": BARN, "account_id": BARN,
                                       "source": "invite", "role": "groom" if groom_here else "trainer",
                                       "account_type": "facility",
                                       "membership_status": "ended" if membership == "has ended" else "active"})
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({"id": "dlg_guest", "barn_id": BARN, "status": "pending", "from_user_id": "o_guest",
                               "from_name": "Gil Guest", "from_role": "trainer", "to_user_id": GROOM[0],
                               "to_name": "Gus Groom", "to_role": "groom", "capabilities": [CAP], "reason": REASON,
                               "starts_at": now.isoformat(), "ends_at": (now + timedelta(days=2)).isoformat(),
                               "created_at": now.isoformat(), "offered_at": now.isoformat()})
    before = _row(db, "dlg_guest")
    r = _respond(client, "dlg_guest", "accept")
    if membership == "stands":
        assert r.status_code == 200 and r.json()["status"] == "active", r.text
    else:
        assert r.status_code == 409 and r.json()["detail"] == NOT_ANSWERABLE, r.text
        assert _row(db, "dlg_guest") == before


def test_someone_here_by_membership_offers_through_grant_and_the_offer_can_be_accepted(client, isolated_app_database,
                                                                                    monkeypatch):
    """grant and the re-check agree for someone acting here by a membership (the active barn header)."""
    from core.active_barn import HEADER

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    db.users.insert_one({"id": "o_guest", "email": "guest@example.test", "full_name": "Gil Guest", "role": "groom",
                         "barn_id": OTHER_BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": "m-guest", "user_id": "o_guest", "barn_id": BARN, "account_id": BARN,
                                       "source": "invite", "role": "trainer", "account_type": "facility",
                                       "membership_status": "active"})
    r = client.post("/api/delegations",
                    headers={"Authorization": f"Bearer {create_token('o_guest', 'groom', OTHER_BARN)}", HEADER: BARN},
                    json={"to_user_id": GROOM[0], "capabilities": [CAP], "reason": REASON,
                          "ends_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()})
    assert r.status_code == 201, r.text
    assert r.json()["barn_id"] == BARN and r.json()["status"] == "pending"
    accepted = _respond(client, r.json()["id"], "accept")
    assert accepted.status_code == 200 and accepted.json()["status"] == "active", accepted.text


NOT_CURRENT = "Only a current member here who holds each capability can offer it"


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_delegator_whose_role_here_is_suspended_cannot_offer_with_the_switch_on(client, isolated_app_database,
                                                                                  monkeypatch, switch):
    """With the switch on, grant refuses an offer its acceptance would refuse; with it off, grant is unchanged."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, switch == "on")
    db.users.update_one({"id": TRAINER[0]}, {"$set": {"role_status": "suspended"}})
    r = client.post("/api/delegations", headers=_headers(TRAINER),
                    json={"to_user_id": GROOM[0], "capabilities": [CAP], "reason": REASON,
                          "ends_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()})
    if switch == "on":
        assert r.status_code == 403 and r.json()["detail"] == NOT_CURRENT, r.text
        assert db.delegations.count_documents({}) == 0 and db.notifications.count_documents({}) == 0
    else:
        assert r.status_code == 201 and r.json()["status"] == "active", r.text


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
    assert notice["summary"] == ("Tess Trainer offers Gus Groom incident resolve. It grants nothing until Gus Groom "
                                 "accepts it, in Settings under Delegation, before it ends.")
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


UNSAVED = "The offer could not be confirmed as saved. Check the list before offering again."


@pytest.mark.parametrize("fails", ["before the notice is written", "after the notice is written"])
def test_an_offer_and_its_notice_are_saved_together_or_not_at_all(client, isolated_app_database, monkeypatch, fails):
    from core import in_app_notices

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    write = in_app_notices.insert_one

    async def broken(*args, **kwargs):
        if fails == "after the notice is written":
            await write(*args, **kwargs)
        raise OperationFailure("notice store unavailable")

    monkeypatch.setattr(in_app_notices, "insert_one", broken)
    r = client.post("/api/delegations", headers=_headers(TRAINER),
                    json={"to_user_id": GROOM[0], "capabilities": [CAP], "reason": REASON,
                          "ends_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()})
    assert r.status_code == 503, r.text
    assert r.json()["detail"] == UNSAVED, r.text
    assert db.delegations.count_documents({}) == 0
    assert db.notifications.count_documents({}) == 0
    assert db.audit_log.count_documents({"resource_type": "delegation"}) == 0


def test_a_transient_transaction_error_is_retried_and_saves_one_offer_and_one_notice(client, isolated_app_database,
                                                                                    monkeypatch):
    """MongoDB asks for a retry with the TransientTransactionError label; with_transaction runs the save again from
    the start, and the first attempt's writes are gone, so the offer and its notice are each saved once."""
    from core import in_app_notices

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    write, attempts = in_app_notices.insert_one, []

    async def flaky(*args, **kwargs):
        attempts.append(1)
        await write(*args, **kwargs)
        if len(attempts) == 1:
            raise OperationFailure("write conflict", code=112, details={"errorLabels": ["TransientTransactionError"]})

    monkeypatch.setattr(in_app_notices, "insert_one", flaky)
    offered = _offer(client, by=TRAINER)
    assert len(attempts) == 2
    assert db.delegations.count_documents({}) == 1 and _row(db, offered["id"])["status"] == "pending"
    assert [n["event_id"] for n in _notices(db)] == [offered["id"]]


def _minor(db, birthdate, status, guardian):
    db.users.insert_one({"id": TEEN[0], "email": "teen@example.test", "full_name": "Tia Teen", "role": TEEN[1],
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": status, **({"birthdate": birthdate} if birthdate else {})})
    if guardian:
        db.users.insert_one({"id": PARENT[0], "email": "parent@example.test", "full_name": "Pat Parent",
                             "role": PARENT[1], "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "birthdate": "1980-01-01", "minor_status": "adult"})
        db.student_profiles.insert_one({"id": "sp_teen", "barn_id": BARN, "user_id": TEEN[0], "birthdate": birthdate,
                                        "minor_status": status})
        db.guardian_links.insert_one({"id": "gl_teen", "barn_id": BARN, "student_profile_id": "sp_teen",
                                      "guardian_user_id": PARENT[0], "status": "active",
                                      "authority_scopes": ["COMMUNICATION"], "version": 1})


@pytest.mark.parametrize("birthdate,status,guardian,readers", [
    ("2018-05-01", "under_13", True, [PARENT[0]]),   # the guardian only
    (None, "unknown", False, []),                    # held: no guardian who may receive it
])
def test_c47_decides_who_is_told_of_an_offer_to_a_minor_and_the_offer_is_saved_all_the_same(
        client, isolated_app_database, monkeypatch, birthdate, status, guardian, readers):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    _minor(db, birthdate, status, guardian)
    offered = _offer(client, by=TRAINER, to=TEEN[0])
    assert _row(db, offered["id"])["status"] == "pending"
    assert sorted(r["user_id"] for r in _notices(db)) == readers


def test_a_minor_delegates_notice_goes_with_their_guardian(client, isolated_app_database, monkeypatch):
    """C47: a 13-to-17-year-old keeps the notice and their guardian gets a copy."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    _minor(db, "2011-05-01", "minor_13_to_17", True)
    _offer(client, by=TRAINER, to=TEEN[0])
    rows = _notices(db)
    assert sorted(r["user_id"] for r in rows) == sorted([TEEN[0], PARENT[0]]), rows
    copy = next(r for r in rows if r["user_id"] == PARENT[0])
    assert copy.get("guardian_copy_for") == TEEN[0] and "link" not in copy, copy
    # The copy says the same as the teen's own, which names the teen, so it is true for the guardian too.
    assert copy["summary"] == ("Tess Trainer offers Tia Teen incident resolve. It grants nothing until Tia Teen "
                               "accepts it, in Settings under Delegation, before it ends."), copy
    # Only the person it names answers it, so the guardian's copy never needs action.
    r = client.get("/api/notifications?view=action", headers=_headers(PARENT))
    assert r.status_code == 200 and r.json()["items"] == [], r.text


def _action_needed(client, who):
    r = client.get("/api/notifications", headers=_headers(who))
    assert r.status_code == 200, r.text
    return {n["event_id"]: n.get("action_needed") for n in r.json()["items"] if n["event_type"] == "delegation.offered"}


def test_the_notice_needs_action_only_while_the_offer_waits_for_the_delegates_answer(client, isolated_app_database,
                                                                                     monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    waiting, accepted, declined, withdrawn, lapsed = (_offer(client, by=TRAINER)["id"] for _ in range(5))
    assert _respond(client, accepted, "accept").status_code == 200
    assert _respond(client, declined, "decline").status_code == 200
    assert client.post(f"/api/delegations/{withdrawn}/revoke", headers=_headers(TRAINER),
                       json={"reason": "Found cover"}).status_code == 200
    db.delegations.update_one({"id": lapsed},
                              {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    assert _action_needed(client, GROOM) == {waiting: True, accepted: False, declined: False, withdrawn: False,
                                             lapsed: False}
    r = client.get("/api/notifications?view=action", headers=_headers(GROOM))
    assert r.status_code == 200 and [n["event_id"] for n in r.json()["items"]] == [waiting], r.text
    # Nobody can answer with the switch off, so nothing waits.
    _switch(monkeypatch, False)
    assert set(_action_needed(client, GROOM).values()) == {False}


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


def test_a_former_delegator_now_in_a_role_that_cannot_delegate_is_not_offered_withdraw(client, isolated_app_database,
                                                                                      monkeypatch):
    """The card withdraws through its editor, which serves only the roles that delegate, so the listing does not offer
    Withdraw to a delegator who has since moved to another role. A manager still can."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client, by=TRAINER)
    _role(db, TRAINER, "groom")
    for who, can in (((TRAINER[0], "groom"), False), (MANAGER, True)):
        rows = {d["id"]: d for d in _listing(client, who)["delegations"]}
        assert rows[offered["id"]]["can_withdraw"] is can, who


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
