"""Account deletion and retention cover a provider's credential records (board #1708; the lead's ruling, 24 Nov 2026:
KEEP, confirmed by the Founder the same day: "PV-1 keep it for 7 years after deletion, then remove it").

A licence check is a record of a check (FD-2026-09-20-01 AT-10: "Identity, source, status/restrictions, verifier, and
timestamp are retained and reviewable"; docs/SERVICE_PROVIDER_REGISTER.md puts "KYC reviews" in the seven-year legal
class). So when a provider's account is deleted:

- each credential row is kept, minimised to what the check rests on, stamped with the deletion time, and removed by
  the retention job seven years after that stamp; while the account lives the job never selects it;
- a claim still waiting is withdrawn, with a history entry that says the account was deleted; it is never decided;
- the kept record leaves every provider-facing and barn-facing read; platform reviewers still read it, marked as a
  deleted account, and can neither decide nor reopen it;
- the per-number rows in ``provider_credential_answers`` are removed;
- a legal hold on a row the deletion would change stops the deletion, and the hourly retries honour holds too.

Real application and test database for the routes; the retry and retention passes run against their own databases.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import test_provider_credentials as tpc
from core import account_lifecycle as al
from core import provider_credentials as pc
from core import retention
from test_account_deletion_billing import _Stripe, _delete, _deleted
from test_care_editor_recovery import run_db
from test_community_help import _DB, _capture_audit
from test_deletion_preview import _line
from test_legal_hold_blocks_deletion import SUPPORT, _place
from test_provider_credential_rejection_answer import ADMIN2, SUPER, _answer, _h, _reject, _reopen, _row, _verify
from test_retention_job import NOW, SUPER as RETENTION_SUPER, storage  # noqa: F401

# The Founder, PV-1 (saved 2026-11-24T05:27:43Z): "PV-1 keep it for 7 years after deletion, then remove it", with the
# option's text: "Kept: the licence number, the issuing body, the decision, who decided and when, and the status
# history. Everything else on the record is removed. Only platform credential reviewers can read it, and the privacy
# policy says so". The lead's ruling on that sentence, 24 Nov 2026: the kept record is cut to it. Beyond the sentence
# only three fields stay, each for a reason: ``kind`` (which credential it was), and ``jurisdiction`` with
# ``license_key`` (a licence number is only unique within a jurisdiction; together they are what another account's
# claim is matched on). The id, the tombstoned account's id, the revision, the timestamps and the two stamps make it
# a record. Every field on a kept row is named here: a field added to the credential later is not kept by default.
KEPT = {"id", "provider_user_id", "kind", "issuer", "jurisdiction", "license_number", "license_key", "status",
        "history", "revision", "created_at", "updated_at", "provider_deleted_at", "retention_from"}
# Each kept history event: when, what, who, from, to and the decision's reason.
KEPT_IN_HISTORY = {"at", "event", "actor_user_id", "from", "to", "reason"}
GONE = "This provider's account was deleted, so this record is kept and can't be decided or reopened."
CLOSED_TO_ANSWERS = "This account was deleted, so this decline can't be answered."


@pytest.fixture
def step_ups(monkeypatch):
    monkeypatch.setattr(tpc.privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "ok", lambda user: True)   # the session verdict, as enforce above


SUPPORT_ADMIN = "pcred-support"


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_deletion")
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: _Stripe())
    seeded = tpc.seed(isolated_app_database)
    for uid, platform in ((ADMIN2, "platform_admin"), (SUPER, "super_admin"), (SUPPORT_ADMIN, "support_admin")):
        seeded.users.insert_one({"id": uid, "barn_id": tpc.BARN, "role": "admin", "platform_role": platform,
                                 "full_name": uid.title(), "email": uid + "@example.invalid", "email_verified": True,
                                 "account_status": "active", "role_status": "active"})
    return seeded


def _without_the_providers_own_words(history):
    """The history as deletion leaves it: every event stays with its time, actor, from, to and reason, and nothing
    else (no evidence, source, expiry or restrictions). A withdrawal's reason is the provider's own words and goes."""
    return [{k: v for k, v in entry.items()
             if k in KEPT_IN_HISTORY and not (k == "reason" and entry["event"] == "withdrawn")} for entry in history]


def _claim(client, number, **more):
    made = tpc.claim(client, body={**tpc.CLAIM, "license_number": number, **more})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def _three(client, db):
    """A verified credential with a restriction, a claim still waiting, and a declined claim whose answer waits."""
    verified = _claim(client, "SYN-1001")
    _verify(client, db, verified, restrictions=["Equine only"])
    waiting = _claim(client, "SYN-1002")
    answered = _claim(client, "SYN-1003")
    _reject(client, db, answered)
    assert _answer(client, answered).status_code == 200
    assert db[pc.ANSWERS].count_documents({"provider_user_id": tpc.VET}) == 1
    return verified, waiting, answered


def _delete_the_vet(client, db):
    out = _delete(client, tpc.VET_H())
    assert out.status_code == 200, out.text
    assert _deleted(db, {"id": tpc.VET})
    return db.users.find_one({"id": tpc.VET})["deleted_at"]


# ---- what deletion does to the rows ---------------------------------------------------------------------------------

def test_deleting_a_provider_keeps_each_credential_as_a_minimised_record(client, db, step_ups):
    verified, waiting, answered = _three(client, db)
    before = {cid: _row(db, cid) for cid in (verified, waiting, answered)}
    assert before[waiting]["claimed_expires_at"] and "provider_role_at_claim" in before[verified]
    deleted_at = _delete_the_vet(client, db)

    for cid in (verified, waiting, answered):
        row = _row(db, cid)
        assert set(row) <= KEPT, sorted(set(row) - KEPT)
        assert row["provider_deleted_at"] == row["retention_from"] == deleted_at
        # What the Founder's sentence keeps stays exactly as it was.
        for field in ("id", "provider_user_id", "kind", "issuer", "jurisdiction", "license_number", "license_key",
                      "created_at"):
            assert row.get(field) == before[cid].get(field), (cid, field)
        for gone in ("restrictions", "expires_at", "verification", "verification_history"):
            assert gone in before[verified] and gone not in row, (cid, gone)
        assert all(set(event) <= KEPT_IN_HISTORY for event in row["history"]), row["history"]
        assert before[cid]["credential_label"] and "credential_label" not in row   # what the provider typed goes
        assert row["history"][:len(before[cid]["history"])] == _without_the_providers_own_words(before[cid]["history"])
    # The verified credential keeps its status and the decision: who decided, when, from what to what.
    kept = _row(db, verified)
    assert kept["status"] == pc.VERIFIED
    decision, was = kept["history"][-1], before[verified]["history"][-1]
    assert (decision["event"], decision["actor_user_id"], decision["from"], decision["to"], decision["at"]) == (
        "verify", tpc.ADMIN, pc.PENDING_REVIEW, pc.VERIFIED, was["at"])
    assert was["source"] and was["restrictions"] == ["Equine only"]          # the evidence was there, and is gone
    assert "source" not in decision and "restrictions" not in decision and "authority_status_seen" not in decision


def test_a_waiting_claim_is_withdrawn_at_deletion_and_never_decided(client, db, step_ups):
    _, waiting, answered = _three(client, db)
    deleted_at = _delete_the_vet(client, db)
    for cid in (waiting, answered):
        row = _row(db, cid)
        assert row["status"] == pc.WITHDRAWN
        last = row["history"][-1]
        assert (last["event"], last["from"], last["to"], last["at"]) == (
            "account_deleted", pc.PENDING_REVIEW, pc.WITHDRAWN, deleted_at)
        assert last["actor_user_id"] is None and last["reason"] == "The provider's account was deleted."
    assert db.provider_credentials.count_documents({"status": pc.PENDING_REVIEW}) == 0   # nothing left in the queue
    # That the provider answered stays in the history; what they wrote in the answer does not.
    history = _row(db, answered)["history"]
    assert [h["event"] for h in history] == ["claimed", "reject", "answered", "account_deleted"]
    assert "evidence" not in history[2] and "source" not in history[2] and history[2]["at"]
    assert history[1]["reason"] == "No match on the board's register"       # the reviewer's reason stays
    assert "answer" not in _row(db, answered)


def test_the_numbers_own_rows_are_removed_at_deletion(client, db, step_ups):
    _three(client, db)
    db[pc.ANSWERS].insert_one({"_id": "another-provider:US-KY:SYN9", "provider_user_id": "another-provider"})
    _delete_the_vet(client, db)
    assert [r["_id"] for r in db[pc.ANSWERS].find({})] == ["another-provider:US-KY:SYN9"]


def test_a_provider_with_no_credentials_is_deleted_as_before(client, db, step_ups):
    _delete_the_vet(client, db)
    assert db.provider_credentials.count_documents({}) == 0
    assert "provider_credentials" not in (db.users.find_one({"id": tpc.VET}).get("deletion_cleanup_incomplete") or [])


def test_the_records_are_closed_and_exported_whether_or_not_the_switch_is_on(client, db, step_ups, monkeypatch):
    """The rows exist whatever the switch says today, so neither the deletion step nor the export asks it."""
    verified, waiting, answered = _three(client, db)
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    assert client.get("/api/service-provider/credentials", headers=tpc.VET_H()).status_code == 404
    exported = client.get("/api/account/export", headers=tpc.VET_H()).json()
    assert {r["id"] for r in exported["provider_credentials"]} == {verified, waiting, answered}
    deleted_at = _delete_the_vet(client, db)
    assert {_row(db, cid)["provider_deleted_at"] for cid in (verified, waiting, answered)} == {deleted_at}
    assert _row(db, waiting)["status"] == pc.WITHDRAWN
    assert db[pc.ANSWERS].count_documents({"provider_user_id": tpc.VET}) == 0


def test_another_providers_rows_are_untouched(client, db, step_ups):
    other = tpc.claim(client, h=tpc.headers(tpc.VET2, "farrier")).json()["id"]
    before = _row(db, other)
    _three(client, db)
    _delete_the_vet(client, db)
    assert _row(db, other) == before


# ---- who can still read a kept record -----------------------------------------------------------------------------

def test_a_kept_record_leaves_what_barns_and_owners_see(client, db, step_ups):
    """``summary_for`` is the one read other parties get (the booking form, the booking detail and the client request
    list call it): a deleted account's records are not in it, whatever their status."""
    verified, _, _ = _three(client, db)

    async def summary():
        from motor.motor_asyncio import AsyncIOMotorClient
        import os
        handle = AsyncIOMotorClient(os.environ["MONGO_URL"], directConnection=True)
        try:
            return await pc.summary_for(handle[db.name], tpc.VET)
        finally:
            handle.close()
    seen = asyncio.run(summary())
    assert [c["id"] for c in seen["credentials"] if c["status"] in ("verified", "verified_restricted")] == [verified]
    _delete_the_vet(client, db)
    assert asyncio.run(summary()) == {"credentials": [], "on_record": False, "adverse": False}
    assert pc.summary([_row(db, verified)]) == {"credentials": [], "on_record": False, "adverse": False}


def test_a_record_not_yet_closed_is_already_hidden_from_barns_and_owners(client, db, step_ups, monkeypatch):
    """The closing step can fail while the deletion completes (the hourly pass finishes it): until then the verified
    row carries no stamp, and the account being deleted is enough to hide it (CodeRabbit on #1711)."""
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    verified, _, _ = _three(client, db)

    async def fails(*a, **k):
        raise RuntimeError("synthetic: the database went away")
    monkeypatch.setattr(pc, "close_for_deleted_account", fails)
    _delete_the_vet(client, db)
    assert _row(db, verified)["status"] == pc.VERIFIED and "provider_deleted_at" not in _row(db, verified)

    async def summaries():
        handle = AsyncIOMotorClient(os.environ["MONGO_URL"], directConnection=True)
        try:
            return (await pc.summary_for(handle[db.name], tpc.VET), await pc.summary_for(handle[db.name], tpc.VET2),
                    await pc.summary_for(handle[db.name], "no-such-provider"))
        finally:
            handle.close()
    gone, living, unknown = asyncio.run(summaries())
    nothing = {"credentials": [], "on_record": False, "adverse": False}
    assert gone == nothing and living == nothing and unknown == nothing


def test_a_living_providers_summary_is_as_before(client, db, step_ups):
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    verified, waiting, answered = _three(client, db)

    async def summary():
        handle = AsyncIOMotorClient(os.environ["MONGO_URL"], directConnection=True)
        try:
            return await pc.summary_for(handle[db.name], tpc.VET)
        finally:
            handle.close()
    seen = asyncio.run(summary())
    assert {c["id"] for c in seen["credentials"]} == {verified, waiting, answered} and seen["on_record"] is True


def test_the_deleted_provider_reaches_no_provider_route(client, db, step_ups):
    verified, _, answered = _three(client, db)
    _delete_the_vet(client, db)
    base = "/api/service-provider/credentials"
    for method, url, body in (("get", base, None), ("post", base, tpc.CLAIM),
                              ("post", f"{base}/{verified}/withdraw", {}),
                              ("post", f"{base}/{answered}/answer", {"evidence": "More evidence"})):
        out = getattr(client, method)(url, headers=tpc.VET_H(), **({"json": body} if body is not None else {}))
        assert out.status_code in (401, 403), (url, out.status_code, out.text)


def test_reviewers_see_a_kept_record_marked_and_can_neither_decide_nor_reopen_it(client, db, step_ups):
    verified, waiting, answered = _three(client, db)
    final = _claim(client, "SYN-1004")
    _reject(client, db, final)
    assert _answer(client, final).status_code == 200
    _reject(client, db, final, by=ADMIN2)                                   # a final decline: reopenable while alive
    assert client.get(f"/api/admin/provider-credentials/{final}", headers=_h(SUPER)).json()["can_reopen"] is True
    _delete_the_vet(client, db)

    for cid in (verified, waiting, final):
        seen = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(SUPER))
        assert seen.status_code == 200, seen.text
        view = seen.json()
        assert view["account_deleted"] is True and view["provider_deleted_at"]
        assert (view["can_decide"], view["decide_blocked"], view["can_reopen"]) == (False, "account_deleted", False)
        assert view["license_number"]                                       # the record itself is still reviewable
    listed = client.get("/api/admin/provider-credentials", headers=_h(ADMIN2), params={"status": "withdrawn"}).json()
    assert {i["id"]: i["account_deleted"] for i in listed["items"]} == {waiting: True, answered: True}

    before = _row(db, verified)
    for action, extra in (("suspend", {"reason": "Board notice"}), ("revoke", {"reason": "Board order"}),
                          ("restrict", {"reason": "Board notice", "restrictions": ["Supervised only"]})):
        out = client.post(f"/api/admin/provider-credentials/{verified}/decision", headers=_h(ADMIN2),
                          json={"action": action, "expected_revision": before["revision"], **extra})
        assert out.status_code == 409 and out.json()["detail"] == GONE, (action, out.text)
    out = _reopen(client, db, final)
    assert out.status_code == 409 and out.json()["detail"] == GONE, out.text
    assert _row(db, verified) == before and _row(db, final)["status"] == pc.REJECTED


def test_a_kept_decline_offers_the_provider_nothing_on_the_reviewers_screen(client, db, step_ups):
    declined = _claim(client, "SYN-1006")
    _reject(client, db, declined)
    assert client.get(f"/api/admin/provider-credentials/{declined}", headers=_h(SUPER)).json()[
        "decline_state"] == "answerable"
    _delete_the_vet(client, db)
    view = client.get(f"/api/admin/provider-credentials/{declined}", headers=_h(SUPER)).json()
    assert view["account_deleted"] is True and view["decline_state"] is None and view["can_reopen"] is False


def test_a_row_not_yet_closed_cannot_be_decided_or_reopened_once_the_account_is_deleted(client, db, step_ups):
    """A failed step, a held account or a row written while the account was being deleted leaves a row without the
    stamp until the hourly pass: the account being deleted is enough to refuse."""
    waiting = _claim(client, "SYN-1007")
    final = _claim(client, "SYN-1008")
    _reject(client, db, final)
    assert _answer(client, final).status_code == 200
    _reject(client, db, final, by=ADMIN2)
    db.users.update_one({"id": tpc.VET}, {"$set": {"account_status": "deleted"}})   # deleted; nothing stamped yet
    before = _row(db, waiting)
    assert "provider_deleted_at" not in before
    view = client.get(f"/api/admin/provider-credentials/{waiting}", headers=_h(ADMIN2)).json()
    assert (view["account_deleted"], view["can_decide"], view["decide_blocked"]) == (True, False, "account_deleted")
    out = client.post(f"/api/admin/provider-credentials/{waiting}/decision", headers=_h(ADMIN2),
                      json={"action": "verify", "expected_revision": before["revision"], **tpc.VERIFY,
                            "expires_at": tpc.future()})
    assert out.status_code == 409 and out.json()["detail"] == GONE, out.text
    out = _reopen(client, db, final)
    assert out.status_code == 409 and out.json()["detail"] == GONE, out.text
    assert _row(db, waiting) == before and _row(db, final)["status"] == pc.REJECTED


def test_an_answer_already_under_way_is_refused_once_its_record_is_closed(client, db, step_ups):
    declined = _claim(client, "SYN-1009")
    _reject(client, db, declined)
    stamp = "2026-11-20T10:00:00+00:00"                                     # closed while the request was in flight
    db.provider_credentials.update_one({"id": declined}, {"$set": {"provider_deleted_at": stamp,
                                                                   "retention_from": stamp}})
    before = _row(db, declined)
    out = _answer(client, declined)
    assert out.status_code == 409 and out.json()["detail"] == CLOSED_TO_ANSWERS, out.text   # the provider's words
    assert _row(db, declined) == before


def _listed(client, who, status):
    out = client.get("/api/admin/provider-credentials", headers=_h(who), params={"status": status})
    assert out.status_code == 200, out.text
    return {i["id"]: i["account_deleted"] for i in out.json()["items"]}, out.json()["count"]


def test_a_support_admin_reads_living_records_and_never_a_kept_one(client, db, step_ups):
    """The lead, 24 Nov 2026: PV-1's "Only platform credential reviewers can read it" means the people who review.
    A kept record is read by platform and super admins. A support admin reads the queue and the detail of living
    accounts (Q24-1) and gets, for a kept record, the answer a record that doesn't exist gets."""
    verified, waiting, answered = _three(client, db)
    other = tpc.claim(client, h=tpc.headers(tpc.VET2, "farrier")).json()["id"]      # a living provider's, throughout
    missing = client.get("/api/admin/provider-credentials/pcred_no_such_record", headers=_h(SUPPORT_ADMIN))
    assert missing.status_code == 404
    # While the account lives, every reviewer reads it, the support admin included.
    for who in (SUPPORT_ADMIN, ADMIN2, SUPER):
        assert _listed(client, who, "pending_review") == ({waiting: False, answered: False, other: False}, 3)
        assert _listed(client, who, "verified") == ({verified: False}, 1)
        assert client.get(f"/api/admin/provider-credentials/{verified}", headers=_h(who)).status_code == 200
    _delete_the_vet(client, db)

    # Platform and super admins read the kept records, marked.
    for who in (ADMIN2, SUPER):
        assert _listed(client, who, "verified") == ({verified: True}, 1)
        assert _listed(client, who, "withdrawn") == ({waiting: True, answered: True}, 2)
        for cid in (verified, waiting, answered):
            seen = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(who))
            assert seen.status_code == 200 and seen.json()["account_deleted"] is True, (who, cid, seen.text)
    # The support admin's queue leaves them out, and the detail answers as for no such record.
    assert _listed(client, SUPPORT_ADMIN, "verified") == ({}, 0)
    assert _listed(client, SUPPORT_ADMIN, "withdrawn") == ({}, 0)
    for cid in (verified, waiting, answered):
        seen = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(SUPPORT_ADMIN))
        assert (seen.status_code, seen.json()) == (missing.status_code, missing.json()), (cid, seen.text)
    # A living provider's record is still theirs to read.
    assert _listed(client, SUPPORT_ADMIN, "pending_review") == ({other: False}, 1)
    assert client.get(f"/api/admin/provider-credentials/{other}", headers=_h(SUPPORT_ADMIN)).status_code == 200


def test_a_support_admin_does_not_read_a_deleted_accounts_row_that_is_not_closed_yet(client, db, step_ups):
    waiting = _claim(client, "SYN-1011")
    db.users.update_one({"id": tpc.VET}, {"$set": {"account_status": "deleted"}})   # deleted; nothing stamped yet
    assert "provider_deleted_at" not in _row(db, waiting)
    assert _listed(client, SUPPORT_ADMIN, "pending_review") == ({}, 0)
    seen = client.get(f"/api/admin/provider-credentials/{waiting}", headers=_h(SUPPORT_ADMIN))
    assert seen.status_code == 404 and seen.json() == {"detail": "Credential not found"}
    assert _listed(client, ADMIN2, "pending_review")[1] == 1                        # a decider still sees it
    assert client.get(f"/api/admin/provider-credentials/{waiting}", headers=_h(ADMIN2)).json()["account_deleted"] is True


def test_a_support_admins_list_is_not_crowded_out_by_kept_records(client, db, step_ups):
    """Kept records stay seven years. The list shows 500 rows, oldest first, so the kept ones are left out in the
    query, before that limit, and a living provider's record is still reached (CodeRabbit on #1711)."""
    living = _claim(client, "SYN-1012")
    _verify(client, db, living)
    shape = _row(db, living)
    stamp = "2026-01-05T10:00:00+00:00"
    db.provider_credentials.insert_many([
        {**shape, "id": f"pcred_kept_{n:04d}", "provider_user_id": f"gone-{n}", "license_key": f"KEPT{n}",
         "created_at": f"2025-06-01T00:{n // 60:02d}:{n % 60:02d}+00:00", "provider_deleted_at": stamp,
         "retention_from": stamp} for n in range(501)])
    mine, count = _listed(client, SUPPORT_ADMIN, "verified")
    assert mine == {living: False} and count == 1
    theirs, count = _listed(client, ADMIN2, "verified")              # a decider's list still starts with the oldest
    assert count == 500 and living not in theirs and set(theirs.values()) == {True}


@pytest.mark.parametrize("status", ["verified", "pending_review"])
def test_a_support_admins_list_is_not_crowded_out_by_rows_not_yet_closed(client, db, step_ups, status):
    """Rows of deleted accounts that the closing step hasn't reached (a step that failed, a legal hold keeping the
    hourly pass away) are left out in the query too, before the 500 are taken (CodeRabbit on #1711)."""
    living = _claim(client, "SYN-1016")
    if status == "verified":
        _verify(client, db, living)
    shape = _row(db, living)
    db.users.insert_many([{"id": f"gone-{n}", "role": "veterinarian", "account_status": "deleted", "barn_id": None}
                          for n in range(501)])
    db.provider_credentials.insert_many([
        {**shape, "id": f"pcred_open_{n:04d}", "provider_user_id": f"gone-{n}", "license_key": f"OPEN{n}",
         "created_at": f"2025-06-01T00:{n // 60:02d}:{n % 60:02d}+00:00",
         "waiting_since": f"2025-06-01T00:{n // 60:02d}:{n % 60:02d}+00:00"} for n in range(501)])
    assert db.provider_credentials.count_documents({"provider_deleted_at": {"$exists": True}}) == 0   # none closed
    mine, count = _listed(client, SUPPORT_ADMIN, status)
    assert mine == {living: False} and count == 1
    theirs, count = _listed(client, ADMIN2, status)                 # a decider's list still starts with the oldest
    assert count == 500 and living not in theirs


@pytest.mark.parametrize("action", ["decide", "reopen", "answer"])
def test_a_write_under_way_is_refused_when_the_account_is_deleted_before_it_lands(client, db, step_ups,
                                                                                    monkeypatch, action):
    """Each write reads the account again in its own write path, so one that passed its first check while the
    account lived doesn't land after the deletion, whether or not the closing step has stamped the row."""
    if action == "decide":
        cid = _claim(client, "SYN-1013")
    else:
        cid = _claim(client, "SYN-1014")
        _reject(client, db, cid)
        if action == "reopen":
            assert _answer(client, cid).status_code == 200
            _reject(client, db, cid, by=ADMIN2)
    before = _row(db, cid)
    real, calls = pc.provider_account_deleted, []

    async def deleted_after_the_first_check(handle, provider_user_id):
        calls.append(provider_user_id)
        return len(calls) > 1 if action != "answer" else True
    monkeypatch.setattr(pc, "provider_account_deleted", deleted_after_the_first_check)
    if action == "decide":
        out = client.post(f"/api/admin/provider-credentials/{cid}/decision", headers=_h(ADMIN2),
                          json={"action": "verify", "expected_revision": before["revision"], **tpc.VERIFY,
                                "expires_at": tpc.future()})
        refusal = GONE
    elif action == "reopen":
        out, refusal = _reopen(client, db, cid), GONE
    else:
        out, refusal = _answer(client, cid), CLOSED_TO_ANSWERS
    assert out.status_code == 409 and out.json()["detail"] == refusal, out.text
    assert calls and _row(db, cid) == before
    monkeypatch.setattr(pc, "provider_account_deleted", real)


def test_a_living_accounts_record_is_not_marked(client, db, step_ups):
    cid = _claim(client, "SYN-1005")
    view = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(ADMIN2)).json()
    assert view["account_deleted"] is False and view["can_decide"] is True and view["decide_blocked"] is None


# ---- legal holds -------------------------------------------------------------------------------------------------

def test_the_deletion_names_both_collections_among_the_rows_it_changes():
    rows = al.deletion_rows()
    assert rows[pc.COLLECTION] == ("provider_user_id",) and rows[pc.ANSWERS] == ("provider_user_id",)


def test_the_deletion_names_the_booking_requests_whose_copy_it_empties():
    from core import provider_booking_requests as pbr
    assert pc.BOOKING_REQUESTS == pbr.COLLECTION
    from core import in_app_notices
    assert al._NOTICES == in_app_notices.COLLECTION
    assert al.deletion_rows()[pbr.COLLECTION] == ("provider_user_id", "requester_user_id")


def _booking(rid, provider, status="verified"):
    """A booking request as core/provider_booking_requests stores one, with the copy of the provider's credential
    summary it took when the owner asked (``credentials_at_request``) and the warning made from it."""
    credential = {"id": "pcred_x", "kind": "veterinary_license", "credential_label": "Veterinary licence",
                  "jurisdiction": "US-KY", "status": status}
    return {"id": rid, "provider_user_id": provider, "requester_user_id": "owner-1", "provider_name": "Dr Synthetic",
            "status": "declined", "version": 2, "created_at": "2026-11-01T12:00:00+00:00",
            "credentials_at_request": {"credentials": [credential], "on_record": True, "adverse": status == "suspended"},
            "credential_warning": ([{k: credential[k] for k in ("kind", "credential_label", "jurisdiction", "status")}]
                                   if status == "suspended" else [])}


def test_the_copy_of_the_summary_on_a_booking_request_is_emptied_at_deletion():
    """An owner's booking request keeps the provider's credential summary as it read when they asked, and shows it
    to them for good. It is a copy of what the kept record holds, so it leaves with the rest of what barns and owners
    see (found by the third review of #1711)."""
    from core import provider_booking_requests as pbr

    async def check(db):
        await _gone(db)
        await db[pbr.COLLECTION].insert_many([_booking("br-1", "vet-gone"), _booking("br-2", "vet-gone", "suspended"),
                                              _booking("br-other", "vet-alive", "suspended")])
        other = await db[pbr.COLLECTION].find_one({"id": "br-other"})
        before = await db[pbr.COLLECTION].find_one({"id": "br-2"}, {"_id": 0})
        assert pbr.requester_view(before)["credentials_at_request"]["credentials"][0]["status"] == "suspended"
        await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00")
        nothing = {"credentials": [], "on_record": False, "adverse": False}
        for rid in ("br-1", "br-2"):
            row = await db[pbr.COLLECTION].find_one({"id": rid}, {"_id": 0})
            shown = pbr.requester_view(row)
            assert shown["credentials_at_request"] == nothing and shown["credential_warning"] == []
            assert row["credentials_at_request"] == nothing and row["credential_warning"] == []
        after = await db[pbr.COLLECTION].find_one({"id": "br-2"}, {"_id": 0})
        assert {k: v for k, v in after.items() if k not in ("credentials_at_request", "credential_warning")} == \
            {k: v for k, v in before.items() if k not in ("credentials_at_request", "credential_warning")}
        assert await db[pbr.COLLECTION].find_one({"id": "br-other"}) == other   # another provider's is untouched
    run_db(check)


@pytest.mark.parametrize("held", ["a credential", "the number's own row", "a booking request's copy"])
def test_a_hold_on_a_row_the_deletion_would_change_refuses_it(client, db, step_ups, held):
    verified, waiting, answered = _three(client, db)
    db[pc.BOOKING_REQUESTS].insert_one(_booking("br-held", tpc.VET))
    if held == "a credential":
        _place(db, collection=pc.COLLECTION, record_id=verified)
    elif held == "the number's own row":
        _place(db, collection=pc.ANSWERS, record_id=db[pc.ANSWERS].find_one({"provider_user_id": tpc.VET})["_id"])
    else:
        _place(db, collection=pc.BOOKING_REQUESTS, record_id="br-held")
    copy_before = db[pc.BOOKING_REQUESTS].find_one({"id": "br-held"})
    before = [_row(db, cid) for cid in (verified, waiting, answered)]
    out = _delete(client, tpc.VET_H())
    assert out.status_code == 409 and out.json()["detail"]["code"] == "account_deletion_unavailable", out.text
    assert not _deleted(db, {"id": tpc.VET})
    assert [_row(db, cid) for cid in (verified, waiting, answered)] == before
    assert db[pc.ANSWERS].count_documents({"provider_user_id": tpc.VET}) == 1
    assert db[pc.BOOKING_REQUESTS].find_one({"id": "br-held"}) == copy_before


def _warned_request_and_its_notice(db, provider, owner, rid="br-warned", nid="n-warned"):
    """A booking request whose warning names the credential by the label the provider typed, and the owner side's
    delivered notice of it: the deletion would rewrite that notice."""
    from core import provider_booking_requests as pbr
    request = _booking(rid, provider, "suspended")
    request["credential_warning"][0]["credential_label"] = "Dr S, DVM"
    notice = {"id": nid, "user_id": owner, "event_id": rid, "event_type": pbr.SHARE_ASKED_EVENT,
              "category": "providers", "title": "Pat Manager asked Dr Synthetic about Comet",
              "summary": "Nothing is shared with Dr Synthetic unless you choose to share the care records. "
                         + pbr._warning_text(request["credential_warning"])}
    db[pbr.COLLECTION].insert_one(dict(request))
    db.notifications.insert_one(dict(notice))
    return notice


@pytest.mark.parametrize("held", ["the owner", "the notice itself"])
def test_a_hold_on_a_notice_the_deletion_would_rewrite_refuses_it(client, db, step_ups, held):
    """The deletion cuts the provider's typed label from an owner's delivered notice, so a hold covering that notice
    (on the owner it was sent to, or on the notice) stops the deletion, as for any row it would change (21f; the
    sixth review of #1711)."""
    notice = _warned_request_and_its_notice(db, tpc.VET, tpc.OWNER)
    if held == "the owner":
        _place(db, user_id=tpc.OWNER)
    else:
        _place(db, collection="notifications", record_id=notice["id"])
    out = _delete(client, tpc.VET_H())
    assert out.status_code == 409 and out.json()["detail"]["code"] == "account_deletion_unavailable", out.text
    assert not _deleted(db, {"id": tpc.VET})
    assert db.notifications.find_one({"id": notice["id"]}, {"_id": 0}) == notice


def test_a_hold_on_an_owner_with_no_such_notice_does_not_refuse(client, db, step_ups):
    _warned_request_and_its_notice(db, tpc.VET2, tpc.OWNER)      # another provider's request: not this deletion's
    _place(db, user_id=tpc.OWNER)
    _delete_the_vet(client, db)


def test_the_hourly_pass_leaves_a_held_notice_until_the_hold_is_lifted():
    async def check(db):
        from core import provider_booking_requests as pbr
        await db.users.insert_one({"id": "vet-gone", "role": "veterinarian", "account_status": "deleted",
                                   "barn_id": None, "email": "deleted-vet-gone@example.test",
                                   "full_name": "Deleted User", "deleted_at": "2026-11-20T10:00:00+00:00"})
        request = _booking("br-warned", "vet-gone", "suspended")
        request["credential_warning"][0]["credential_label"] = "Dr S, DVM"
        written = ("Nothing is shared with Dr Synthetic unless you choose to share the care records. "
                   + pbr._warning_text(request["credential_warning"]))
        await db[pbr.COLLECTION].insert_one(dict(request))
        await db.notifications.insert_one({"id": "n-warned", "user_id": "owner-1", "event_id": "br-warned",
                                           "event_type": pbr.SHARE_ASKED_EVENT, "summary": written})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"user_id": "owner-1"}, placed_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["credentials_held"] == 1
        assert (await db.notifications.find_one({"id": "n-warned"}))["summary"] == written
        assert (await db[pbr.COLLECTION].find_one({"id": "br-warned"}))["credentials_at_request"]["on_record"]
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await al.finish_removals_of_deleted_accounts(db)
        assert (await db.notifications.find_one({"id": "n-warned"}))["summary"].endswith(
            "Warning: Veterinary licence (US-KY) reads suspended.")
    run_db(check)


def test_a_hold_on_another_providers_credential_does_not_refuse(client, db, step_ups):
    other = tpc.claim(client, h=tpc.headers(tpc.VET2, "farrier")).json()["id"]
    _three(client, db)
    _place(db, collection=pc.COLLECTION, record_id=other)
    _delete_the_vet(client, db)


# ---- a step that fails, and the hourly retries -------------------------------------------------------------------

async def _gone(db, uid="vet-gone", status="deleted"):
    await db.users.insert_one({"id": uid, "role": "veterinarian", "account_status": status, "barn_id": None,
                               "email": f"deleted-{uid}@example.test", "full_name": "Deleted User",
                               "deleted_at": "2026-11-20T10:00:00+00:00"})
    now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    row = pc.new_credential(provider={"id": uid, "role": "veterinarian"}, kind="veterinary_license",
                            credential_label="Veterinary licence", issuer="Synthetic State Board",
                            jurisdiction="US-KY", license_number="SYN-2001", claimed_expires_at=None, now=now)
    await db[pc.COLLECTION].insert_one(dict(row))
    await db[pc.ANSWERS].insert_one({"_id": pc.number_lock_id(uid, "US-KY", row["license_key"]),
                                     "provider_user_id": uid, "jurisdiction": "US-KY",
                                     "license_key": row["license_key"]})
    return row["id"]


def test_a_failed_step_is_recorded_and_the_hourly_pass_finishes_it(client, db, step_ups, monkeypatch):
    _, waiting, _ = _three(client, db)
    real = pc.close_for_deleted_account

    async def fails(*a, **k):
        raise RuntimeError("synthetic: the database went away")
    monkeypatch.setattr(pc, "close_for_deleted_account", fails)
    _delete_the_vet(client, db)                                             # the deletion itself still completes
    assert al.PROVIDER_CREDENTIALS_STEP in db.users.find_one({"id": tpc.VET})["deletion_cleanup_incomplete"]
    assert _row(db, waiting)["status"] == pc.PENDING_REVIEW and "provider_deleted_at" not in _row(db, waiting)
    monkeypatch.setattr(pc, "close_for_deleted_account", real)

    async def sweep():
        from motor.motor_asyncio import AsyncIOMotorClient
        import os
        handle = AsyncIOMotorClient(os.environ["MONGO_URL"], directConnection=True)
        try:
            return await al.finish_removals_of_deleted_accounts(handle[db.name])
        finally:
            handle.close()
    counts = asyncio.run(sweep())
    assert counts["credentials_closed"] == 3 and counts["failed"] == 0
    assert _row(db, waiting)["status"] == pc.WITHDRAWN and _row(db, waiting)["provider_deleted_at"]
    assert db[pc.ANSWERS].count_documents({"provider_user_id": tpc.VET}) == 0
    assert al.PROVIDER_CREDENTIALS_STEP not in (
        db.users.find_one({"id": tpc.VET}).get("deletion_cleanup_incomplete") or [])
    assert asyncio.run(sweep())["credentials_closed"] == 0                  # and nothing is done twice


def test_the_hourly_pass_closes_a_row_written_while_the_account_was_being_deleted():
    async def check(db):
        cid = await _gone(db)
        counts = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert counts["credentials_open"] == 1 and counts["credentials_closed"] == 0
        assert "provider_deleted_at" not in await db[pc.COLLECTION].find_one({"id": cid})   # a dry run changes nothing
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["credentials_closed"] == 1
        row = await db[pc.COLLECTION].find_one({"id": cid}, {"_id": 0})
        # Counted from when the account was deleted, not from when the pass got to it.
        assert row["status"] == pc.WITHDRAWN and row["retention_from"] == "2026-11-20T10:00:00+00:00"
        assert set(row) <= KEPT and await db[pc.ANSWERS].count_documents({}) == 0
    run_db(check)


def test_a_row_that_changes_while_it_is_being_closed_is_read_again(monkeypatch):
    """A reopen (or any write) that lands between the close's read and its write: the close's write is fenced on the
    revision it read, so it reads the row again and closes it as it now stands. A reopened claim is withdrawn."""
    import os
    from pymongo import MongoClient

    async def check(db):
        cid = await _gone(db)
        await db[pc.COLLECTION].update_one({"id": cid}, {"$set": {"status": pc.REJECTED, "revision": 3}})
        other = MongoClient(os.environ["MONGO_URL"], directConnection=True)
        real, landed = pc.removed_at_deletion, []

        def a_reopen_lands_first(row):
            if not landed:
                landed.append(True)
                other[db.name][pc.COLLECTION].update_one({"id": cid}, {
                    "$set": {"status": pc.PENDING_REVIEW, "waiting_since": "2026-11-20T09:59:59+00:00"},
                    "$inc": {"revision": 1},
                    "$push": {"history": {"at": "2026-11-20T09:59:59+00:00", "event": "reopened",
                                          "actor_user_id": "super-1", "from": pc.REJECTED,
                                          "to": pc.PENDING_REVIEW, "reason": "The board corrected its register."}}})
            return real(row)
        monkeypatch.setattr(pc, "removed_at_deletion", a_reopen_lands_first)
        try:
            assert await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00") == 1
        finally:
            other.close()
        row = await db[pc.COLLECTION].find_one({"id": cid}, {"_id": 0})
        assert landed and row["status"] == pc.WITHDRAWN and row["provider_deleted_at"]
        assert [h["event"] for h in row["history"]][-2:] == ["reopened", "account_deleted"]
        assert "waiting_since" not in row and set(row) <= KEPT
    run_db(check)


def test_a_delivered_notice_keeps_its_warning_without_the_label_the_provider_typed():
    """The lead, 24 Nov 2026: an owner's delivered notice stays as written, warning included (the Founder's F-4:
    "their own history"), except anything beyond the credential's kind, jurisdiction and status word. The warning
    names the credential by the label the provider typed, so that part gives way to the kind and the rest stays."""
    from core import provider_booking_requests as pbr

    def notice(nid, request):
        return {"id": nid, "user_id": "owner-1", "event_id": request["id"],
                "event_type": "provider_booking_request.share_asked", "category": "providers",
                "title": "Pat Manager asked Dr Synthetic about Comet",
                "summary": "Nothing is shared with Dr Synthetic unless you choose to share the care records. "
                           + pbr._warning_text(request["credential_warning"])}

    async def check(db):
        await _gone(db)
        mine, theirs = _booking("br-2", "vet-gone", "suspended"), _booking("br-other", "vet-alive", "suspended")
        mine["credential_warning"][0]["credential_label"] = theirs["credential_warning"][0]["credential_label"] = \
            "Dr S, DVM, licence 4471"
        await db[pbr.COLLECTION].insert_many([dict(mine), dict(theirs)])
        await db.notifications.insert_many([notice("n-mine", mine), notice("n-other", theirs),
                                            {**notice("n-plain", mine), "id": "n-plain",
                                             "event_type": "provider_booking_request.accepted"}])
        other = await db.notifications.find_one({"id": "n-other"})
        plain = await db.notifications.find_one({"id": "n-plain"})
        assert "Dr S, DVM, licence 4471 (US-KY) reads suspended." in (await db.notifications.find_one(
            {"id": "n-mine"}))["summary"]
        await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00")
        kept = await db.notifications.find_one({"id": "n-mine"})
        assert kept["summary"] == ("Nothing is shared with Dr Synthetic unless you choose to share the care records. "
                                   "Warning: Veterinary licence (US-KY) reads suspended.")
        assert kept["title"] == "Pat Manager asked Dr Synthetic about Comet"   # the name stays as it was written
        assert await db.notifications.find_one({"id": "n-other"}) == other     # a living provider's is untouched
        assert await db.notifications.find_one({"id": "n-plain"}) == plain     # and so is any other kind of notice
        await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00")
        assert await db.notifications.find_one({"id": "n-mine"}) == kept       # run again: nothing more changes
    run_db(check)


def test_a_copy_not_yet_emptied_is_withheld_from_the_owner_once_the_account_is_deleted():
    """The closing step can fail while the deletion completes. Until the hourly pass empties the stored copy, the
    owner's views of the request leave it out anyway, because they read the provider's account (CodeRabbit)."""
    from core import provider_booking_requests as pbr

    async def check(db):
        await db.users.insert_many([
            {"id": "vet-gone", "role": "veterinarian", "account_status": "deleted", "barn_id": None},
            {"id": "vet-alive", "role": "veterinarian", "account_status": "active", "barn_id": None}])
        await db[pbr.COLLECTION].insert_many([_booking("br-gone", "vet-gone", "suspended"),
                                              _booking("br-alive", "vet-alive", "suspended")])
        stored = await db[pbr.COLLECTION].find_one({"id": "br-gone"})
        assert stored["credentials_at_request"]["on_record"] and stored["credential_warning"]   # not emptied yet
        nothing = {"credentials": [], "on_record": False, "adverse": False}
        listed = {r["id"]: r for r in await pbr.mine(db, {"id": "owner-1"})}
        one = await pbr.get_mine(db, {"id": "owner-1"}, "br-gone")
        for shown in (listed["br-gone"], one):
            assert shown["credentials_at_request"] == nothing and shown["credential_warning"] == []
        alive = await pbr.get_mine(db, {"id": "owner-1"}, "br-alive")
        assert alive["credentials_at_request"]["credentials"][0]["status"] == "suspended"
        assert alive["credential_warning"] and listed["br-alive"] == alive
        assert await db[pbr.COLLECTION].find_one({"id": "br-gone"}) == stored    # a read changes nothing stored
    run_db(check)


def test_an_owners_notice_names_a_warned_credential_by_its_kind_for_every_provider(monkeypatch):
    """The lead, 24 Nov 2026: the owner's notice names a warned credential by its kind, jurisdiction and status for
    every provider, living ones included, so no stored notice ever holds text the provider typed and nothing needs
    rewriting at a deletion. The booking form's own warning is a live read and keeps the label."""
    from core import provider_booking_requests as pbr
    from core import provider_dormancy

    async def owners(db, horse):
        return ["owner-1", "owner-2"]
    monkeypatch.setattr(provider_dormancy, "deciders", owners)

    async def check(db):
        await db.users.insert_many([
            {"id": "vet-gone", "role": "veterinarian", "account_status": "deleted", "barn_id": None},
            {"id": "vet-alive", "role": "veterinarian", "account_status": "active", "barn_id": None}])
        horses, sender = [{"id": "h1", "name": "Comet"}], {"id": "manager-1"}
        for rid, provider in (("br-gone", "vet-gone"), ("br-alive", "vet-alive")):
            request = _booking(rid, provider, "suspended")
            request["credential_warning"][0]["credential_label"] = "Dr S, DVM"
            request["requester_name"] = "Pat Manager"
            assert pbr._warning_text(request["credential_warning"]) == "Warning: Dr S, DVM (US-KY) reads suspended."
            assert await pbr._ask_owner_side(db, request, horses, sender) == 2
        notices = await db.notifications.find({}).to_list(None)
        assert len(notices) == 4
        for notice in notices:
            assert notice["summary"] == ("Nothing is shared with Dr Synthetic unless you choose to share the care "
                                         "records. Warning: Veterinary licence (US-KY) reads suspended."), notice
            assert "Dr S, DVM" not in str(notice)
    run_db(check)


def test_every_credential_kind_has_a_readable_name_so_a_raw_token_never_reaches_an_owner():
    from typing import get_args
    from routes.provider_credentials import CredentialIn
    assert set(pc.KIND_NAMES) == set(pc.KINDS)                       # a kind added later without a name fails here
    assert set(get_args(CredentialIn.model_fields["kind"].annotation)) == set(pc.KINDS)
    for kind in pc.KINDS:
        name = pc.kind_name(kind)
        assert name and "_" not in name and name != kind and name[0].isupper(), (kind, name)
    assert pc.kind_name("veterinary_license") == "Veterinary licence"
    assert pc.kind_name("a_kind_nobody_named") == "Credential" and pc.kind_name(None) == "Credential"


def test_the_deletion_moves_every_revision_before_anything_else_so_a_stale_write_is_fenced_out(monkeypatch):
    """Each answer, decision and reopen fences its write on the revision it read. The close moves every revision of
    the provider's open rows as its first act, so a write that read a row before the deletion matches nothing
    afterwards, even when the rest of the close then fails and the row is left unstamped."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.update_one

    async def check(db):
        cid = await _gone(db)
        before = await db[pc.COLLECTION].find_one({"id": cid}, {"_id": 0})

        async def fails(self, filt, update, *a, **k):
            if self.name == pc.COLLECTION:
                raise RuntimeError("synthetic: the database went away")
            return await real(self, filt, update, *a, **k)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", fails)
        with pytest.raises(RuntimeError):
            await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00")
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
        after = await db[pc.COLLECTION].find_one({"id": cid}, {"_id": 0})
        assert "provider_deleted_at" not in after and after["revision"] == before["revision"] + 1
        assert {k: v for k, v in after.items() if k != "revision"} == {k: v for k, v in before.items() if k != "revision"}
        # A decision that read the row before the deletion: its fenced write now matches nothing.
        stale = await db[pc.COLLECTION].update_one(
            {"id": cid, "status": before["status"], "revision": before["revision"]}, {"$set": {"status": pc.VERIFIED}})
        assert stale.matched_count == 0
    run_db(check)


def test_a_label_with_a_null_character_or_pattern_characters_does_not_break_the_hold_check():
    """The hold check finds the notices the close would still change by the same test the close uses (the written
    warning is in the summary), not by a database pattern: a label can hold any character a provider typed."""
    from core import provider_booking_requests as pbr

    async def check(db):
        await db.users.insert_one({"id": "vet-gone", "role": "veterinarian", "account_status": "deleted",
                                   "barn_id": None, "email": "deleted-vet-gone@example.test",
                                   "full_name": "Deleted User", "deleted_at": "2026-11-20T10:00:00+00:00"})
        request = _booking("br-odd", "vet-gone", "suspended")
        request["credential_warning"][0]["credential_label"] = "Dr\u0000S (DVM) [a-z]+ .*"
        written = ("Nothing is shared with Dr Synthetic unless you choose to share the care records. "
                   + pbr._warning_text(request["credential_warning"]))
        await db[pbr.COLLECTION].insert_one(dict(request))
        await db.notifications.insert_many([
            {"id": "n-odd", "user_id": "owner-1", "event_id": "br-odd", "event_type": pbr.SHARE_ASKED_EVENT,
             "summary": written},
            {"id": "n-unrelated", "user_id": "owner-2", "event_id": "br-odd", "event_type": pbr.SHARE_ASKED_EVENT,
             "summary": "Nothing is shared with Dr Synthetic unless you choose to share the care records."}])
        target = await pbr.notices_a_deletion_rewrites(db, "vet-gone")
        assert [n["id"] for n in await db.notifications.find(target).to_list(None)] == ["n-odd"]
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"user_id": "owner-1"}, placed_by=SUPPORT)
        assert (await al.finish_removals_of_deleted_accounts(db))["credentials_held"] == 1   # found, not an error
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await al.finish_removals_of_deleted_accounts(db)
        assert (await db.notifications.find_one({"id": "n-odd"}))["summary"].endswith(
            "Warning: Veterinary licence (US-KY) reads suspended.")
    run_db(check)


def test_a_notice_already_rewritten_no_longer_holds_the_account():
    """A hold counts only a notice the close would still change. One already rewritten (the close stopped after
    it) is not a row this deletion changes, so a hold on it doesn't keep the hourly pass away (CodeRabbit)."""
    from core import provider_booking_requests as pbr

    async def check(db):
        await db.users.insert_one({"id": "vet-gone", "role": "veterinarian", "account_status": "deleted",
                                   "barn_id": None, "email": "deleted-vet-gone@example.test",
                                   "full_name": "Deleted User", "deleted_at": "2026-11-20T10:00:00+00:00"})
        request = _booking("br-warned", "vet-gone", "suspended")
        request["credential_warning"][0]["credential_label"] = "Dr S, DVM"
        await db[pbr.COLLECTION].insert_one(dict(request))
        rewritten = ("Nothing is shared with Dr Synthetic unless you choose to share the care records. "
                     "Warning: Veterinary licence (US-KY) reads suspended.")
        await db.notifications.insert_one({"id": "n-done", "user_id": "owner-1", "event_id": "br-warned",
                                           "event_type": pbr.SHARE_ASKED_EVENT, "summary": rewritten})
        await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                         scope={"collection": "notifications", "record_id": "n-done"},
                                         placed_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert "credentials_held" not in counts and counts["failed"] == 0
        assert (await db.notifications.find_one({"id": "n-done"}))["summary"] == rewritten
        assert not (await db[pbr.COLLECTION].find_one({"id": "br-warned"}))["credentials_at_request"]["on_record"]
    run_db(check)


def test_the_hourly_pass_empties_a_copy_left_on_a_booking_request():
    """A booking request written while the account was being deleted, or a close that stopped after its stamps, can
    leave a copy with nothing else to select the account by: a deleted provider's request that still holds a copy
    on record is enough (the fourth review of #1711)."""
    async def check(db):
        await db.users.insert_one({"id": "vet-gone", "role": "veterinarian", "account_status": "deleted",
                                   "barn_id": None, "email": "deleted-vet-gone@example.test",
                                   "full_name": "Deleted User", "deleted_at": "2026-11-20T10:00:00+00:00"})
        await db.users.insert_one({"id": "vet-alive", "role": "veterinarian", "account_status": "active",
                                   "barn_id": None, "email": "vet-alive@example.test", "full_name": "Vet"})
        await db[pc.BOOKING_REQUESTS].insert_many([_booking("br-late", "vet-gone", "suspended"),
                                                   _booking("br-alive", "vet-alive", "suspended")])
        alive = await db[pc.BOOKING_REQUESTS].find_one({"id": "br-alive"})
        assert await db[pc.COLLECTION].count_documents({}) == 0 and await db[pc.ANSWERS].count_documents({}) == 0
        dry = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert (await db[pc.BOOKING_REQUESTS].find_one({"id": "br-late"}))["credentials_at_request"]["on_record"]
        assert dry["credentials_closed"] == 0
        await al.finish_removals_of_deleted_accounts(db)
        late = await db[pc.BOOKING_REQUESTS].find_one({"id": "br-late"})
        assert late["credentials_at_request"] == {"credentials": [], "on_record": False, "adverse": False}
        assert late["credential_warning"] == []
        assert await db[pc.BOOKING_REQUESTS].find_one({"id": "br-alive"}) == alive   # a living provider's stays
    run_db(check)


def test_the_hourly_pass_leaves_a_living_accounts_rows_alone():
    async def check(db):
        cid = await _gone(db, uid="vet-alive", status="active")
        before = await db[pc.COLLECTION].find_one({"id": cid})
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["credentials_closed"] == 0
        assert await db[pc.COLLECTION].find_one({"id": cid}) == before
        assert await db[pc.ANSWERS].count_documents({}) == 1
    run_db(check)


@pytest.mark.parametrize("held", ["a credential", "the number's own row", "a booking request's copy"])
def test_the_hourly_pass_keeps_a_held_accounts_rows_until_the_hold_is_lifted(held):
    async def check(db):
        cid = await _gone(db)
        await db[pc.BOOKING_REQUESTS].insert_one(_booking("br-held", "vet-gone"))
        before = await db[pc.COLLECTION].find_one({"id": cid})
        scope = ({"collection": pc.COLLECTION, "record_id": cid} if held == "a credential" else
                 {"collection": pc.ANSWERS, "record_id": (await db[pc.ANSWERS].find_one({}))["_id"]}
                 if held == "the number's own row" else
                 {"collection": pc.BOOKING_REQUESTS, "record_id": "br-held"})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope=scope, placed_by=SUPPORT)
        copy = await db[pc.BOOKING_REQUESTS].find_one({"id": "br-held"})
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["credentials_held"] == 1 and counts["credentials_closed"] == 0
        assert await db[pc.COLLECTION].find_one({"id": cid}) == before
        assert await db[pc.ANSWERS].count_documents({}) == 1
        assert await db[pc.BOOKING_REQUESTS].find_one({"id": "br-held"}) == copy        # the copy waits too
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert (await al.finish_removals_of_deleted_accounts(db))["credentials_closed"] == 1
        assert (await db[pc.COLLECTION].find_one({"id": cid}))["provider_deleted_at"]
        assert await db[pc.ANSWERS].count_documents({}) == 0
        assert (await db[pc.BOOKING_REQUESTS].find_one({"id": "br-held"}))["credentials_at_request"] == {
            "credentials": [], "on_record": False, "adverse": False}
    run_db(check)


# ---- minimising, as a rule ----------------------------------------------------------------------------------------

def test_only_the_named_fields_are_kept_whatever_else_a_row_holds():
    assert set(pc.KEPT_AFTER_DELETION) == KEPT
    row = {**pc.new_credential(provider={"id": "p1", "role": "farrier"}, kind="farrier_certification",
                               credential_label="Farrier certificate", issuer="Synthetic Guild", jurisdiction="US-KY",
                               license_number="SYN-3001", claimed_expires_at="2030-01-01",
                               now=datetime(2026, 11, 1, tzinfo=timezone.utc)),
           "waiting_since": "2026-11-01T00:00:00+00:00", "answer": {"evidence": "x"}, "renewal_of": ["pcred_a"],
           "prior_restrictions": ["Equine only"], "something_added_later": True, "_id": "mongo-id"}
    removed = pc.removed_at_deletion(row)
    assert removed == sorted(["answer", "claimed_expires_at", "credential_label", "expires_at", "prior_restrictions",
                              "provider_role_at_claim", "renewal_of", "restrictions", "self_reported",
                              "something_added_later", "verification", "waiting_since"])
    assert set(row) - set(removed) - {"_id"} <= KEPT                # nothing else is on a new row to keep
    assert set(pc.KEPT_IN_HISTORY) == KEPT_IN_HISTORY


@pytest.mark.parametrize("late", ["a decision", "an answer"])
def test_a_write_that_lands_just_before_the_close_is_closed_as_it_then_stands(late):
    """The named limit (the lead, 24 Nov 2026): a write can land in the instant between its last read of the account
    and the deletion's revision move. The close reads the row again and closes it as it then stands: a decision
    stays in the kept history, and a claim that an answer sent back to waiting is withdrawn."""
    async def check(db):
        cid = await _gone(db)
        when = "2026-11-20T09:59:59.900000+00:00"                    # after the tombstone's read, before the close
        if late == "a decision":
            landed = {"$set": {"status": pc.VERIFIED, "restrictions": ["Equine only"],
                               "expires_at": "2030-01-01T00:00:00+00:00",
                               "verification": {"reviewer_user_id": "admin-1", "reviewed_at": when}},
                      "$inc": {"revision": 1},
                      "$push": {"history": {"at": when, "event": "verify", "actor_user_id": "admin-1",
                                            "from": pc.PENDING_REVIEW, "to": pc.VERIFIED, "reason": None,
                                            "source": "https://board.example.invalid"}}}
        else:
            await db[pc.COLLECTION].update_one({"id": cid}, {"$set": {"status": pc.REJECTED}, "$push": {"history": {
                "at": "2026-11-10T12:00:00+00:00", "event": "reject", "actor_user_id": "admin-1",
                "from": pc.PENDING_REVIEW, "to": pc.REJECTED, "reason": "No match"}}})
            landed = {"$set": {"status": pc.PENDING_REVIEW, "waiting_since": when,
                               "answer": {"at": when, "evidence": "The board's letter"}},
                      "$inc": {"revision": 1},
                      "$push": {"history": {"at": when, "event": "answered", "actor_user_id": "vet-gone",
                                            "from": pc.REJECTED, "to": pc.PENDING_REVIEW,
                                            "evidence": "The board's letter"}}}
        await db[pc.COLLECTION].update_one({"id": cid}, landed)
        assert await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00") == 1
        row = await db[pc.COLLECTION].find_one({"id": cid}, {"_id": 0})
        assert row["provider_deleted_at"] == "2026-11-20T10:00:00+00:00" and set(row) <= KEPT
        events = [e["event"] for e in row["history"]]
        if late == "a decision":
            assert row["status"] == pc.VERIFIED and events == ["claimed", "verify"]          # the decision is kept
            assert row["history"][-1] == {"at": when, "event": "verify", "actor_user_id": "admin-1",
                                          "from": pc.PENDING_REVIEW, "to": pc.VERIFIED, "reason": None}
        else:
            assert row["status"] == pc.WITHDRAWN                                               # never decided
            assert events == ["claimed", "reject", "answered", "account_deleted"]
            assert "evidence" not in row["history"][2]
    run_db(check)


def test_the_stamp_and_the_removal_are_one_write(monkeypatch):
    """No row is ever stamped with the extra fields still on it: the stamp, the removal and the cut history go in
    one write per row, and a write that fails leaves the row exactly as it was."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.update_one

    async def check(db):
        cid = await _gone(db)
        await db[pc.COLLECTION].update_one({"id": cid}, {"$set": {
            "status": pc.VERIFIED, "restrictions": ["Equine only"], "expires_at": "2030-01-01T00:00:00+00:00",
            "verification": {"reviewer_user_id": "a1", "source": "https://board.example.invalid"},
            "verification_history": [{"reviewer_user_id": "a1"}]}})
        before = await db[pc.COLLECTION].find_one({"id": cid})
        writes = []

        async def fails(self, filt, update, *a, **k):
            if self.name == pc.COLLECTION:
                writes.append(update)
                raise RuntimeError("synthetic: the database went away")
            return await real(self, filt, update, *a, **k)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", fails)
        with pytest.raises(RuntimeError):
            await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00")
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
        left = await db[pc.COLLECTION].find_one({"id": cid})
        assert {k: v for k, v in left.items() if k != "revision"} == {k: v for k, v in before.items() if k != "revision"}
        assert len(writes) == 1                                                 # not stamped, nothing removed
        write = writes[0]
        assert write["$set"]["provider_deleted_at"] == write["$set"]["retention_from"] == "2026-11-20T10:00:00+00:00"
        assert {"restrictions", "expires_at", "verification", "verification_history"} <= set(write["$unset"])
        assert all(set(event) <= KEPT_IN_HISTORY for event in write["$set"]["history"])
        await pc.close_for_deleted_account(db, "vet-gone", at="2026-11-20T10:00:00+00:00")
        assert set(await db[pc.COLLECTION].find_one({"id": cid}, {"_id": 0})) <= KEPT
    run_db(check)


def test_a_cut_declined_record_still_carries_what_another_accounts_claim_is_matched_on(client, db, step_ups):
    """C3b's other-account check (not built yet) flags a new account claiming a number another account was declined
    for. It matches on the jurisdiction and the licence key, and reads the decline: a cut record keeps all three."""
    declined = _claim(client, "SYN-1015")
    _reject(client, db, declined)
    was = _row(db, declined)
    _delete_the_vet(client, db)
    # Another account claims the same number in the same jurisdiction, spelled its own way.
    made = tpc.claim(client, body={**tpc.CLAIM, "license_number": "syn 1015"}, h=tpc.headers(tpc.VET2, "farrier"))
    assert made.status_code == 200, made.text                       # another account's decline doesn't refuse it today
    theirs = _row(db, made.json()["id"])
    match = list(db.provider_credentials.find(
        {"jurisdiction": theirs["jurisdiction"], "license_key": theirs["license_key"],
         "provider_user_id": {"$ne": tpc.VET2}, "status": pc.REJECTED}, {"_id": 0}))
    assert [m["id"] for m in match] == [declined]
    kept = match[0]
    assert kept["provider_deleted_at"] and set(kept) <= KEPT
    assert (kept["license_number"], kept["issuer"], kept["kind"]) == (was["license_number"], was["issuer"], was["kind"])
    decline = next(e for e in kept["history"] if e["event"] == "reject")
    assert decline["actor_user_id"] == tpc.ADMIN and decline["reason"] == "No match on the board's register"


def test_the_history_keeps_every_event_and_drops_only_what_the_provider_wrote():
    history = [
        {"at": "t1", "event": "claimed", "actor_user_id": "p1", "from": None, "to": "pending_review"},
        {"at": "t2", "event": "reject", "actor_user_id": "a1", "from": "pending_review", "to": "rejected",
         "reason": "No match"},
        {"at": "t3", "event": "answered", "actor_user_id": "p1", "from": "rejected", "to": "pending_review",
         "evidence": "My married name", "source": "https://board.example.invalid"},
        {"at": "t4", "event": "verify", "actor_user_id": "a2", "from": "pending_review", "to": "verified",
         "reason": None, "source": "https://board.example.invalid/lookup", "authority_status_seen": "Active"},
        {"at": "t5", "event": "withdrawn", "actor_user_id": "p1", "from": "pending_review", "to": "withdrawn",
         "reason": "I moved abroad"},
        {"at": "t6", "event": "reopened", "actor_user_id": "s1", "from": "rejected", "to": "pending_review",
         "reason": "The board corrected its register."},
    ]
    history[1]["something_added_later"] = "a field a later change adds to an event"
    kept = pc.history_after_deletion(history)
    assert kept == _without_the_providers_own_words(history)
    assert kept[1] == {"at": "t2", "event": "reject", "actor_user_id": "a1", "from": "pending_review",
                       "to": "rejected", "reason": "No match"}                  # the decision and its reason
    assert kept[5]["reason"] == "The board corrected its register."              # a reopen's reason is a decision's
    assert kept[3] == {"at": "t4", "event": "verify", "actor_user_id": "a2", "from": "pending_review",
                       "to": "verified", "reason": None}                         # no source, no status seen
    assert kept[2] == {k: history[2][k] for k in ("at", "event", "actor_user_id", "from", "to")}
    assert "reason" not in kept[4]                                               # the provider's own words


# ---- retention -----------------------------------------------------------------------------------------------------

def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def _record(cid, uid, created_days, deleted_days=None):
    row = {"id": cid, "provider_user_id": uid, "status": pc.VERIFIED, "license_number": "SYN-" + cid,
           "created_at": _ago(created_days)}
    if deleted_days is not None:
        row["provider_deleted_at"] = row["retention_from"] = _ago(deleted_days)
    return row


def test_a_credential_record_is_a_legal_record_counted_from_the_deletion_stamp():
    assert retention.LEGAL_RECORD_COLLECTIONS[pc.COLLECTION] == "retention_from"
    assert pc.COLLECTION not in retention.SOFT_DELETE_COLLECTIONS
    assert pc.COLLECTION not in retention.DELETED_ACCOUNT_COLLECTIONS
    assert "provider_user_id" in retention._USER_FIELDS            # a hold on the person reaches their records
    assert pc.RETENTION_FROM == "retention_from"


def test_only_records_of_accounts_deleted_seven_years_ago_go_and_a_held_persons_stay(monkeypatch, storage):  # noqa: F811
    db = _DB()
    db.seed(pc.COLLECTION, [
        _record("alive-old", "vet-a", 10 * 365),                    # the account lives: never selected, however old
        _record("deleted-long-ago", "vet-b", 10 * 365, 8 * 365),    # deleted 8 years ago: goes
        _record("deleted-lately", "vet-c", 10 * 365, 2 * 365),      # deleted 2 years ago: kept
        _record("deleted-held", "vet-d", 10 * 365, 8 * 365),        # deleted 8 years ago, the person under a hold
    ])
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-41", reason="A board's inquiry about one vet",
                                           scope={"user_id": "vet-d"}, placed_by=SUPPORT))
    dry = asyncio.run(retention.run_retention_job(db, now=NOW, apply=False, actor=RETENTION_SUPER))
    report = dry["phases"]["legal_records_expired"]["collections"][pc.COLLECTION]
    assert (report["candidates"], report["held"], report["purged"]) == (1, 1, 1)   # the dry run reports them
    assert len(db[pc.COLLECTION].rows) == 4, "a dry run removes nothing"
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=RETENTION_SUPER))
    assert sorted(r["id"] for r in db[pc.COLLECTION].rows) == ["alive-old", "deleted-held", "deleted-lately"]


# ---- what the deletion page says -----------------------------------------------------------------------------------

def test_a_notice_already_delivered_to_someone_else_stays_as_the_deletion_page_says(client, db, step_ups):
    line = _line("kept", "Messages you sent and reports you filed")
    assert "notices already delivered to other people" in line
    assert line.endswith("your name stays as it was written.")
    delivered = {"id": "n-delivered", "user_id": tpc.OWNER, "event_id": "br-x",
                 "event_type": "provider_booking_request.share_asked", "category": "providers",
                 "title": "Pat Manager asked Pcred-Vet about Comet",
                 "summary": "Nothing is shared with Pcred-Vet unless you choose to share the care records."}
    db.notifications.insert_one(dict(delivered))
    _delete_the_vet(client, db)
    assert db.notifications.find_one({"id": "n-delivered"}, {"_id": 0}) == delivered


def test_the_kept_block_says_what_is_kept_of_a_licence_check_and_for_how_long():
    line = _line("kept", "If you are a provider, the record of each licence check")
    assert "your licence number" in line and line.endswith("kept for at least seven years.")
    assert retention.LEGAL_RECORD_RETENTION_DAYS >= 7 * 365
    assert retention.LEGAL_RECORD_COLLECTIONS[pc.COLLECTION] == pc.RETENTION_FROM


def test_the_register_keeps_its_9_september_row_and_records_the_founders_pv_1_beside_it():
    """The register's retention table is the Founder's decision of 9 Sep 2026 and stays as written. The Founder's
    PV-1 (24 Nov 2026) is recorded beside it, in the Founder's words, not written into the older row."""
    from pathlib import Path
    register = (Path(__file__).resolve().parents[2] / "docs" / "SERVICE_PROVIDER_REGISTER.md").read_text("utf-8")
    decided = next(line for line in register.splitlines() if line.startswith("| Legal and audit records"))
    assert "consent and attestation records, signed documents, KYC reviews)" in decided
    assert "licence" not in decided
    note = next(line for line in register.splitlines() if line.startswith("**Founder decision PV-1"))
    assert '"PV-1 keep it for 7 years after deletion, then remove it"' in note
    assert "a deleted provider's licence checks" in note and "Provisional" not in register
    # PV-1 ends "and the privacy policy says so": until it does, the switch stays off in production.
    assert "`PROVIDER_FEATURES=credentials` stays off in production until the privacy policy" in register


# ---- the provider's own export -------------------------------------------------------------------------------------

def test_a_providers_export_holds_what_they_sent_and_each_decision_and_names_no_reviewer(client, db, step_ups):
    verified, waiting, answered = _three(client, db)
    out = client.get("/api/account/export", headers=tpc.VET_H())
    assert out.status_code == 200, out.text
    body = out.json()
    rows = {r["id"]: r for r in body["provider_credentials"]}
    assert set(rows) == {verified, waiting, answered}
    assert rows[verified]["license_number"] == "SYN-1001" and rows[verified]["restrictions"] == ["Equine only"]
    assert [h["event"] for h in rows[answered]["history"]] == ["claimed", "reject", "answered"]
    assert rows[answered]["answer"]["evidence"]                               # what they sent
    assert tpc.ADMIN not in str(body["provider_credentials"]) and "reviewer_user_id" not in str(rows)
    assert body["cut_off"]["provider_credentials"] is False
    assert "if you are a provider, your licence checks" in body["note"]


def test_the_export_holds_every_answer_the_provider_sent_not_only_the_latest(client, db, step_ups):
    cid = _claim(client, "SYN-1010")
    _reject(client, db, cid)
    first = {"evidence": "First: the board reissued it under my married name.", "source": "https://a.example.invalid"}
    assert _answer(client, cid, body=first).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    assert _reopen(client, db, cid).status_code == 200
    _reject(client, db, cid, by=ADMIN2)
    second = {"evidence": "Second: here is the board's letter.", "source": "https://b.example.invalid"}
    assert _answer(client, cid, body=second).status_code == 200
    row = next(r for r in client.get("/api/account/export", headers=tpc.VET_H()).json()["provider_credentials"]
               if r["id"] == cid)
    sent = [(h["evidence"], h["source"]) for h in row["history"] if h["event"] == "answered"]
    assert sent == [(first["evidence"], first["source"]), (second["evidence"], second["source"])]
    assert "actor_user_id" not in str(row["history"]) and ADMIN2 not in str(row)


def test_someone_with_no_credentials_has_no_such_section(client, db, step_ups):
    body = client.get("/api/account/export", headers=tpc.headers(tpc.OWNER, "horse_owner")).json()
    assert "provider_credentials" not in body and body["cut_off"]["provider_credentials"] is False
