"""One answer to a declined credential (founder, Q24-3, 15 Nov 2026: "accept": a rejected provider may answer once
with new evidence, and a different reviewer decides; the Q24 build plan, C3a).

- A declined claim takes one answer, once per licence number since its latest check, and goes back to waiting.
- An answered claim can't be withdrawn, and whoever declined it can't decide the answer.
- A declined number can't simply be claimed again.
- A super admin may reopen a final decline, with a reason (the lead, 15 Nov 2026).

Real application and test DB; the privileged session is stubbed as in test_provider_credentials.py."""
from datetime import datetime, timedelta, timezone

import pytest

import test_provider_credentials as tpc
from core import provider_credentials as pc

ADMIN2, SUPER, SUPPORT = "pcred-admin2", "pcred-super", "pcred-support"
ANSWER = {"evidence": "The board reissued my licence under my married name; see the register entry.",
          "source": "https://board.example.invalid/lookup?n=SYN-0001 (synthetic)"}
ALREADY = "You have already answered the decline of this credential."
OWN_DECLINE = "Another platform admin decides an answer to your own decision."
DECLINED = "This credential was declined. You can answer that decision once from your credentials."
FINAL = "This credential was declined after your answer, so it can't be claimed again."
ON_FILE = "Another record of this credential is on file, so this decline can't be answered."
CHANGED = "The credential changed. Reload it and try again."


@pytest.fixture
def step_ups(monkeypatch):
    calls = []
    monkeypatch.setattr(tpc.privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up",
                        lambda user, now=None: calls.append(user.get("id")) or {"ok": True})
    return calls


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    seeded = tpc.seed(isolated_app_database)
    for uid, platform in ((ADMIN2, "platform_admin"), (SUPER, "super_admin"), (SUPPORT, "support_admin")):
        seeded.users.insert_one({"id": uid, "barn_id": tpc.BARN, "role": "admin", "platform_role": platform,
                                 "full_name": uid.title(), "email": uid + "@example.invalid", "email_verified": True,
                                 "account_status": "active", "role_status": "active"})
    return seeded


def _h(uid):
    return tpc.headers(uid, "admin")


def _row(db, cid):
    return db.provider_credentials.find_one({"id": cid}, {"_id": 0})


def _decide(client, db, cid, action, by=tpc.ADMIN, **extra):
    body = {"action": action, "expected_revision": _row(db, cid)["revision"], **extra}
    return client.post(f"/api/admin/provider-credentials/{cid}/decision", headers=_h(by), json=body)


def _reject(client, db, cid, by=tpc.ADMIN):
    out = _decide(client, db, cid, "reject", by=by, reason="No match on the board's register")
    assert out.status_code == 200, out.text
    return out


def _verify(client, db, cid, by=tpc.ADMIN, **extra):
    out = _decide(client, db, cid, "verify", by=by, **{**tpc.VERIFY, "expires_at": tpc.future(), **extra})
    assert out.status_code == 200, out.text
    return out


def _answer(client, cid, body=None, h=None):
    return client.post(f"/api/service-provider/credentials/{cid}/answer", headers=h or tpc.VET_H(),
                       json=ANSWER if body is None else body)


def _reopen(client, db, cid, by=SUPER, reason="The board corrected its register after the decline."):
    return client.post(f"/api/admin/provider-credentials/{cid}/reopen", headers=_h(by),
                       json={"reason": reason, "expected_revision": _row(db, cid)["revision"]})


def _declined(client, db, by=tpc.ADMIN, body=None):
    made = tpc.claim(client, body=body)
    assert made.status_code == 200, made.text
    cid = made.json()["id"]
    _reject(client, db, cid, by=by)
    return cid


def _own(client, cid):
    items = client.get("/api/service-provider/credentials", headers=tpc.VET_H()).json()["items"]
    return next(i for i in items if i["id"] == cid)


# ---- the answer ------------------------------------------------------------------------------------------------------

def test_both_new_routes_are_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch, step_ups):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    tpc.seed(isolated_app_database)
    assert _answer(client, "pcred_x").status_code == 404
    out = client.post("/api/admin/provider-credentials/pcred_x/reopen", headers=tpc.ADMIN_H(),
                      json={"reason": "A long enough reason", "expected_revision": 0})
    assert out.status_code == 404
    assert step_ups == []


def test_a_declined_claim_takes_one_answer_and_goes_back_to_waiting(client, db, step_ups):
    cid = _declined(client, db)
    before = datetime.now(timezone.utc)
    out = _answer(client, cid)
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["status"] == pc.PENDING_REVIEW and body["effective_status"] == "pending"
    assert body["answer"]["evidence"] == ANSWER["evidence"] and body["answer"]["source"] == ANSWER["source"]
    assert [h["event"] for h in body["history"]] == ["claimed", "reject", "answered"]
    assert body["history"][-1]["from"] == pc.REJECTED and body["history"][-1]["to"] == pc.PENDING_REVIEW
    row = _row(db, cid)
    assert pc.parse_instant(row["waiting_since"]) >= before                 # C2's clock restarts at the answer
    assert row["history"][-1]["actor_user_id"] == tpc.VET
    assert db[pc.ANSWERS].count_documents({"provider_user_id": tpc.VET}) == 1
    queue = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert [(r["id"], r["working_days_waiting"], r["overdue"]) for r in queue] == [(cid, 0, False)]
    again = _answer(client, cid)
    assert again.status_code == 409 and again.json()["detail"] == ALREADY


@pytest.mark.parametrize("body,code", [
    ({"evidence": "   "}, 422), ({"evidence": ""}, 422), ({}, 422), ({"evidence": "x" * 2001}, 422),
    ({"evidence": "New evidence", "source": "s" * 501}, 422)])
def test_an_answer_needs_its_evidence(client, db, step_ups, body, code):
    cid = _declined(client, db)
    assert _answer(client, cid, body=body).status_code == code
    assert _row(db, cid)["status"] == pc.REJECTED and db[pc.ANSWERS].count_documents({}) == 0


def test_only_the_provider_answers_their_own_declined_claim(client, db, step_ups):
    cid = _declined(client, db)
    assert _answer(client, cid, h=tpc.headers(tpc.VET2, "farrier")).status_code == 404       # another provider
    assert _answer(client, cid, h=tpc.headers(tpc.OWNER, "horse_owner")).status_code == 403  # not a provider
    waiting = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    out = _answer(client, waiting)
    assert out.status_code == 409 and "no decline to answer" in out.json()["detail"]
    assert db[pc.ANSWERS].count_documents({}) == 0


def test_an_answered_claim_cannot_be_withdrawn(client, db, step_ups):
    cid = _declined(client, db)
    assert _answer(client, cid).status_code == 200
    out = client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=tpc.VET_H(), json={})
    assert out.status_code == 409 and "can't be withdrawn" in out.json()["detail"]
    assert _row(db, cid)["status"] == pc.PENDING_REVIEW


def test_whoever_declined_cannot_decide_the_answer_and_another_decider_can(client, db, step_ups):
    cid = _declined(client, db, by=tpc.ADMIN)
    assert _answer(client, cid).status_code == 200
    for action, extra in (("verify", {**tpc.VERIFY, "expires_at": tpc.future()}), ("reject", {"reason": "Still no"})):
        out = _decide(client, db, cid, action, by=tpc.ADMIN, **extra)
        assert out.status_code == 403 and out.json()["detail"] == OWN_DECLINE
    assert _row(db, cid)["status"] == pc.PENDING_REVIEW
    mine = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(tpc.ADMIN)).json()
    assert mine["can_decide"] is False and mine["decide_blocked"] == "own_decline"
    theirs = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(ADMIN2)).json()
    assert theirs["can_decide"] is True and theirs["decide_blocked"] is None and theirs["decline_state"] == "answered"
    assert theirs["answer"]["evidence"] == ANSWER["evidence"]
    _verify(client, db, cid, by=ADMIN2)
    assert _row(db, cid)["status"] == pc.VERIFIED


def test_a_first_decision_is_open_to_any_decider(client, db, step_ups):
    """The rule is about answers only: a claim nobody has declined is decided by any decider, as before."""
    cid = tpc.claim(client).json()["id"]
    detail = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(tpc.ADMIN)).json()
    assert detail["can_decide"] is True and detail["decide_blocked"] is None
    _reject(client, db, cid, by=tpc.ADMIN)


# ---- no way round "once" -------------------------------------------------------------------------------------------

def test_a_declined_number_cannot_be_claimed_again(client, db, step_ups):
    cid = _declined(client, db, by=tpc.ADMIN)
    for number in ("SYN-0001", "syn 0001", "Syn.0001"):
        out = tpc.claim(client, body={**tpc.CLAIM, "license_number": number})
        assert out.status_code == 409 and out.json()["detail"] == DECLINED
    assert _answer(client, cid).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    out = tpc.claim(client)
    assert out.status_code == 409 and out.json()["detail"] == FINAL
    assert db.provider_credentials.count_documents({"provider_user_id": tpc.VET}) == 1
    other = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"})   # another number is unaffected
    assert other.status_code == 200


def test_another_providers_declined_number_does_not_block_a_claim(client, db, step_ups):
    _declined(client, db)
    out = tpc.claim(client, h=tpc.headers(tpc.VET2, "farrier"))
    assert out.status_code == 200


def test_a_renewal_after_an_answer_was_verified_is_still_allowed(client, db, step_ups):
    cid = _declined(client, db, by=tpc.ADMIN)
    assert _answer(client, cid).status_code == 200
    _verify(client, db, cid, by=ADMIN2)
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.provider_credentials.update_one({"id": cid}, {"$set": {"expires_at": past}})     # time passes: it expires
    renewal = tpc.claim(client)
    assert renewal.status_code == 200 and renewal.json()["renewal_of"] == [cid]


def test_a_renewal_declined_after_a_verify_gets_its_own_answer(client, db, step_ups):
    """"Once" counts per licence number since its latest check: the answer used before the verify doesn't use up the
    renewal's."""
    cid = _declined(client, db, by=tpc.ADMIN)
    assert _answer(client, cid).status_code == 200
    _verify(client, db, cid, by=ADMIN2)
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.provider_credentials.update_one({"id": cid}, {"$set": {"expires_at": past}})
    renewal = tpc.claim(client).json()["id"]
    _reject(client, db, renewal, by=tpc.ADMIN)
    assert _answer(client, renewal).status_code == 200
    assert [h["event"] for h in _row(db, cid)["history"]].count("answered") == 1     # one before the verify,
    assert [h["event"] for h in _row(db, renewal)["history"]].count("answered") == 1  # and the renewal's own
    _reject(client, db, renewal, by=ADMIN2)
    out = _answer(client, renewal)
    assert out.status_code == 409 and out.json()["detail"] == ALREADY


def test_two_declined_rows_on_one_number_take_one_answer_between_them(client, db, step_ups):
    """Rows as main stored them before this change, when a declined claim could be claimed again: two declined rows on
    one number. They take one answer between them."""
    first = _declined(client, db)
    twin = {**_row(db, first), "id": "pcred_twin", "created_at": pc.iso(datetime.now(timezone.utc))}
    db.provider_credentials.insert_one(twin)
    assert _answer(client, first).status_code == 200
    out = _answer(client, "pcred_twin")                        # while the first waits, it is the record
    assert out.status_code == 409 and out.json()["detail"] == ON_FILE
    _reject(client, db, first, by=ADMIN2)
    out = _answer(client, "pcred_twin")                        # declined again: the number's one answer is used
    assert out.status_code == 409 and out.json()["detail"] == ALREADY
    assert _row(db, "pcred_twin")["status"] == pc.REJECTED and "answer" not in _row(db, "pcred_twin")
    assert _own(client, "pcred_twin")["decline_state"] == "final" and _own(client, first)["decline_state"] == "final"


def test_a_row_write_that_matches_nothing_writes_nothing_and_keeps_the_answer(client, db, step_ups, monkeypatch):
    """The row is written inside the number's transaction, fenced on its status and revision; when it matches nothing
    (the row changed in between), nothing is committed and the one answer isn't lost."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    cid = _declined(client, db)
    before = _row(db, cid)
    real = AsyncIOMotorCollection.update_one

    async def changed_in_between(self, filt, update, *a, **k):
        if self.name == "provider_credentials" and filt.get("status") == pc.REJECTED:
            filt = {**filt, "revision": -1}
        return await real(self, filt, update, *a, **k)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", changed_in_between)
    out = _answer(client, cid)
    assert out.status_code == 409 and out.json()["detail"] == CHANGED
    assert _row(db, cid) == before
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
    assert _answer(client, cid).status_code == 200


# ---- what the provider's list says --------------------------------------------------------------------------------

def test_the_providers_list_says_what_each_decline_allows(client, db, step_ups):
    cid = tpc.claim(client).json()["id"]
    assert _own(client, cid)["decline_state"] is None                      # waiting, never declined
    _reject(client, db, cid, by=tpc.ADMIN)
    assert _own(client, cid)["decline_state"] == "answerable"
    assert _answer(client, cid).status_code == 200
    assert _own(client, cid)["decline_state"] == "answered"
    _reject(client, db, cid, by=ADMIN2)
    assert _own(client, cid)["decline_state"] == "final"
    assert "actor_user_id" not in str(_own(client, cid))                   # still names no reviewer


# ---- the copy fix ---------------------------------------------------------------------------------------------------

def test_a_revoked_credential_is_not_told_it_can_be_reinstated(client, db, step_ups):
    cid = tpc.claim(client).json()["id"]
    _verify(client, db, cid)
    assert _decide(client, db, cid, "suspend", reason="Board notice").status_code == 200
    out = tpc.claim(client)
    assert out.status_code == 409 and "suspended" in out.json()["detail"] and "reinstate" in out.json()["detail"]
    assert _decide(client, db, cid, "revoke", reason="Board order").status_code == 200
    out = tpc.claim(client)
    assert out.status_code == 409 and "revoked" in out.json()["detail"] and "reinstate" not in out.json()["detail"]


# ---- the reopen ------------------------------------------------------------------------------------------------------

def _final(client, db):
    cid = _declined(client, db, by=tpc.ADMIN)
    assert _answer(client, cid).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    return cid


@pytest.mark.parametrize("who", [tpc.ADMIN, ADMIN2, SUPPORT])
def test_only_a_super_admin_reopens(client, db, step_ups, who):
    cid = _final(client, db)
    step_ups.clear()
    out = _reopen(client, db, cid, by=who)
    assert out.status_code == 403
    assert _row(db, cid)["status"] == pc.REJECTED and step_ups == []


def test_a_super_admin_reopens_a_final_decline_with_a_reason(client, db, step_ups):
    cid = _final(client, db)
    seen = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(SUPER)).json()
    assert seen["can_reopen"] is True and seen["decline_state"] == "final"
    assert client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(ADMIN2)).json()["can_reopen"] is False
    for reason in ("", "too short", "   nine ch  "):
        assert _reopen(client, db, cid, reason=reason).status_code == 422
    assert _row(db, cid)["status"] == pc.REJECTED
    step_ups.clear()
    before = datetime.now(timezone.utc)
    out = _reopen(client, db, cid)
    assert out.status_code == 200, out.text
    assert step_ups == [SUPER]
    row = _row(db, cid)
    assert row["status"] == pc.PENDING_REVIEW and pc.parse_instant(row["waiting_since"]) >= before
    last = row["history"][-1]
    assert (last["event"], last["actor_user_id"], last["from"], last["to"]) == (
        "reopened", SUPER, pc.REJECTED, pc.PENDING_REVIEW)
    assert last["reason"] == "The board corrected its register after the decline."
    mine = _own(client, cid)
    assert mine["decline_state"] is None
    assert mine["history"][-1]["event"] == "reopened" and mine["history"][-1]["reason"] is None   # the admin's note
    stale = client.post(f"/api/admin/provider-credentials/{cid}/reopen", headers=_h(SUPER),
                        json={"reason": "The board corrected its register.", "expected_revision": row["revision"]})
    assert stale.status_code == 409                                         # it is no longer declined


def test_a_reopened_claim_is_decided_again_and_takes_a_new_answer(client, db, step_ups):
    """A reopen starts a new answer epoch: declined once more, the provider may answer once more, and only once."""
    cid = _final(client, db)
    assert _reopen(client, db, cid).status_code == 200
    _reject(client, db, cid, by=tpc.ADMIN)                                  # any decider decides a reopened claim
    assert _own(client, cid)["decline_state"] == "answerable"
    assert _answer(client, cid).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    out = _answer(client, cid)
    assert out.status_code == 409 and out.json()["detail"] == ALREADY
    assert _own(client, cid)["decline_state"] == "final"


def test_a_decline_the_provider_can_still_answer_is_not_reopened(client, db, step_ups):
    cid = _declined(client, db)
    out = _reopen(client, db, cid)
    assert out.status_code == 409 and "can still answer" in out.json()["detail"]
    seen = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(SUPER)).json()
    assert seen["can_reopen"] is False and seen["decline_state"] == "answerable"
    waiting = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    assert _reopen(client, db, waiting).status_code == 409


def test_a_super_admin_does_not_reopen_their_own_credential(client, db, step_ups):
    cid = _final(client, db)
    db.provider_credentials.update_one({"id": cid}, {"$set": {"provider_user_id": SUPER}})
    out = _reopen(client, db, cid)
    assert out.status_code == 403 and _row(db, cid)["status"] == pc.REJECTED


def test_a_stale_reopen_changes_nothing(client, db, step_ups):
    cid = _final(client, db)
    out = client.post(f"/api/admin/provider-credentials/{cid}/reopen", headers=_h(SUPER),
                      json={"reason": "The board corrected its register.", "expected_revision": 0})
    assert out.status_code == 409 and _row(db, cid)["status"] == pc.REJECTED


def test_a_stale_step_up_refuses_the_reopen_with_no_write(client, db, step_ups, monkeypatch):
    """The reopen steps up in its own handler, before it reads anything (it is not on the central D-03 inventory)."""
    from fastapi import HTTPException
    cid = _final(client, db)
    before = _row(db, cid)

    def stale(user, now=None):
        raise HTTPException(403, "step_up_required")
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up", stale)
    assert _reopen(client, db, cid).status_code == 403
    assert _row(db, cid) == before


# ---- rows main stored before a declined number stopped being claimable again ------------------------------------

def _beside(client, db, **later):
    """A declined row with a later row of the same number beside it, as main allowed: returns (declined, later)."""
    declined = _declined(client, db)
    other = {**_row(db, declined), "id": "pcred_later", "status": pc.PENDING_REVIEW, "revision": 0,
             "created_at": pc.iso(datetime.now(timezone.utc)),
             "history": [pc.history_entry("claimed", tpc.VET, datetime.now(timezone.utc), before=None,
                                          after=pc.PENDING_REVIEW)], **later}
    db.provider_credentials.insert_one(other)
    return declined, "pcred_later"


def test_a_declined_row_beside_another_record_is_neither_answered_nor_reopened(client, db, step_ups):
    declined, later = _beside(client, db)
    _verify(client, db, later, by=ADMIN2)
    out = _answer(client, declined)
    assert out.status_code == 409 and out.json()["detail"] == ON_FILE
    assert _own(client, declined)["decline_state"] is None
    seen = client.get(f"/api/admin/provider-credentials/{declined}", headers=_h(SUPER)).json()
    assert seen["decline_state"] is None and seen["can_reopen"] is False
    out = _reopen(client, db, declined)
    assert out.status_code == 409 and "on file" in out.json()["detail"]
    assert _row(db, declined)["status"] == pc.REJECTED and "answer" not in _row(db, declined)


def test_an_answer_that_renews_an_expired_credential_carries_its_restrictions(client, db, step_ups):
    declined, later = _beside(client, db)
    _verify(client, db, later, by=ADMIN2, restrictions=["Equine only"])
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.provider_credentials.update_one({"id": later}, {"$set": {"expires_at": past}})      # time passes: it expires
    out = _answer(client, declined)
    assert out.status_code == 200, out.text
    row = _row(db, declined)
    assert row["renewal_of"] == [later] and row["prior_restrictions"] == ["Equine only"]


# ---- one transaction per licence number ---------------------------------------------------------------------------

def _twin(db, cid, twin_id="pcred_twin"):
    """A second row of the same number in the same state, as main could store before this change."""
    db.provider_credentials.insert_one({**_row(db, cid), "id": twin_id})
    return twin_id


def _meanwhile(monkeypatch, db, cid, write):
    """Runs ``write()`` once, from outside, just after the next answer or reopen has read its number's rows inside its
    transaction: the interleaving of two requests sent together. With it goes the write every such request makes to
    the number's own row. Returns a list that says whether it ran."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    row = _row(db, cid)
    lock = pc.number_lock_id(row["provider_user_id"], row["jurisdiction"], row["license_key"])
    real = AsyncIOMotorCollection.find
    ran = []

    def racing(self, *a, **k):
        cursor = real(self, *a, **k)
        if self.name == "provider_credentials" and k.get("session") is not None and not ran:
            to_list = cursor.to_list

            async def read_then_the_other_commits(*la, **lk):
                rows = await to_list(*la, **lk)
                if not ran:
                    ran.append(True)
                    db[pc.ANSWERS].update_one({"_id": lock}, {"$inc": {"writes": 1}}, upsert=True)
                    write()
                return rows
            cursor.to_list = read_then_the_other_commits
        return cursor
    monkeypatch.setattr(AsyncIOMotorCollection, "find", racing)
    return ran


def _stamp():
    return pc.iso(datetime.now(timezone.utc))


def test_two_answers_sent_together_on_two_rows_of_one_number_land_once(client, db, step_ups, monkeypatch):
    """Two declined rows of one number, each answered at the same moment: the second request's transaction meets the
    first one's write, is run again, finds the other row answered and waiting, and commits nothing."""
    first = _declined(client, db)
    twin = _twin(db, first)

    def the_other_answer_commits():
        at = _stamp()
        db.provider_credentials.update_one({"id": twin}, {
            "$set": {"status": pc.PENDING_REVIEW, "waiting_since": at, "answer": {"at": at, "evidence": "Theirs"}},
            "$inc": {"revision": 1},
            "$push": {"history": {"event": "answered", "at": at, "from": pc.REJECTED, "to": pc.PENDING_REVIEW,
                                  "actor_user_id": tpc.VET}}})
    before = _row(db, first)
    ran = _meanwhile(monkeypatch, db, first, the_other_answer_commits)
    out = _answer(client, first)
    assert ran == [True]
    assert out.status_code == 409 and out.json()["detail"] == ON_FILE
    assert _row(db, first) == before and _row(db, twin)["status"] == pc.PENDING_REVIEW


def test_two_reopens_sent_together_on_two_rows_of_one_number_land_once(client, db, step_ups, monkeypatch):
    """Two final declines of one number, each reopened at the same moment: the second finds the first on file."""
    first = _final(client, db)
    twin = _twin(db, first)

    def the_other_reopen_commits():
        at = _stamp()
        db.provider_credentials.update_one({"id": twin}, {
            "$set": {"status": pc.PENDING_REVIEW, "waiting_since": at}, "$inc": {"revision": 1},
            "$push": {"history": {"event": "reopened", "at": at, "from": pc.REJECTED, "to": pc.PENDING_REVIEW,
                                  "actor_user_id": SUPER, "reason": "The other reopen"}}})
    before = _row(db, first)
    ran = _meanwhile(monkeypatch, db, first, the_other_reopen_commits)
    out = _reopen(client, db, first)
    assert ran == [True]
    assert out.status_code == 409 and "on file" in out.json()["detail"]
    assert _row(db, first) == before and _row(db, twin)["status"] == pc.PENDING_REVIEW


def test_an_answer_run_again_after_a_conflict_lands_exactly_once(client, db, step_ups, monkeypatch):
    """Another request of the same number commits while this one is under way, without changing what it may do: this
    one is run again and its answer lands once."""
    cid = _declined(client, db)
    ran = _meanwhile(monkeypatch, db, cid, lambda: None)
    out = _answer(client, cid)
    assert ran == [True] and out.status_code == 200, out.text
    assert [h["event"] for h in _row(db, cid)["history"]] == ["claimed", "reject", "answered"]


def test_two_answers_sent_together_on_one_row_land_once(client, db, step_ups, monkeypatch):
    """The same declined claim answered twice at the same moment: the second finds the first one's answer waiting."""
    cid = _declined(client, db)

    def the_other_answer_commits():
        at = _stamp()
        db.provider_credentials.update_one({"id": cid}, {
            "$set": {"status": pc.PENDING_REVIEW, "waiting_since": at, "answer": {"at": at, "evidence": "Theirs"}},
            "$inc": {"revision": 1},
            "$push": {"history": {"event": "answered", "at": at, "from": pc.REJECTED, "to": pc.PENDING_REVIEW,
                                  "actor_user_id": tpc.VET}}})
    ran = _meanwhile(monkeypatch, db, cid, the_other_answer_commits)
    out = _answer(client, cid)
    assert ran == [True]
    assert out.status_code == 409 and out.json()["detail"] == ALREADY
    row = _row(db, cid)
    assert row["answer"]["evidence"] == "Theirs" and [h["event"] for h in row["history"]].count("answered") == 1


def test_an_answer_commits_nothing_when_its_numbers_row_is_gone(client, db, step_ups, monkeypatch):
    """The write that serializes a number's answers must land: if the number's row has been removed since it was made,
    the answer commits nothing rather than going ahead unserialized."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    cid = _declined(client, db)
    before = _row(db, cid)
    real = AsyncIOMotorCollection.update_one

    async def row_removed_before_the_write(self, filt, update, *a, **k):
        if self.name == pc.ANSWERS and k.get("session") is not None:
            filt = {**filt, "_id": "no-such-number"}
        return await real(self, filt, update, *a, **k)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", row_removed_before_the_write)
    out = _answer(client, cid)
    assert out.status_code == 409 and out.json()["detail"] == CHANGED
    assert _row(db, cid) == before


def test_an_answer_whose_write_raises_commits_nothing(client, db, step_ups, monkeypatch):
    """The row write and the number's own row commit together or not at all: a write that raises, even after the
    database took it, leaves the claim declined and still answerable."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    cid = _declined(client, db)
    before = _row(db, cid)
    real = AsyncIOMotorCollection.update_one

    async def raises_after_writing(self, filt, update, *a, **k):
        if self.name == "provider_credentials" and filt.get("status") == pc.REJECTED:
            await real(self, filt, update, *a, **k)
            raise RuntimeError("synthetic: the request died here")
        return await real(self, filt, update, *a, **k)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", raises_after_writing)
    with pytest.raises(RuntimeError):
        _answer(client, cid)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
    assert _row(db, cid) == before and _own(client, cid)["decline_state"] == "answerable"
    assert _answer(client, cid).status_code == 200


def test_a_used_answer_is_refused_from_the_history_alone(client, db, step_ups):
    """The record of "once" is the rows' own history: with the number's row in pc.ANSWERS gone, a second answer in
    the same epoch is still refused, and the claim is unchanged."""
    cid = _final(client, db)
    before = _row(db, cid)
    db[pc.ANSWERS].delete_many({})
    out = _answer(client, cid)
    assert out.status_code == 409 and out.json()["detail"] == ALREADY
    assert _row(db, cid) == before


# ---- gaps the review named ----------------------------------------------------------------------------------------

def test_a_reopened_claim_that_was_answered_still_cannot_be_withdrawn(client, db, step_ups):
    cid = _final(client, db)
    assert _reopen(client, db, cid).status_code == 200
    out = client.post(f"/api/service-provider/credentials/{cid}/withdraw", headers=tpc.VET_H(), json={})
    assert out.status_code == 409 and "can't be withdrawn" in out.json()["detail"]
    assert _row(db, cid)["status"] == pc.PENDING_REVIEW


def test_the_one_who_cannot_decide_is_whoever_made_the_latest_decline(client, db, step_ups):
    """Declined by one admin, answered, declined by a second, reopened, declined by the second again, answered: the
    second admin made the decline this answer answers, so the first admin decides it."""
    cid = _declined(client, db, by=tpc.ADMIN)
    assert _answer(client, cid).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    assert _reopen(client, db, cid).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    assert _answer(client, cid).status_code == 200
    out = _decide(client, db, cid, "reject", by=ADMIN2, reason="Still no")
    assert out.status_code == 403 and out.json()["detail"] == OWN_DECLINE
    _reject(client, db, cid, by=tpc.ADMIN)


def test_reopening_an_unknown_credential_is_404(client, db, step_ups):
    out = client.post("/api/admin/provider-credentials/pcred_none/reopen", headers=_h(SUPER),
                      json={"reason": "A long enough reason", "expected_revision": 0})
    assert out.status_code == 404


def _entry(event, at):
    return {"event": event, "at": at}


def test_an_epoch_starts_at_each_check_or_reopen_and_an_answer_is_used_only_within_it():
    t = ["2026-11-01T10:00:00+00:00", "2026-11-02T10:00:00+00:00", "2026-11-03T10:00:00+00:00"]
    assert pc.epoch_start([{"history": [_entry("claimed", t[0]), _entry("reject", t[1])]}]) == ""
    for event in ("verify", "reinstate", "reopened"):
        rows = [{"history": [_entry("answered", t[0])]}, {"history": [_entry(event, t[1])]}]
        assert pc.epoch_start(rows) == t[1] and pc.answer_used(rows) is False        # the answer came before it
        assert pc.answer_used(rows + [{"history": [_entry("answered", t[2])]}]) is True
    for event in ("suspend", "revoke", "restrict", "reject", "withdrawn"):
        assert pc.epoch_start([{"history": [_entry(event, t[1])]}]) == ""
    assert pc.answer_used([{"history": [_entry("answered", t[0])]}]) is True


# ---- a row and what is said about it come from one read (CodeRabbit on #1706, 23 Nov) ---------------------------

def _reject_directly(db, cid, by=ADMIN2):
    """Another admin's reject, written straight to the row: what a second request would commit in between."""
    now = datetime.now(timezone.utc)
    db.provider_credentials.update_one(
        {"id": cid}, {"$set": {"status": pc.REJECTED, "updated_at": pc.iso(now)}, "$inc": {"revision": 1},
                      "$push": {"history": pc.history_entry("reject", by, now, before=pc.PENDING_REVIEW,
                                                            after=pc.REJECTED, reason="No match")}})


def test_the_list_reads_each_row_and_its_decline_state_once(client, db, step_ups, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    cid = _declined(client, db)
    assert _answer(client, cid).status_code == 200
    real, reads = AsyncIOMotorCollection.find, []

    def a_reject_lands_before_any_second_read(self, *a, **k):
        if self.name == "provider_credentials":
            reads.append(True)
            if len(reads) == 2:
                _reject_directly(db, cid)
        return real(self, *a, **k)
    monkeypatch.setattr(AsyncIOMotorCollection, "find", a_reject_lands_before_any_second_read)
    mine = _own(client, cid)
    # Never "waiting for review" beside "this decision is final": the row and its state are one read.
    assert (mine["status"], mine["decline_state"]) == (pc.PENDING_REVIEW, "answered")
    assert len(reads) == 1


def test_the_list_shows_100_rows_and_reads_every_row_of_a_number(client, db, step_ups):
    cid = _final(client, db)                                                # declined after its answer
    twin = _twin(db, cid, "pcred_newer")                                    # the same number, declined, never answered
    old = pc.iso(datetime.now(timezone.utc) - timedelta(days=400))
    db.provider_credentials.update_one({"id": cid}, {"$set": {"created_at": old}})
    db.provider_credentials.update_one({"id": twin}, {"$set": {
        "created_at": _stamp(), "history": [h for h in _row(db, twin)["history"] if h["event"] != "answered"][:2]},
        "$unset": {"answer": ""}})
    filler = {**_row(db, cid), "status": pc.WITHDRAWN, "history": [], "created_at": _stamp()}
    db.provider_credentials.insert_many([{**filler, "id": f"pcred_fill{n}", "license_key": f"FILL{n}"}
                                         for n in range(99)])
    items = client.get("/api/service-provider/credentials", headers=tpc.VET_H()).json()["items"]
    assert len(items) == 100 and cid not in {i["id"] for i in items}       # the answered row is the 101st
    assert next(i for i in items if i["id"] == twin)["decline_state"] == "final"


def test_the_answers_response_is_the_row_it_wrote(client, db, step_ups, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    cid = _declined(client, db)
    real, fired = AsyncIOMotorCollection.find_one, []

    def a_reject_lands_before_a_read_after_the_commit(self, *a, **k):
        if (self.name == "provider_credentials" and k.get("session") is None and not fired
                and _row(db, cid)["status"] == pc.PENDING_REVIEW):
            fired.append(True)
            _reject_directly(db, cid)
        return real(self, *a, **k)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", a_reject_lands_before_a_read_after_the_commit)
    out = _answer(client, cid)
    assert out.status_code == 200, out.text
    assert (out.json()["status"], out.json()["decline_state"]) == (pc.PENDING_REVIEW, "answered")
    assert out.json()["revision"] == 2 and not fired                        # claimed 0, declined 1, answered 2


def test_a_reopen_that_renews_an_expired_credential_carries_its_restrictions(client, db, step_ups):
    declined, later = _beside(client, db)
    _verify(client, db, later, by=ADMIN2, restrictions=["Equine only"])
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.provider_credentials.update_one({"id": later}, {"$set": {"expires_at": past}})      # time passes: it expires
    other = _twin(db, declined, "pcred_other")                              # a second decline of the number
    assert _answer(client, declined).status_code == 200
    _reject(client, db, declined, by=ADMIN2)                                # the one answer is used
    assert "prior_restrictions" not in _row(db, other)
    out = _reopen(client, db, other)
    assert out.status_code == 200, out.text
    row = _row(db, other)
    assert row.get("renewal_of") == [later] and row.get("prior_restrictions") == ["Equine only"]
    _verify(client, db, other, by=ADMIN2)                                   # no restrictions named: they carry
    assert _row(db, other)["restrictions"] == ["Equine only"]


def test_a_reopen_with_no_expired_credential_names_no_renewal(client, db, step_ups):
    cid = _final(client, db)
    assert _reopen(client, db, cid).status_code == 200
    assert "renewal_of" not in _row(db, cid) and "prior_restrictions" not in _row(db, cid)
