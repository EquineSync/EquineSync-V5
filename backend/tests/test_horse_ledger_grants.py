"""FD-2026-09-09-27 — horse-ledger access grants: categories, listing state,
identity-only redaction and the no-hide rule, non-retroactive revocation,
and reasoned, standing-checked, owner-approved custodian removal.

Pins core/horse_ledger_grants.py and routes/horse_ledger_grants.py through
the real router, and core/provider_access.py folding provider grants (with
their redactions) into the provider reads. Fake DB (the launch-migrations
harness), no Mongo, no network.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_launch_migrations import _DB  # noqa: E402

from core import horse_ledger_grants as hlg  # noqa: E402
from core import provider_access  # noqa: E402
from routes.horse_ledger_grants import build_router  # noqa: E402

OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "olive@x.test", "full_name": "Olive"}
DEP_OWNER = {"id": "owner-dep", "role": "horse_owner", "barn_id": "barn-1", "email": "dep@x.test", "full_name": "Dee"}
TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test", "full_name": "Tess"}
TRAINER_2 = {"id": "trainer-2", "role": "trainer", "barn_id": "barn-1", "email": "t2@x.test", "full_name": "Theo"}
ADMIN = {"id": "admin-1", "role": "admin", "barn_id": "barn-1", "email": "a@x.test", "full_name": "Ada"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test", "full_name": "Mo"}
GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-1", "email": "g@x.test"}
VET = {"id": "vet-1", "role": "veterinarian", "barn_id": "barn-2", "email": "vet@x.test", "full_name": "Vic"}
FARRIER = {"id": "farrier-1", "role": "farrier", "barn_id": None, "email": "f@x.test", "full_name": "Fay"}
SP1 = {"id": "sp-1", "role": "service_provider", "barn_id": "barn-4", "email": "sp1@x.test", "full_name": "Sam"}
SP2 = {"id": "sp-2", "role": "service_provider", "barn_id": None, "email": "sp2@x.test", "full_name": "Sid"}
BUYER = {"id": "buyer-1", "role": "horse_owner", "barn_id": "barn-3", "email": "b@x.test", "full_name": "Bea"}
PRO_TRAINER = {"id": "pt-1", "role": "trainer", "barn_id": "barn-3", "email": "pt@x.test", "full_name": "Pat"}
FACILITY = {"id": "fac-1", "role": "admin", "barn_id": "barn-3", "email": "fac@x.test", "full_name": "Fern"}
BELLA = {"id": "h-bella", "barn_id": "barn-1", "name": "Bella", "primary_owner_id": "owner-1",
         "trainer_id": "trainer-1", "insurance": "Acme 123", "microchip_number": "985112004444",
         "emergency_contact_ids": ["ec-1"], "ownership_structure": "sole", "purchase_price": 12000}
DUKE = {"id": "h-duke", "barn_id": "barn-1", "name": "Duke", "owner_id": "owner-dep", "trainer_id": "trainer-1"}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _db() -> _DB:
    db = _DB()
    db.users.rows += [dict(u) for u in (OWNER, DEP_OWNER, TRAINER, TRAINER_2, ADMIN, MANAGER, GROOM, VET, FARRIER,
                                          SP1, SP2, BUYER, PRO_TRAINER, FACILITY)]
    db.horses.rows += [dict(BELLA), dict(DUKE)]
    # Olive holds her own Horse Owner account; Dee's access rests on the facility.
    db.account_memberships.rows.append({"id": "am-1", "user_id": "owner-1", "account_type": "individual_owner",
                                        "barn_id": None, "membership_status": "active"})
    db.vet_records.rows.append({"id": "vr-1", "horse_id": "h-bella", "barn_id": "barn-1", "title": "Spring vaccines",
                                "date": "2026-04-01", "vet_name": "Vic", "notes": "all clear"})
    db.farrier_history.rows.append({"id": "fh-1", "horse_id": "h-bella", "barn_id": "barn-1", "date": "2026-08-01",
                                    "notes": "Repeated abscess, left fore; foundering history noted"})
    db.horse_daily_check_logs.rows.append({"id": "dc-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                           "checked_at": "2026-09-09T08:00:00+00:00", "status": "watch"})
    db.horse_ledger_alerts.rows.append({"id": "al-1", "horse_id": "h-bella", "barn_id": "barn-1", "status": "open",
                                        "severity_rank": 2})
    db.horse_care_profiles.rows.append({"horse_id": "h-bella", "feeding": {"grain_feed_type": "oats"},
                                        "handling_behavior": {"notes": "bites when girthed"}})
    return db


def _client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _grant(db, by, horse="h-bella", review=True, **body):
    """Grant as the panel does (FF-07-R003): review the share, then issue it
    with the reviewed version. A refused review still sends the create, so
    the create's own refusal is what the caller sees."""
    body.setdefault("category", "provider")
    body.setdefault("purpose", "Synthetic share purpose")
    client = _client(db, by)
    if review:
        r = client.post(f"/api/horses/{horse}/ledger-access/review", json=body)
        if r.status_code == 200:
            body = {**body, "projection_version": r.json()["projection_version"]}
    return client.post(f"/api/horses/{horse}/ledger-access", json=body)


def _horse(db, horse_id="h-bella"):
    return next(h for h in db.horses.rows if h["id"] == horse_id)


def _listing(db, by, state, horse="h-bella"):
    return _client(db, by).put(f"/api/horses/{horse}/listing", json={"state": state})


# ---------------------------------------------------------------------------
# Who may grant
# ---------------------------------------------------------------------------

def test_owner_trainer_barn_owner_and_manager_may_grant_providers_and_nobody_else(_quiet_audit):
    db = _db()
    for who, kind, grantee in ((OWNER, "owner", "vet-1"), (TRAINER, "trainer", "farrier-1"),
                               (ADMIN, "admin", "sp-1"), (MANAGER, "barn_manager", "sp-2")):
        r = _grant(db, who, user_id=grantee)
        assert r.status_code == 200, (kind, r.text)
        g = r.json()["grant"]
        assert g["grant_type"] == "ledger_view" and g["category"] == "provider" and g["status"] == "active"
        assert g["granted_by_role"] == kind and g["scope"] == ["read"] and g["redactions"] == []
        assert g["retained_after_revocation"]["invoices_and_payments_made_or_due"] is True
    assert sorted(_horse(db)["ledger_viewer_user_ids"]) == ["farrier-1", "sp-1", "sp-2", "vet-1"]
    # The same provider twice on one horse is a duplicate, not a second grant.
    assert _grant(db, MANAGER, user_id="vet-1").status_code == 409
    # Each share is reviewed first (FF-07-R003), so the first created row follows its review row.
    created = next(a for a in _quiet_audit if a["action"] == "ledger_grant.created")
    assert created["metadata"]["category"] == "provider" and _quiet_audit[0]["action"] == "ledger_grant.reviewed"
    assert "vet@x.test" not in str(created["metadata"]) and "vet@x.test" not in str(_quiet_audit[0]["metadata"])
    assert _grant(db, GROOM, user_id="vet-1").status_code == 403
    # An unassigned trainer in another barn cannot even see the horse.
    assert _grant(db, PRO_TRAINER, user_id="vet-1").status_code == 404
    listing = _client(db, OWNER).get("/api/horses/h-bella/ledger-access").json()
    assert listing["viewer_role"] == "owner" and listing["owner_controls"] is True and listing["count"] == 4
    assert [c["key"] for c in listing["categories"]] == list(hlg.CATEGORIES)
    assert listing["no_hide_rule"] == hlg.NO_HIDE_RULE
    assert _client(db, GROOM).get("/api/horses/h-bella/ledger-access").status_code == 403


def test_grantee_accounts_match_the_category():
    db = _db()
    assert _grant(db, OWNER, user_id="buyer-1").status_code == 409  # an owner account is not a provider
    _listing(db, OWNER, "for_sale_or_lease")
    assert _grant(db, OWNER, category="prospective_trainer", user_id="vet-1").status_code == 409
    assert _grant(db, OWNER, category="boarding_facility", user_id="pt-1").status_code == 409
    assert _grant(db, OWNER, category="prospective_buyer", user_id="owner-1").status_code == 409  # already owns
    assert _grant(db, OWNER, category="prospective_trainer", user_id="pt-1").status_code == 200
    assert _grant(db, OWNER, category="boarding_facility", user_id="fac-1").status_code == 200
    assert _grant(db, OWNER, category="prospective_buyer", user_id="buyer-1").status_code == 200
    assert _grant(db, OWNER, category="not_a_category", user_id="buyer-1").status_code == 422
    assert _grant(db, OWNER, user_id="nobody").status_code == 404


# ---------------------------------------------------------------------------
# Listing state gates the prospective categories
# ---------------------------------------------------------------------------

def test_listing_gates_prospective_parties_and_never_providers(_quiet_audit):
    db = _db()
    for category in ("prospective_trainer", "boarding_facility", "prospective_buyer", "prospective_lessee"):
        r = _grant(db, OWNER, category=category, user_id="buyer-1")
        assert r.status_code == 409 and "listing" in r.json()["detail"], (category, r.text)
    assert _grant(db, OWNER, user_id="vet-1").status_code == 200  # providers never need a listing

    assert _listing(db, TRAINER, "for_lease").status_code == 403  # the trainer does not list the horse
    assert _listing(db, OWNER, "sideways").status_code == 422
    r = _listing(db, OWNER, "for_lease")
    assert r.status_code == 200 and r.json()["listing"]["state"] == "for_lease"
    assert _horse(db)["listing"]["set_by_user_id"] == "owner-1"
    assert any(a["action"] == "horse_listing.updated" and a["metadata"]["state"] == "for_lease" for a in _quiet_audit)

    assert _grant(db, OWNER, category="prospective_buyer", user_id="buyer-1").status_code == 409  # lease, not sale
    r = _grant(db, OWNER, category="prospective_lessee", user_id="buyer-1")
    assert r.status_code == 200 and r.json()["grant"]["listing_state_at_grant"] == "for_lease"
    assert _grant(db, OWNER, category="prospective_trainer", user_id="pt-1").status_code == 200
    assert _listing(db, MANAGER, "for_sale").status_code == 200  # a barn manager may list too
    assert _grant(db, OWNER, category="prospective_buyer", user_id="buyer-1").status_code == 200
    cats = {c["key"]: c for c in _client(db, OWNER).get("/api/horses/h-bella/ledger-access").json()["categories"]}
    assert cats["prospective_buyer"]["allowed_now"] and not cats["prospective_lessee"]["allowed_now"]
    assert cats["provider"]["requires"] is None and cats["prospective_lessee"]["requires"] == "listed for lease"


# ---------------------------------------------------------------------------
# Redaction: identity only; the no-hide rule
# ---------------------------------------------------------------------------

def test_redaction_is_identity_only_and_material_records_cannot_be_hidden():
    db = _db()
    for bad in (["health"], ["care_profile"], ["farrier_history"], ["owner_identity", "daily_checks"], ["notes"]):
        r = _grant(db, OWNER, user_id="vet-1", redactions=bad)
        assert r.status_code == 422 and r.json()["detail"] == hlg.NO_HIDE_RULE, (bad, r.text)
    assert hlg.validate_redactions(["owner_identity", "owner_identity", ""]) == ["owner_identity"]
    with pytest.raises(ValueError):
        hlg.validate_redactions(["vet_records"])

    r = _grant(db, OWNER, user_id="vet-1", redactions=["owner_identity", "billing_identity"])
    assert r.status_code == 200, r.text
    g = r.json()["grant"]
    assert g["redactions"] == ["owner_identity", "billing_identity"]
    assert "primary_owner_id" in g["redacted_fields"] and "insurance" in g["redacted_fields"]

    view = _client(db, VET).get("/api/horses/h-bella/ledger-view")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["view"] == "granted" and body["preview"] is False and body["redactions_applied"] == g["redactions"]
    ident = body["identity"]
    assert ident["name"] == "Bella" and ident["microchip_number"] == "985112004444"
    for hidden in ("primary_owner_id", "ownership_structure", "insurance", "purchase_price"):
        assert hidden not in ident, hidden
    assert ident["emergency_contact_ids"] == ["ec-1"]  # not redacted: the grantor did not ask
    # Material records are always present, whatever the grantor would prefer.
    assert body["health"]["vet_records"][0]["title"] == "Spring vaccines"
    assert "foundering" in body["farrier_history"][0]["notes"]
    assert body["daily_checks"][0]["id"] == "dc-1" and body["alerts"][0]["id"] == "al-1"
    assert body["care_profile"]["handling_behavior"]["notes"] == "bites when girthed"
    assert body["material_records_notice"] == hlg.NO_HIDE_RULE
    assert set(hlg.MATERIAL_RECORDS) >= {"health", "farrier_history", "daily_checks", "alerts", "care_profile"}

    # The grantor previews exactly what the grantee sees; a stranger cannot.
    prev = _client(db, OWNER).get(f"/api/horses/h-bella/ledger-view?grant_id={g['id']}")
    assert prev.status_code == 200 and prev.json()["preview"] is True and "insurance" not in prev.json()["identity"]
    assert "share_state" not in prev.json() and "share_state" not in body
    assert _client(db, BUYER).get(f"/api/horses/h-bella/ledger-view?grant_id={g['id']}").status_code == 404
    assert _client(db, FARRIER).get("/api/horses/h-bella/ledger-view").status_code == 404


def test_provider_grants_reach_the_provider_reads_with_their_redactions():
    db = _db()
    assert _grant(db, TRAINER, user_id="vet-1", redactions=["owner_identity"]).status_code == 200

    async def run():
        grants = await provider_access.provider_grants(db, VET)
        assert [g["horse_id"] for g in grants] == ["h-bella"]
        assert grants[0]["source"] == "fd27_grant" and grants[0]["category"] == "vet"
        assert provider_access.grant_care_filter(grants) == {"horse_id": "h-bella", "barn_id": "barn-1"}
        horse = await provider_access.require_provider_horse_access(db, VET, "h-bella")
        assert horse["name"] == "Bella" and "primary_owner_id" not in horse and horse["insurance"] == "Acme 123"
        assert await provider_access.provider_grants(db, FARRIER) == []
        with pytest.raises(Exception):
            await provider_access.require_provider_horse_access(db, FARRIER, "h-bella")
        # A second, unredacted grant on the same horse lifts the redaction.
        assert _grant(db, OWNER, user_id="vet-1").status_code == 409  # duplicate category+grantee
        assert provider_access.grant_redactions(grants + [{"horse_id": "h-bella", "redactions": []}], "h-bella") == []

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Pending email grants activate on account creation, across barns
# ---------------------------------------------------------------------------

def test_pending_email_grant_activates_for_a_matching_role_in_any_barn(_quiet_audit):
    db = _db()
    _listing(db, OWNER, "for_sale")
    r = _grant(db, OWNER, category="prospective_trainer", email="New.Trainer@x.test")
    assert r.status_code == 200 and r.json()["grant"]["status"] == "pending"
    assert _grant(db, OWNER, category="prospective_trainer", email="new.trainer@x.test").status_code == 409

    async def run():
        wrong_role = {"id": "u-owner", "role": "horse_owner", "barn_id": "barn-9", "email": "new.trainer@x.test"}
        assert await hlg.activate_pending_grants(db, wrong_role) == 0
        trainer = {"id": "u-trainer", "role": "trainer", "barn_id": "barn-9", "email": "new.trainer@x.test"}
        assert await hlg.activate_pending_grants(db, trainer) == 1
        assert _horse(db)["ledger_viewer_user_ids"] == ["u-trainer"]
        assert (await hlg.active_grants_for_user(db, trainer))[0]["category"] == "prospective_trainer"

    asyncio.run(run())
    assert _client(db, {"id": "u-trainer", "role": "trainer", "barn_id": "barn-9"}).get(
        "/api/horses/h-bella/ledger-view").status_code == 200
    mine = _client(db, {"id": "u-trainer", "role": "trainer", "barn_id": "barn-9"}).get("/api/me/ledger-access").json()
    assert mine["count"] == 1 and mine["items"][0]["horse"]["name"] == "Bella"
    assert any(a["action"] == "ledger_grant.activated" for a in _quiet_audit)


# ---------------------------------------------------------------------------
# The owner may end any access; ending it is not retroactive
# ---------------------------------------------------------------------------

def test_owner_ends_any_access_and_revocation_is_not_retroactive(_quiet_audit):
    db = _db()
    gid = _grant(db, TRAINER, user_id="vet-1").json()["grant"]["id"]
    db.provider_visit_notes.rows.append({"id": "pvn-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                         "provider_user_id": "vet-1", "note": "hoof abscess drained"})
    db.provider_invoices.rows.append({"id": "inv-1", "horse_id": "h-bella", "provider_user_id": "vet-1",
                                      "status": "due", "amount_cents": 18000})
    assert _client(db, TRAINER_2).post(f"/api/horses/h-bella/ledger-access/{gid}/revoke",
                                       json={"reason": "not mine"}).status_code == 403
    r = _client(db, OWNER).post(f"/api/horses/h-bella/ledger-access/{gid}/revoke", json={"reason": "Changed vets"})
    assert r.status_code == 200, r.text
    g = r.json()["grant"]
    assert g["status"] == "revoked" and g["revoke_reason"] == "Changed vets"
    # who revoked stays on the record; the answer carries no account ids (the lead, 11 Nov 2026)
    assert "revoked_by_user_id" not in g
    assert next(x for x in db.horse_access_grants.rows if x["id"] == gid)["revoked_by_user_id"] == "owner-1"
    assert g["history"][-1]["event"] == "revoked" and g["history"][-1]["retained"]["authored_records"] is True
    assert _horse(db)["ledger_viewer_user_ids"] == []
    # Forward access ends; what the vet holds stays exactly as it was.
    assert _client(db, VET).get("/api/horses/h-bella/ledger-view").status_code == 404
    # FF-07-R009: the owner can still preview what it showed, and the preview says it has ended.
    ended = _client(db, OWNER).get(f"/api/horses/h-bella/ledger-view?grant_id={gid}")
    assert ended.status_code == 200 and ended.json()["preview"] is True and ended.json()["share_state"] == "revoked"
    assert db.provider_visit_notes.rows[0]["note"] == "hoof abscess drained"
    assert db.provider_invoices.rows[0]["status"] == "due" and db.provider_invoices.rows[0]["amount_cents"] == 18000
    assert "provider_visit_notes" not in db.written and "provider_invoices" not in db.written
    audit = next(a for a in _quiet_audit if a["action"] == "ledger_grant.revoked")
    assert audit["metadata"]["retroactive"] is False
    note = next(n for n in db.notifications.rows if n["event_type"] == "ledger_grant.revoked")
    assert "stay with you" in note["summary"]
    # Idempotent; and the trainer may still revoke their own live grants.
    assert _client(db, OWNER).post(f"/api/horses/h-bella/ledger-access/{gid}/revoke",
                                   json={"reason": "again"}).json()["noop"] is True
    gid2 = _grant(db, TRAINER, user_id="farrier-1").json()["grant"]["id"]
    assert _client(db, TRAINER).post(f"/api/horses/h-bella/ledger-access/{gid2}/revoke",
                                     json={"reason": "done"}).status_code == 200


# ---------------------------------------------------------------------------
# Custodian removal: reason, standing, initiation, owner approval
# ---------------------------------------------------------------------------

def _removal(db, by, horse="h-bella", **body):
    return _client(db, by).post(f"/api/horses/{horse}/custodian-removals", json=body)


def test_owner_removes_a_trainer_with_a_reason_and_approves_the_transfer_of_care(_quiet_audit):
    db = _db()
    issued = _grant(db, TRAINER, user_id="vet-1").json()["grant"]["id"]
    assert _removal(db, OWNER, target_user_id="trainer-1").status_code == 422  # reason is required
    assert _removal(db, OWNER, target_user_id="trainer-1", reason="").status_code == 422
    assert _removal(db, OWNER, target_user_id="groom-1", reason="not a custodian").status_code == 409
    assert _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a dressage program",
                    successor_user_id="groom-1").status_code == 422  # a groom cannot take custody
    r = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a dressage program")
    assert r.status_code == 200, r.text
    row = r.json()["removal"]
    assert row["status"] == "pending_owner_approval" and row["initiated_by_role"] == "owner"
    assert row["target_role"] == "trainer" and row["account_standing"]["dependent_on_facility"] is False
    assert _removal(db, OWNER, target_user_id="trainer-1", reason="again").status_code == 409  # one open request

    assert _client(db, TRAINER_2).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/approve",
                                       json={"successor_user_id": "trainer-2"}).status_code == 403
    assert _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/approve",
                                   json={"successor_user_id": "trainer-1"}).status_code == 422
    r = _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/approve",
                                json={"successor_user_id": "trainer-2"})
    assert r.status_code == 200, r.text
    done = r.json()["removal"]
    assert done["status"] == "approved" and done["successor_user_id"] == "trainer-2" and done["approved_by_user_id"] == "owner-1"
    horse = _horse(db)
    assert horse["trainer_id"] == "trainer-2" and horse["removed_custodian_user_ids"] == ["trainer-1"]
    # The removed trainer has no forward authority on the horse ...
    assert _grant(db, TRAINER, user_id="farrier-1").status_code == 403
    assert _client(db, TRAINER).get("/api/horses/h-bella/ledger-access").status_code == 403
    assert hlg.grantor_role(TRAINER, horse) is None and hlg.grantor_role(TRAINER_2, horse) == "trainer"
    # ... and nothing is undone: the grant they issued stays until the owner says otherwise.
    assert next(g for g in db.horse_access_grants.rows if g["id"] == issued)["status"] == "active"
    audit = next(a for a in _quiet_audit if a["action"] == "custodian_removal.approved")
    assert audit["metadata"]["retroactive"] is False and audit["metadata"]["successor_role"] == "trainer"
    kinds = {n["user_id"]: n["summary"] for n in db.notifications.rows if n["event_type"] == "custodian_removal.approved"}
    assert "stay with you" in kinds["trainer-1"] and "transfer of care to you" in kinds["trainer-2"]
    assert _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/cancel",
                                   json={}).status_code == 409


def test_a_co_owner_who_is_also_a_custodian_cannot_be_removed(_quiet_audit):
    db = _db()
    row = _horse(db)
    row["secondary_owner_ids"] = ["trainer-1"]
    candidates = asyncio.run(hlg.custodian_candidates(db, row))
    assert "trainer-1" not in [p["id"] for p in candidates["targets"]]
    r = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a dressage program")
    assert r.status_code == 409 and "owns this horse" in r.json()["detail"]
    assert not (row.get("removed_custodian_user_ids") or [])


def test_someone_who_came_to_own_the_horse_since_the_request_stays_off_the_list(_quiet_audit):
    db = _db()
    made = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a dressage program").json()["removal"]
    _horse(db)["secondary_owner_ids"] = ["trainer-1"]
    impact = _client(db, OWNER).get(f"/api/horses/h-bella/custodian-removals/{made['id']}/impact")
    assert impact.json()["stale"] is True
    r = _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{made['id']}/approve",
                                json={"successor_user_id": "trainer-2"})
    assert r.status_code == 409, r.text
    assert "trainer-1" not in (_horse(db).get("removed_custodian_user_ids") or [])
    assert _horse(db)["trainer_id"] == "trainer-1"   # nothing of the removal was applied


def test_another_custodian_may_initiate_but_only_the_owner_finalises(_quiet_audit):
    db = _db()
    assert _removal(db, TRAINER, target_user_id="trainer-1", reason="myself").status_code == 422
    assert _removal(db, GROOM, target_user_id="trainer-1", reason="not a custodian").status_code == 403
    r = _removal(db, MANAGER, target_user_id="trainer-1", reason="Trainer left the facility",
                 successor_user_id="trainer-2")
    assert r.status_code == 200, r.text
    row = r.json()["removal"]
    assert row["status"] == "pending_owner_approval" and row["initiated_by_role"] == "barn_manager"
    assert row["successor_user_id"] == "trainer-2"
    note = next(n for n in db.notifications.rows if n["event_type"] == "custodian_removal.requested")
    assert note["user_id"] == "owner-1" and "until you approve" in note["summary"]
    assert _horse(db)["trainer_id"] == "trainer-1"  # nothing changes before the owner approves
    assert _client(db, MANAGER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/approve",
                                     json={"successor_user_id": "trainer-2"}).status_code == 403
    assert _client(db, TRAINER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/cancel",
                                     json={}).status_code == 403
    listing = _client(db, OWNER).get("/api/horses/h-bella/ledger-access").json()
    assert listing["custodian_removals"][0]["target"]["full_name"] == "Tess"
    assert listing["custodian_removals"][0]["successor"]["full_name"] == "Theo"
    r = _client(db, MANAGER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/cancel",
                                  json={"reason": "resolved in person"})
    assert r.status_code == 200 and r.json()["removal"]["status"] == "cancelled"
    assert any(a["action"] == "custodian_removal.cancelled" for a in _quiet_audit)
    # Barn owners and managers can be the target too.
    r = _removal(db, OWNER, target_user_id="mgr-1", reason="Facility change")
    assert r.status_code == 200 and r.json()["removal"]["target_role"] == "barn_manager"


def test_a_removal_never_tells_the_facility_where_else_the_owner_stands(_quiet_audit):
    """An owner whose access rests on a membership elsewhere: the request a home-barn custodian sees names neither
    that account nor that it is another barn, reads the same as any owner whose access doesn't rest on the facility,
    and a request stored before this reads the same (the lead, 13 Nov 2026; FF-07)."""
    db = _db()
    db.account_memberships.rows.append({"id": "am-elsewhere", "user_id": "owner-dep", "account_type": "barn",
                                        "barn_id": "barn-elsewhere", "membership_status": "active"})
    r = _removal(db, MANAGER, horse="h-duke", target_user_id="trainer-1", reason="Leaving the barn")
    assert r.status_code == 200, r.text
    row = r.json()["removal"]
    assert row["account_standing"] == {"dependent_on_facility": False, "basis": hlg.STANDING_APART, "remedy": None}
    assert "barn-elsewhere" not in r.text and "another" not in r.text
    stored = next(x for x in db[hlg.REMOVAL_COLLECTION].rows if x["id"] == row["id"])
    assert "barn-elsewhere" not in str(stored) and "another" not in str(stored["account_standing"])
    assert stored["account_standing"]["basis"] == hlg.STANDING_APART            # a membership elsewhere, at rest
    assert not any("barn-elsewhere" in str(a.get("metadata")) for a in _quiet_audit)
    # Olive's own Horse Owner account reads exactly the same, so the reason can't be told by elimination.
    olive = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a dressage program").json()["removal"]
    assert olive["account_standing"] == row["account_standing"]
    olive_stored = next(x for x in db[hlg.REMOVAL_COLLECTION].rows if x["id"] == olive["id"])
    assert olive_stored["account_standing"]["basis"] == hlg.STANDING_APART      # an individual owner membership, at rest
    # A request stored before this, naming the other account, reads the same through every view.
    stored["account_standing"] = {"dependent_on_facility": False, "remedy": None,
                                  "basis": "membership in another account (barn-elsewhere)"}
    assert hlg.removal_view(stored)["account_standing"]["basis"] == hlg.STANDING_APART
    listed = _client(db, MANAGER).get("/api/horses/h-duke/ledger-access")
    assert listed.status_code == 200 and "barn-elsewhere" not in listed.text, listed.text


def _barn_ids(value) -> set:
    """Every barn_id anywhere in an answer."""
    if isinstance(value, dict):
        return {v for k, v in value.items() if k == "barn_id"} | set().union(*(_barn_ids(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_barn_ids(v) for v in value)) if value else set()
    return set()


def _elsewhere(db):
    db.account_memberships.rows.append({"id": "am-elsewhere", "user_id": "owner-dep", "account_type": "barn",
                                        "barn_id": "barn-elsewhere", "membership_status": "active"})


OLD_TEXT = "membership in another account (barn-elsewhere)"


def _as_stored_before(db, removal_id):
    """A request stored before #1473: the old basis, and a history entry carrying it."""
    row = next(x for x in db[hlg.REMOVAL_COLLECTION].rows if x["id"] == removal_id)
    row["account_standing"] = {"dependent_on_facility": False, "basis": OLD_TEXT, "remedy": None, "account": "barn-elsewhere"}
    row["history"] = list(row.get("history") or []) + [{"event": "noted", "basis": OLD_TEXT}]


def _names_no_other_barn(answer):
    assert answer.status_code == 200, answer.text
    assert "barn-elsewhere" not in answer.text and "another" not in answer.text
    assert _barn_ids(answer.json()) <= {"barn-1"}


@pytest.mark.parametrize("stored_before", [False, True])
def test_approve_and_undo_answers_never_name_where_else_the_owner_stands(_quiet_audit, monkeypatch, stored_before):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.REMOVAL_UNDO)
    db = _db()
    _elsewhere(db)
    made = _removal(db, MANAGER, horse="h-duke", target_user_id="trainer-1", reason="Leaving the barn")
    _names_no_other_barn(made)
    rid = made.json()["removal"]["id"]
    if stored_before:
        _as_stored_before(db, rid)
    approved = _client(db, DEP_OWNER).post(f"/api/horses/h-duke/custodian-removals/{rid}/approve",
                                           json={"successor_user_id": "trainer-2"})
    _names_no_other_barn(approved)
    assert approved.json()["removal"]["account_standing"] == {"dependent_on_facility": False, "basis": hlg.STANDING_APART,
                                                              "remedy": None}
    _names_no_other_barn(_client(db, DEP_OWNER).post(f"/api/horses/h-duke/custodian-removals/{rid}/undo"))
    _names_no_other_barn(_client(db, MANAGER).get("/api/horses/h-duke/ledger-access"))


@pytest.mark.parametrize("stored_before", [False, True])
def test_a_cancel_answer_never_names_where_else_the_owner_stands(_quiet_audit, stored_before):
    db = _db()
    _elsewhere(db)
    made = _removal(db, MANAGER, horse="h-duke", target_user_id="trainer-1", reason="Leaving the barn")
    rid = made.json()["removal"]["id"]
    if stored_before:
        _as_stored_before(db, rid)
    _names_no_other_barn(_client(db, DEP_OWNER).post(f"/api/horses/h-duke/custodian-removals/{rid}/cancel", json={}))


def test_a_dependent_standing_passes_through_unchanged(_quiet_audit):
    """Fail closed must not hide the one case the facility needs to read: the owner's access rests on it."""
    db = _db()
    made = _removal(db, MANAGER, horse="h-duke", target_user_id="trainer-1", reason="Leaving the barn")
    row = made.json()["removal"]
    want = {"dependent_on_facility": True, "basis": hlg.ONLY_THIS_FACILITY, "remedy": hlg.ACCOUNT_STANDING_REMEDY}
    assert row["account_standing"] == want
    refused = _client(db, DEP_OWNER).post(f"/api/horses/h-duke/custodian-removals/{row['id']}/approve",
                                          json={"successor_user_id": "trainer-2"})
    assert refused.status_code == 409
    listed = _client(db, MANAGER).get("/api/horses/h-duke/ledger-access").json()
    shown = next(r for r in listed["custodian_removals"] if r["id"] == row["id"])
    assert shown["account_standing"] == want
    assert [h.get("basis") for h in shown["history"] if h.get("event") == "blocked"] == [hlg.ONLY_THIS_FACILITY]


def test_the_view_passes_a_dependent_standing_only_with_an_allowed_basis_and_only_its_three_keys():
    """Fail closed both ways (CodeRabbit on c2a44e7c): a standing marked dependent with any other basis reads exactly as
    STANDING_APART, and an allowed dependent standing loses every key but the three."""
    apart = {"dependent_on_facility": False, "basis": hlg.STANDING_APART, "remedy": None}
    for basis in (OLD_TEXT, "anything else", None):
        row = {"account_standing": {"dependent_on_facility": True, "basis": basis, "remedy": hlg.ACCOUNT_STANDING_REMEDY}}
        assert hlg.removal_view(row)["account_standing"] == apart
    for basis in hlg.DEPENDENT_BASES:
        row = {"account_standing": {"dependent_on_facility": True, "basis": basis, "remedy": hlg.ACCOUNT_STANDING_REMEDY,
                                    "account": "barn-elsewhere"}}
        assert hlg.removal_view(row)["account_standing"] == {"dependent_on_facility": True, "basis": basis,
                                                             "remedy": hlg.ACCOUNT_STANDING_REMEDY}


def test_the_view_fails_closed_on_the_remedy_and_on_odd_history():
    """A dependent standing's remedy is always the constant, never what was stored; history keeps dict entries only
    and reads [] when it isn't a list (the lead, 15 Nov)."""
    row = {"account_standing": {"dependent_on_facility": True, "basis": hlg.ONLY_THIS_FACILITY, "remedy": "barn-elsewhere says so"},
           "history": [{"event": "requested"}, "barn-elsewhere", 7, None, {"event": "blocked", "basis": hlg.ONLY_THIS_FACILITY}]}
    view = hlg.removal_view(row)
    assert view["account_standing"]["remedy"] == hlg.ACCOUNT_STANDING_REMEDY
    assert view["history"] == [{"event": "requested"}, {"event": "blocked", "basis": hlg.ONLY_THIS_FACILITY}]
    for odd in (None, "history", {"event": "x"}, 3):
        assert hlg.removal_view({**row, "history": odd})["history"] == []


def test_a_standalone_owner_reads_the_same_at_rest_and_in_the_view(_quiet_audit):
    db = _db()
    db.users.rows.append({"id": "owner-solo", "role": "horse_owner", "barn_id": None, "email": "solo@x.test", "full_name": "Sol"})
    db.horses.rows.append({"id": "h-solo", "barn_id": "barn-1", "name": "Solo", "owner_id": "owner-solo", "trainer_id": "trainer-1"})
    made = _removal(db, MANAGER, horse="h-solo", target_user_id="trainer-1", reason="Leaving the barn")
    assert made.status_code == 200, made.text
    rid = made.json()["removal"]["id"]
    assert made.json()["removal"]["account_standing"]["basis"] == hlg.STANDING_APART
    stored = next(x for x in db[hlg.REMOVAL_COLLECTION].rows if x["id"] == rid)
    assert stored["account_standing"]["basis"] == hlg.STANDING_APART            # one constant at rest, too


def test_the_listing_names_people_without_their_home_barn(_quiet_audit):
    """_named gives a name, and only the role the row records for that person here: the barn's staff never read where
    a named person belongs, or what they are there."""
    db = _db()
    _elsewhere(db)
    granted = _grant(db, TRAINER, user_id="vet-1")
    assert granted.status_code == 200, granted.text
    _removal(db, MANAGER, horse="h-duke", target_user_id="trainer-1", reason="Leaving the barn", successor_user_id="trainer-2")
    for horse in ("h-bella", "h-duke"):
        listed = _client(db, MANAGER).get(f"/api/horses/{horse}/ledger-access")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert _barn_ids(body) <= {"barn-1"} and "barn-elsewhere" not in listed.text
        for removal in body["custodian_removals"]:
            assert removal["account_standing"]["basis"] in (hlg.STANDING_APART, *hlg.DEPENDENT_BASES)
            for who in (removal.get("target"), removal.get("successor")):
                assert who is None or set(who) <= {"full_name", "role"}
        grantees = [g["grantee"] for g in body["items"] if g.get("grantee")]
        assert all(set(g) == {"full_name"} for g in grantees)
        assert horse != "h-bella" or grantees, body["items"]       # the grant above is really in the listing
    duke = _client(db, MANAGER).get("/api/horses/h-duke/ledger-access").json()["custodian_removals"][0]
    assert duke["account_standing"]["basis"] == hlg.STANDING_APART


def test_a_facility_dependent_owner_must_fix_account_standing_first(_quiet_audit):
    db = _db()
    r = _removal(db, DEP_OWNER, horse="h-duke", target_user_id="trainer-1", reason="Leaving the barn")
    assert r.status_code == 200, r.text
    row = r.json()["removal"]
    assert row["status"] == "blocked_account_standing"
    assert row["account_standing"]["dependent_on_facility"] is True
    assert row["account_standing"]["remedy"] == hlg.ACCOUNT_STANDING_REMEDY
    r = _client(db, DEP_OWNER).post(f"/api/horses/h-duke/custodian-removals/{row['id']}/approve",
                                    json={"successor_user_id": "trainer-2"})
    assert r.status_code == 409 and r.json()["detail"] == hlg.ACCOUNT_STANDING_REMEDY
    assert any(a["action"] == "custodian_removal.blocked" for a in _quiet_audit)
    assert _horse(db, "h-duke")["trainer_id"] == "trainer-1"

    # Dee is added to another trainer's subscription (a membership outside this facility).
    db.account_memberships.rows.append({"id": "am-2", "user_id": "owner-dep", "account_type": "facility",
                                        "barn_id": "barn-7", "membership_status": "active"})
    r = _client(db, DEP_OWNER).post(f"/api/horses/h-duke/custodian-removals/{row['id']}/approve",
                                    json={"successor_user_id": "trainer-2"})
    assert r.status_code == 200, r.text
    assert r.json()["removal"]["status"] == "approved"
    assert r.json()["removal"]["account_standing"]["dependent_on_facility"] is False
    assert _horse(db, "h-duke")["trainer_id"] == "trainer-2"

    async def standing():
        assert (await hlg.owner_account_standing(db, {"id": "x", "role": "horse_owner", "barn_id": None}, "barn-1"))[
            "dependent_on_facility"] is False  # a standalone owner stands on their own
        assert (await hlg.owner_account_standing(db, None, "barn-1"))["dependent_on_facility"] is True

    asyncio.run(standing())
