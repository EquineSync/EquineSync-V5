"""FF-07-R002: a lease starts when its agreement is signed (founder, 31 Oct 2026).

With ``HLC_FEATURES=lease_agreement_activation``:
- a new lessee grant awaits its agreement: it stays pending and gives nothing, even when the lessee has an account;
- barn management uploads a signed paper copy and confirming it marks the agreement in effect: the lease starts,
  once (a repeated confirm changes nothing; a revoked lease is never revived);
- a lease to an email with no account learns its lessee at signup but still waits for the agreement;
- the owner, the lessee and management read the signed copy through a short-lived link.
Off (the default), grants start exactly as before.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_leasee_grants as fd08t  # noqa: E402
from core import hlc_features  # noqa: E402
from core import leasee_grants as lg  # noqa: E402
from storage import UploadIntent  # noqa: E402

_quiet_audit = fd08t._quiet_audit
OWNER, MANAGER, LESSEE, GROOM = fd08t.OWNER, fd08t.MANAGER, fd08t.LESSEE, fd08t.GROOM


class _Storage:
    def __init__(self):
        self.puts: List[str] = []
        self.reads: List[str] = []

    def name(self):
        return "stub"

    def prepare_upload(self, *, key, mime, byte_size, ttl_minutes=15, **kwargs):
        self.puts.append(key)
        return UploadIntent(media_id="m1", upload_url=f"https://r2.example/put/{key}", upload_method="PUT",
                            public_url=None, storage_key=key, expires_at="2026-11-03T13:00")

    def prepare_read(self, *, key, ttl_minutes=15):
        self.reads.append(key)
        return f"https://r2.example/get/{key}?sig=short-lived"


@pytest.fixture
def storage(monkeypatch):
    stub = _Storage()
    monkeypatch.setattr("core.lease_agreements.get_provider", lambda: stub)
    return stub


@pytest.fixture
def agreement_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.LEASE_AGREEMENT_ACTIVATION)


def _lessees(db):
    return fd08t._horse(db).get(lg.HORSE_FIELD) or []


def _signed_copy(db, by, grant_id):
    client = fd08t._client(db, by)
    intent = client.post(f"/api/horses/h-bella/leasee-grants/{grant_id}/signed-copy",
                         json={"filename": "lease.pdf", "mime_type": "application/pdf", "byte_size": 2048})
    if intent.status_code != 200:
        return intent
    copy_id = intent.json()["copy"]["id"]
    return client.post(f"/api/horses/h-bella/leasee-grants/{grant_id}/signed-copy/{copy_id}/confirm",
                       json={"byte_size": 2048})


def test_switch_off_a_grant_starts_at_once_as_before(monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    db = fd08t._db()
    grant = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]
    assert grant["status"] == "active" and grant["awaiting_agreement"] is False and grant["agreement"] is None
    assert "lessee-1" in _lessees(db)


def test_a_new_lease_awaits_its_agreement_and_gives_nothing(agreement_on):
    db = fd08t._db()
    grant = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]
    assert grant["status"] == "pending" and grant["awaiting_agreement"] is True
    assert "lessee-1" not in _lessees(db)
    notice = next(n for n in db.notifications.rows if n.get("user_id") == "lessee-1")
    assert "starts when the lease agreement is signed" in (notice.get("summary") or notice.get("body") or "")
    again = fd08t._grant(db, OWNER, user_id="lessee-1")
    assert again.status_code == 409 and "awaiting its signed agreement" in again.json()["detail"]


def test_management_marks_a_signed_copy_in_effect_once_and_the_lease_starts(agreement_on, storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    assert _signed_copy(db, OWNER, gid).status_code == 403          # the owner grants; management marks it signed
    assert _signed_copy(db, GROOM, gid).status_code == 403
    done = _signed_copy(db, MANAGER, gid)
    assert done.status_code == 200, done.text
    grant = done.json()["grant"]
    assert grant["status"] == "active" and grant["awaiting_agreement"] is False
    assert grant["agreement"]["kind"] == "signed_copy" and grant["agreement"]["marked_by_user_id"] == "mgr-1"
    assert "lessee-1" in _lessees(db)
    copy_id = grant["agreement"]["document_id"]
    repeat = fd08t._client(db, MANAGER).post(
        f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy/{copy_id}/confirm", json={})
    assert repeat.status_code == 200 and repeat.json()["grant"]["activated_at"] == grant["activated_at"]
    assert _signed_copy(db, MANAGER, gid).status_code == 409        # nothing left to start
    for reader in (OWNER, LESSEE, MANAGER):
        read = fd08t._client(db, reader).get(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy")
        assert read.status_code == 200 and read.json()["url"].endswith("sig=short-lived")
        assert "storage_key" not in read.json()["copy"]
    assert fd08t._client(db, GROOM).get(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy").status_code == 403


def test_a_revoked_lease_is_never_started_by_its_agreement(agreement_on, storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    intent = fd08t._client(db, MANAGER).post(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy",
                                             json={"filename": "lease.pdf", "mime_type": "application/pdf",
                                                   "byte_size": 2048}).json()
    fd08t._client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke", json={"reason": "fell through"})
    late = fd08t._client(db, MANAGER).post(
        f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy/{intent['copy']['id']}/confirm", json={})
    assert late.status_code == 409
    assert fd08t._grant_row(db, gid)["status"] == "revoked" and "lessee-1" not in _lessees(db)


def test_a_lease_to_an_email_learns_its_lessee_at_signup_but_waits_for_the_agreement(agreement_on, storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, email="newlee@x.test").json()["grant"]["id"]
    newcomer = {"id": "lessee-new", "role": "horse_owner", "barn_id": "barn-1", "email": "newlee@x.test"}
    db.users.rows.append(dict(newcomer))
    assert asyncio.run(lg.activate_pending_grants(db, newcomer)) == 0
    row = fd08t._grant_row(db, gid)
    assert (row["status"], row["grantee_user_id"], row["awaiting_agreement"]) == ("pending", "lessee-new", True)
    assert "lessee-new" not in _lessees(db)
    assert _signed_copy(db, MANAGER, gid).json()["grant"]["status"] == "active"
    assert "lessee-new" in _lessees(db)


def test_an_agreement_signed_before_the_lessee_joins_starts_the_lease_at_signup(agreement_on, storage):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, email="later@x.test").json()["grant"]["id"]
    signed = _signed_copy(db, MANAGER, gid).json()["grant"]
    assert (signed["status"], signed["awaiting_agreement"]) == ("pending", False)
    joiner = {"id": "lessee-later", "role": "horse_owner", "barn_id": "barn-1", "email": "later@x.test"}
    db.users.rows.append(dict(joiner))
    assert asyncio.run(lg.activate_pending_grants(db, joiner)) == 1
    assert fd08t._grant_row(db, gid)["status"] == "active" and "lessee-later" in _lessees(db)


def test_turning_the_switch_on_is_forward_only(monkeypatch, storage):
    """Leases granted before the switch keep their state: an active one stays active and in access, and one to an
    email (pending, no agreement awaited) still starts at signup exactly as before."""
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    db = fd08t._db()
    active = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    by_email = fd08t._grant(db, OWNER, email="before@x.test").json()["grant"]["id"]
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.LEASE_AGREEMENT_ACTIVATION)
    listing = fd08t._client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()["items"]
    states = {g["id"]: (g["status"], g["awaiting_agreement"]) for g in listing}
    assert states[active] == ("active", False) and states[by_email] == ("pending", False)
    assert "lessee-1" in _lessees(db)
    assert _signed_copy(db, MANAGER, active).status_code == 409      # nothing awaits on an earlier lease
    joiner = {"id": "lessee-before", "role": "horse_owner", "barn_id": "barn-1", "email": "before@x.test"}
    db.users.rows.append(dict(joiner))
    assert asyncio.run(lg.activate_pending_grants(db, joiner)) == 1
    assert fd08t._grant_row(db, by_email)["status"] == "active"


def test_the_paper_fallback_is_management_only_and_audited(agreement_on, storage, _quiet_audit):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    for outsider in (OWNER, fd08t.TRAINER, LESSEE, GROOM):
        assert _signed_copy(db, outsider, gid).status_code == 403
    assert not [a for a in _quiet_audit if a["action"] == "leasee_grant.agreement_in_effect"]
    assert _signed_copy(db, MANAGER, gid).status_code == 200
    entry = next(a for a in _quiet_audit if a["action"] == "leasee_grant.agreement_in_effect")
    assert entry["user"]["id"] == "mgr-1" and entry["resource_id"] == gid
    assert entry["metadata"]["kind"] == "signed_copy" and entry["metadata"]["started"] is True


def test_a_lease_past_its_end_is_not_started_and_a_racing_confirm_is_success(agreement_on, storage, monkeypatch):
    from core import lease_agreements
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    stale = dict(fd08t._grant_row(db, gid))
    intent = fd08t._client(db, MANAGER).post(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy",
                                             json={"filename": "lease.pdf", "mime_type": "application/pdf",
                                                   "byte_size": 2048}).json()
    copy_id = intent["copy"]["id"]
    past = dict(stale, ends_at="2020-01-01T00:00:00+00:00")
    with pytest.raises(lg.AgreementConflict):
        asyncio.run(lg.mark_agreement_in_effect(db, grant_row=past, actor=MANAGER,
                                                agreement={"kind": "signed_copy", "document_id": copy_id}))
    first = fd08t._client(db, MANAGER).post(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy/{copy_id}/confirm",
                                            json={})
    assert first.status_code == 200
    # A confirm that read the grant before the first one finished: same copy, so it reports success.
    second = asyncio.run(lease_agreements.confirm(db, dict(MANAGER), fd08t._horse(db), stale, copy_id))
    assert second["grant"]["status"] == "active" and second["grant"]["agreement"]["document_id"] == copy_id


def test_the_lessee_sees_an_awaiting_lease_and_a_cancelled_one_is_named_as_cancelled(agreement_on):
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    mine = fd08t._client(db, LESSEE).get("/api/me/leasee-grants").json()["items"]
    assert [(g["id"], g["awaiting_agreement"]) for g in mine] == [(gid, True)]
    fd08t._client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke", json={"reason": "fell through"})
    notice = [n for n in db.notifications.rows if n.get("user_id") == "lessee-1"][-1]
    assert "cancelled before its agreement was signed" in (notice.get("summary") or notice.get("body") or "")


def test_the_create_receipt_says_a_lease_awaits_and_says_nothing_new_otherwise():
    from core.access_editor_commands import safe_result
    assert safe_result({"grant": {"id": "g1", "status": "pending", "awaiting_agreement": True}})["awaiting_agreement"] is True
    assert "awaiting_agreement" not in safe_result({"grant": {"id": "g1", "status": "active", "awaiting_agreement": False}})


def test_management_who_also_owns_the_horse_may_mark_the_agreement(agreement_on):
    db = fd08t._db()
    owner_manager = {**MANAGER, "id": "owner-1"}          # the horse's owner holds the barn manager role too
    listing = fd08t._client(db, owner_manager).get("/api/horses/h-bella/leasee-grants").json()
    assert listing["viewer_role"] == "owner" and listing["can_mark_agreement"] is True
    assert fd08t._client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()["can_mark_agreement"] is False


def test_a_cancelled_lease_no_longer_reads_as_awaiting_and_a_lost_race_sends_no_second_notice(agreement_on, storage):
    from core import lease_agreements
    db = fd08t._db()
    gone = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    fd08t._client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gone}/revoke", json={"reason": "fell through"})
    items = {g["id"]: g for g in fd08t._client(db, OWNER).get("/api/horses/h-bella/leasee-grants").json()["items"]}
    assert items[gone]["status"] == "revoked" and items[gone]["awaiting_agreement"] is False
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    stale = dict(fd08t._grant_row(db, gid))
    done = _signed_copy(db, MANAGER, gid).json()
    copy_id = done["grant"]["agreement"]["document_id"]
    assert done["started_now"] is True
    late = asyncio.run(lease_agreements.confirm(db, dict(MANAGER), fd08t._horse(db), stale, copy_id))
    assert late["started_now"] is False
    started = [n for n in db.notifications.rows if n.get("user_id") == "lessee-1"
               and "has started" in (n.get("title") or "")]
    assert len(started) == 1



def _move_bella(db, barn_id):
    for horse in db.horses.rows:
        if horse["id"] == "h-bella":
            horse["barn_id"] = barn_id


NEW_MANAGER = {**MANAGER, "id": "mgr-2", "barn_id": "barn-2"}


def _copy_url(gid):
    return f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy"


def test_after_the_horse_moves_the_new_barns_management_does_not_read_the_old_lease(agreement_on, storage):
    """FF-31-R006: a signed copy filed by the old barn stays closed to the new barn; the owner and lessee keep it."""
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    assert _signed_copy(db, MANAGER, gid).status_code == 200
    assert fd08t._client(db, MANAGER).get(_copy_url(gid)).status_code == 200   # its own barn, before the move
    _move_bella(db, "barn-2")
    refused = fd08t._client(db, NEW_MANAGER).get(_copy_url(gid))
    assert refused.status_code == 403 and "barn that filed it" in refused.json()["detail"]
    # the owner and the lessee moved with the horse (the horse is loaded through the reader's barn)
    assert fd08t._client(db, {**OWNER, "barn_id": "barn-2"}).get(_copy_url(gid)).status_code == 200
    assert fd08t._client(db, {**LESSEE, "barn_id": "barn-2"}).get(_copy_url(gid)).status_code == 200


def test_after_the_horse_moves_the_new_barn_reads_a_copy_it_filed_itself(agreement_on, storage):
    """A lease still awaiting its agreement at the move: the new barn's management files and confirms the copy, so
    it reads it (the grant itself still names the old barn)."""
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    _move_bella(db, "barn-2")
    assert fd08t._grant_row(db, gid)["barn_id"] == "barn-1"
    assert _signed_copy(db, NEW_MANAGER, gid).status_code == 200
    assert fd08t._client(db, NEW_MANAGER).get(_copy_url(gid)).status_code == 200


def test_a_copy_and_grant_with_no_barn_are_read_as_the_horses_barn(agreement_on, storage):
    """Rows written before barns were stamped fall back to the horse's barn, as before."""
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    assert _signed_copy(db, MANAGER, gid).status_code == 200
    fd08t._grant_row(db, gid).pop("barn_id", None)
    for row in db["lease_agreement_copies"].rows:
        row.pop("barn_id", None)
    assert fd08t._client(db, MANAGER).get(_copy_url(gid)).status_code == 200
    _move_bella(db, "barn-2")
    assert fd08t._client(db, NEW_MANAGER).get(_copy_url(gid)).status_code == 200


@pytest.mark.parametrize("sweep", ["claimed", "removed"])
def test_a_confirm_that_loses_the_copy_to_the_upload_sweep_is_refused(agreement_on, storage, monkeypatch, sweep):
    """FF-31-R011: the abandoned-upload sweep claims (or removes) the copy between the confirm's read and its write."""
    from fastapi import HTTPException
    from core import lease_agreements
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]
    intent = fd08t._client(db, MANAGER).post(f"/api/horses/h-bella/leasee-grants/{gid}/signed-copy",
                                             json={"filename": "lease.pdf", "mime_type": "application/pdf",
                                                   "byte_size": 2048}).json()
    copy_id = intent["copy"]["id"]
    coll = db[lease_agreements.COLLECTION]
    real = coll.update_one

    async def sweep_first(query, update, **kw):
        if update.get("$set", {}).get("status") == lease_agreements.STATUS_UPLOADED:
            # The sweep acts first; then the confirm's conditional write matches nothing, as Mongo reports it.
            if sweep == "claimed":
                next(r for r in coll.rows if r.get("id") == copy_id)["status"] = "upload_abandoned"
            else:
                coll.rows[:] = [r for r in coll.rows if r.get("id") != copy_id]
            return SimpleNamespace(matched_count=0, modified_count=0)
        return await real(query, update, **kw)
    monkeypatch.setattr(coll, "update_one", sweep_first)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(lease_agreements.confirm(db, dict(MANAGER), fd08t._horse(db), fd08t._grant_row(db, gid), copy_id))
    assert refused.value.status_code == 409
    assert fd08t._grant_row(db, gid).get("agreement") in (None, {})
