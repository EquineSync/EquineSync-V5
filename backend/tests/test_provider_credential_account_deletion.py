"""Account deletion and retention cover a provider's credential records (board #1708; the lead's ruling, 24 Nov 2026:
KEEP, to be confirmed by the founder before ``credentials`` goes on in production).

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

KEPT = {"id", "provider_user_id", "kind", "credential_label", "issuer", "jurisdiction", "license_number",
        "license_key", "status", "restrictions", "expires_at", "verification", "verification_history", "history",
        "revision", "created_at", "updated_at", "provider_deleted_at", "retention_from"}
GONE = "This provider's account was deleted, so this record is kept as it stood. It can't be decided or reopened."


@pytest.fixture
def step_ups(monkeypatch):
    monkeypatch.setattr(tpc.privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_deletion")
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: _Stripe())
    seeded = tpc.seed(isolated_app_database)
    for uid, platform in ((ADMIN2, "platform_admin"), (SUPER, "super_admin")):
        seeded.users.insert_one({"id": uid, "barn_id": tpc.BARN, "role": "admin", "platform_role": platform,
                                 "full_name": uid.title(), "email": uid + "@example.invalid", "email_verified": True,
                                 "account_status": "active", "role_status": "active"})
    return seeded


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
        # What the check rests on stays exactly as it was.
        for field in ("id", "provider_user_id", "kind", "credential_label", "issuer", "jurisdiction",
                      "license_number", "license_key", "restrictions", "expires_at", "verification", "created_at"):
            assert row.get(field) == before[cid].get(field), (cid, field)
        assert row["history"][:len(before[cid]["history"])] == before[cid]["history"]
    # The verified credential keeps its status, its restriction and who checked it against what.
    kept = _row(db, verified)
    assert kept["status"] == pc.VERIFIED and kept["restrictions"] == ["Equine only"]
    assert kept["verification"]["reviewer_user_id"] == tpc.ADMIN and kept["verification"]["identity_match"] is True
    assert kept["history"] == before[verified]["history"]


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
    # The provider's answer stays in the history, as what the next decision would have weighed.
    assert [h["event"] for h in _row(db, answered)["history"]] == ["claimed", "reject", "answered", "account_deleted"]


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


def test_a_living_accounts_record_is_not_marked(client, db, step_ups):
    cid = _claim(client, "SYN-1005")
    view = client.get(f"/api/admin/provider-credentials/{cid}", headers=_h(ADMIN2)).json()
    assert view["account_deleted"] is False and view["can_decide"] is True and view["decide_blocked"] is None


# ---- legal holds -------------------------------------------------------------------------------------------------

def test_the_deletion_names_both_collections_among_the_rows_it_changes():
    rows = al.deletion_rows()
    assert rows[pc.COLLECTION] == ("provider_user_id",) and rows[pc.ANSWERS] == ("provider_user_id",)


@pytest.mark.parametrize("held", ["a credential", "the number's own row"])
def test_a_hold_on_a_row_the_deletion_would_change_refuses_it(client, db, step_ups, held):
    verified, waiting, answered = _three(client, db)
    if held == "a credential":
        _place(db, collection=pc.COLLECTION, record_id=verified)
    else:
        _place(db, collection=pc.ANSWERS, record_id=db[pc.ANSWERS].find_one({"provider_user_id": tpc.VET})["_id"])
    before = [_row(db, cid) for cid in (verified, waiting, answered)]
    out = _delete(client, tpc.VET_H())
    assert out.status_code == 409 and out.json()["detail"]["code"] == "account_deletion_unavailable", out.text
    assert not _deleted(db, {"id": tpc.VET})
    assert [_row(db, cid) for cid in (verified, waiting, answered)] == before
    assert db[pc.ANSWERS].count_documents({"provider_user_id": tpc.VET}) == 1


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


def test_the_hourly_pass_leaves_a_living_accounts_rows_alone():
    async def check(db):
        cid = await _gone(db, uid="vet-alive", status="active")
        before = await db[pc.COLLECTION].find_one({"id": cid})
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["credentials_closed"] == 0
        assert await db[pc.COLLECTION].find_one({"id": cid}) == before
        assert await db[pc.ANSWERS].count_documents({}) == 1
    run_db(check)


@pytest.mark.parametrize("held", ["a credential", "the number's own row"])
def test_the_hourly_pass_keeps_a_held_accounts_rows_until_the_hold_is_lifted(held):
    async def check(db):
        cid = await _gone(db)
        before = await db[pc.COLLECTION].find_one({"id": cid})
        scope = ({"collection": pc.COLLECTION, "record_id": cid} if held == "a credential" else
                 {"collection": pc.ANSWERS, "record_id": (await db[pc.ANSWERS].find_one({}))["_id"]})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope=scope, placed_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["credentials_held"] == 1 and counts["credentials_closed"] == 0
        assert await db[pc.COLLECTION].find_one({"id": cid}) == before
        assert await db[pc.ANSWERS].count_documents({}) == 1
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert (await al.finish_removals_of_deleted_accounts(db))["credentials_closed"] == 1
        assert (await db[pc.COLLECTION].find_one({"id": cid}))["provider_deleted_at"]
        assert await db[pc.ANSWERS].count_documents({}) == 0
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
    assert removed == sorted(["answer", "claimed_expires_at", "prior_restrictions", "provider_role_at_claim",
                              "renewal_of", "self_reported", "something_added_later", "waiting_since"])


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

def test_the_kept_block_says_what_is_kept_of_a_licence_check_and_for_how_long():
    line = _line("kept", "If you are a provider, the record of each licence check")
    assert "your licence number" in line and line.endswith("kept for at least seven years.")
    assert retention.LEGAL_RECORD_RETENTION_DAYS >= 7 * 365
    assert retention.LEGAL_RECORD_COLLECTIONS[pc.COLLECTION] == pc.RETENTION_FROM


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


def test_someone_with_no_credentials_has_no_such_section(client, db, step_ups):
    body = client.get("/api/account/export", headers=tpc.headers(tpc.OWNER, "horse_owner")).json()
    assert "provider_credentials" not in body and body["cut_off"]["provider_credentials"] is False
