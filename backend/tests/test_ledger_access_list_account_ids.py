"""The ledger access list carries no account ids (the lead, 11 Nov 2026, under Providers 4b's ruling that a decider
never reads a provider's account id).

GET /horses/{id}/ledger-access names each grantee and keys its actions on the grant id. Each item leaves out every
account id: the grantee's, who granted, revoked, activated or extended it (history and extended_review included).
active_viewer_user_ids is gone (no screen read it; each item's in_effect says the same). Whether this reader gave the
grant comes as granted_by_me, which is what the panel's End reads for a trainer; revoking still checks may_revoke.
The custodian-removal impact names the grants the custodian gave, without the grantee's account id.

The FD-27 grants harness: the real router over the fake DB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from test_horse_ledger_grants import MANAGER, OWNER, TRAINER, _client, _db, _grant, _quiet_audit, _removal  # noqa: F401

ACCESS = "/api/horses/h-bella/ledger-access"
END = (datetime.now(timezone.utc) + timedelta(days=10)).replace(microsecond=0)
LATER = END + timedelta(days=30)
ACCOUNTS = {"owner-1", "trainer-1", "mgr-1", "vet-1", "farrier-1"}
# Everything a full reader is given for a grant: the grant's view without account ids, and what the list adds.
SHOWN = {"id", "barn_id", "horse_id", "grant_type", "category", "grantee_email", "granted_by_role", "scope", "redactions",
         "listing_state_at_grant", "starts_at", "ends_at", "note", "retained_after_revocation", "created_at",
         "updated_at", "activated_at", "revoked_at", "revoke_reason", "history", "purpose", "projection_version",
         "reviewed_generated_at", "extended_review", "status", "category_label", "redacted_fields", "review",
         "in_effect", "can_extend", "grantee", "granted_by_me"}


def _account_keys(value, path=""):
    if isinstance(value, dict):
        return [f"{path}.{k}" for k in value if k in ("user_id", "user_ids") or k.endswith(("_user_id", "_user_ids"))] \
            + [p for k, v in value.items() for p in _account_keys(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in _account_keys(v, f"{path}[{i}]")]
    return []


def _strings(value):
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def _made(db, by, user_id, **body):
    made = _grant(db, by, user_id=user_id, **body)
    assert made.status_code == 200, made.text
    return made.json()["grant"]["id"]


def _list(db, who):
    got = _client(db, who).get(ACCESS)
    assert got.status_code == 200, got.text
    return got.json()


def test_every_full_reader_gets_each_grant_named_with_no_account_id(monkeypatch, _quiet_audit):
    monkeypatch.setenv("PROVIDER_FEATURES", "grant_extension")
    db = _db()
    owners = _made(db, OWNER, "vet-1", ends_at=END.isoformat())
    trainers = _made(db, TRAINER, "farrier-1")
    # an extension records who confirmed it, and the history who did each step
    extended = _client(db, OWNER).post(f"/api/horses/h-bella/ledger-access/{owners}/extend",
                                       json={"ends_at": LATER.isoformat(), "confirmed": True})
    assert extended.status_code == 200, extended.text
    for who in (OWNER, MANAGER, TRAINER):
        body = _list(db, who)
        assert body["people_shown"] is True, who["id"]
        assert "active_viewer_user_ids" not in body, who["id"]
        items = {i["id"]: i for i in body["items"]}
        for gid in (owners, trainers):
            assert set(items[gid]) == SHOWN, (who["id"], sorted(set(items[gid]) ^ SHOWN))
            assert _account_keys(items[gid]) == [], (who["id"], _account_keys(items[gid]))
            assert ACCOUNTS.isdisjoint(_strings(items[gid])), who["id"]
        assert items[owners]["grantee"]["full_name"] == "Vic" and items[trainers]["grantee"]["full_name"] == "Fay"
        assert [h["event"] for h in items[owners]["history"]][-1] == "extended"
        assert set(items[owners]["extended_review"]) == {"at", "previous_ends_at", "ends_at"}
    # whether this reader gave the grant, never who did
    assert {g["id"]: g["granted_by_me"] for g in _list(db, TRAINER)["items"]} == {owners: False, trainers: True}
    assert {g["id"]: g["granted_by_me"] for g in _list(db, OWNER)["items"]} == {owners: True, trainers: False}
    assert {g["id"]: g["granted_by_me"] for g in _list(db, MANAGER)["items"]} == {owners: False, trainers: False}
    # the record keeps them: only the read leaves them out
    stored = next(r for r in db.horse_access_grants.rows if r["id"] == owners)
    assert stored["grantee_user_id"] == "vet-1" and stored["granted_by_user_id"] == "owner-1"


def test_the_server_still_refuses_a_trainer_ending_a_grant_they_did_not_give(_quiet_audit):
    """granted_by_me only decides which End the panel shows; may_revoke decides on the server, as before."""
    db = _db()
    owners = _made(db, OWNER, "vet-1")
    trainers = _made(db, TRAINER, "farrier-1")
    forged = _client(db, TRAINER).post(f"{ACCESS}/{owners}/revoke", json={"reason": "Not mine to end"})
    assert forged.status_code == 403, forged.text
    assert next(r for r in db.horse_access_grants.rows if r["id"] == owners)["status"] == "active"
    own = _client(db, TRAINER).post(f"{ACCESS}/{trainers}/revoke", json={"reason": "Shoeing done"})
    assert own.status_code == 200, own.text


def test_the_removal_impact_names_the_grants_a_custodian_gave_without_account_ids(_quiet_audit):
    db = _db()
    gave = _made(db, TRAINER, "farrier-1")
    asked = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving on")   # the owner removes the trainer
    assert asked.status_code == 200, asked.text
    rid = next(r["id"] for r in db.custodian_removal_requests.rows if r.get("target_user_id") == "trainer-1")
    got = _client(db, OWNER).get(f"/api/horses/h-bella/custodian-removals/{rid}/impact")
    assert got.status_code == 200, got.text
    (issued,) = got.json()["issued_grants"]
    assert issued["id"] == gave and issued["grantee"]["full_name"] == "Fay"
    assert set(issued) == {"id", "grant_type", "category", "status", "grantee_email", "ends_at", "grantee"}
    assert _account_keys(issued) == [] and "farrier-1" not in _strings(issued)
