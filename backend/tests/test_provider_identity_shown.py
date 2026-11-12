"""Providers 5c: a provider sees the horse's owner by default (founder 20d and 20g; lead 9 Nov 2026), behind
PROVIDER_FEATURES=provider_identity_shown.

New provider grants already hide nothing unless the owner ticks a box. With the switch on, an owner may still hide
billing identity or emergency contacts from a provider, never the owner identity: the create and review routes refuse
it with its own rule, the form leaves the box out for a provider, and a handover's successor is issued its new grant
without it. A hide an owner already set stays (no migration), and every other category keeps every hide. With the
switch off nothing changes.

The ledger-access routes through the FD-27 fake-DB harness (test_horse_ledger_grants); the handover through the real
application, normal JWT, test DB (test_provider_succession)."""
from __future__ import annotations

import asyncio

import test_provider_succession as su
from core import horse_ledger_grants as hlg
from core import provider_access
from test_horse_ledger_grants import OWNER, VET, _client, _db, _grant, _listing, _quiet_audit  # noqa: F401

ON = "provider_identity_shown"


def _form(db):
    got = _client(db, OWNER).get("/api/horses/h-bella/ledger-access")
    assert got.status_code == 200, got.text
    return got.json()


def test_with_the_switch_off_an_owner_may_still_hide_who_owns_the_horse_from_a_provider(monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = _db()
    form = _form(db)
    assert {r["key"]: r["hideable_from_providers"] for r in form["redactions"]} == {
        "owner_identity": True, "billing_identity": True, "emergency_contacts": True}
    assert form["provider_identity_rule"] is None
    made = _grant(db, OWNER, user_id="vet-1", redactions=["owner_identity"])
    assert made.status_code == 200, made.text
    assert made.json()["grant"]["redactions"] == ["owner_identity"]


def test_with_the_switch_on_a_provider_grant_cannot_hide_the_owner(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = _db()
    form = _form(db)
    assert {r["key"]: r["hideable_from_providers"] for r in form["redactions"]} == {
        "owner_identity": False, "billing_identity": True, "emergency_contacts": True}
    assert form["provider_identity_rule"] == hlg.PROVIDER_IDENTITY_RULE
    client = _client(db, OWNER)
    body = {"category": "provider", "user_id": "vet-1", "purpose": "Synthetic share purpose"}
    for path in ("/api/horses/h-bella/ledger-access/review", "/api/horses/h-bella/ledger-access"):
        refused = client.post(path, json={**body, "redactions": ["owner_identity", "billing_identity"]})
        assert refused.status_code == 422 and refused.json()["detail"] == hlg.PROVIDER_IDENTITY_RULE, (path, refused.text)
    assert not [g for g in db.horse_access_grants.rows if g.get("grantee_user_id") == "vet-1"]   # nothing issued
    made = _grant(db, OWNER, user_id="vet-1", redactions=["billing_identity", "emergency_contacts"])
    assert made.status_code == 200, made.text
    assert made.json()["grant"]["redactions"] == ["billing_identity", "emergency_contacts"]
    assert _grant(db, OWNER, user_id="farrier-1").json()["grant"]["redactions"] == []   # by default, nothing hidden

    async def provider_sees():
        return await provider_access.require_provider_horse_access(db, VET, "h-bella")
    seen = asyncio.run(provider_sees())
    assert seen["primary_owner_id"] == "owner-1" and "insurance" not in seen   # the owner shown, billing hidden


def test_with_the_switch_on_other_categories_keep_every_hide(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = _db()
    assert _listing(db, OWNER, "for_sale").status_code == 200
    made = _grant(db, OWNER, category="prospective_buyer", user_id="buyer-1", redactions=["owner_identity"])
    assert made.status_code == 200, made.text
    assert made.json()["grant"]["redactions"] == ["owner_identity"]
    assert hlg.hideable("prospective_buyer") == hlg.REDACTION_KEYS


def test_a_hide_an_owner_already_set_stays_when_the_switch_goes_on(monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    db = _db()
    assert _grant(db, OWNER, user_id="vet-1", redactions=["owner_identity"]).status_code == 200
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    [kept] = [g for g in db.horse_access_grants.rows if g.get("grantee_user_id") == "vet-1"]
    assert kept["redactions"] == ["owner_identity"]                                  # no migration

    async def provider_sees():
        return await provider_access.require_provider_horse_access(db, VET, "h-bella")
    assert "primary_owner_id" not in asyncio.run(provider_sees())                    # and it still applies


def test_a_successors_new_grant_drops_the_departing_providers_owner_hide_and_keeps_the_others(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession," + ON)
    db = su.seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"redactions": ["emergency_contacts", "owner_identity"]}})
    assert su.handover(client).status_code == 201
    bella = su._bella(client)
    assert bella["grant_terms"]["redactions"] == ["emergency_contacts"]           # what the owner is shown
    assert bella["grant_terms"]["hidden"] == ["Emergency contacts"]
    assert su.decide(client, su.OWNER, bella["id"]).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": su.NEXT, "horse_id": "su-h1"})
    assert made["redactions"] == ["emergency_contacts"]                            # what accepting issues
    # the departing provider's own grant keeps its hides
    assert sorted(db.horse_access_grants.find_one({"id": "su-g1"})["redactions"]) == ["emergency_contacts",
                                                                                      "owner_identity"]


def test_with_the_switch_off_a_successor_still_inherits_the_owners_hide(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")
    db = su.seed(isolated_app_database)
    assert su.handover(client).status_code == 201
    assert su.decide(client, su.OWNER, su._bella(client)["id"]).status_code == 200
    assert db.horse_access_grants.find_one({"grantee_user_id": su.NEXT, "horse_id": "su-h1"})["redactions"] == [
        "owner_identity"]


def test_what_a_provider_grant_may_hide(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    assert hlg.hideable(hlg.CATEGORY_PROVIDER) == ("billing_identity", "emergency_contacts")
    assert hlg.provider_hides(["owner_identity", "emergency_contacts"]) == ["emergency_contacts"]
    assert hlg.validate_redactions(["owner_identity"]) == ["owner_identity"]          # no category: unchanged
    monkeypatch.setenv("PROVIDER_FEATURES", "")
    assert hlg.hideable(hlg.CATEGORY_PROVIDER) == hlg.REDACTION_KEYS
    assert hlg.provider_hides(["owner_identity"]) == ["owner_identity"]


def _next_grant(db, gid, by, redactions):
    db.horse_access_grants.insert_one({
        "id": gid, "barn_id": su.BARN, "horse_id": "su-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": su.NEXT, "granted_by_user_id": by, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": redactions, "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})


def test_a_hide_already_on_the_successor_stays_on_their_new_grant(client, isolated_app_database, monkeypatch):
    # Existing hides stay (20g): the departing provider's owner-identity hide isn't carried, but one another grant
    # holds on the successor now is, so accepting still opens up nothing hidden from them.
    monkeypatch.setenv("PROVIDER_FEATURES", "succession," + ON)
    db = su.seed(isolated_app_database)
    _next_grant(db, "su-g-other", su.OWNER2, ["owner_identity"])   # another grantor's: never counted as already given
    assert su.handover(client).status_code == 201
    bella = su._bella(client)
    assert bella["grant_terms"]["redactions"] == ["owner_identity"]
    assert su.decide(client, su.OWNER, bella["id"]).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": su.NEXT, "horse_id": "su-h1",
                                            "granted_by_user_id": su.OWNER})
    assert made["redactions"] == ["owner_identity"]


def test_an_owners_own_grant_without_the_owner_hide_counts_as_already_given(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession," + ON)
    db = su.seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"redactions": ["emergency_contacts", "owner_identity"]}})
    _next_grant(db, "su-g-mine", su.OWNER, ["emergency_contacts"])
    assert su.handover(client).status_code == 201
    assert su.decide(client, su.OWNER, su._bella(client)["id"]).status_code == 200
    assert [g["id"] for g in db.horse_access_grants.find({"grantee_user_id": su.NEXT, "horse_id": "su-h1"})] == [
        "su-g-mine"]                                                             # held on the terms: nothing new issued


def test_naming_a_successor_keeps_a_hide_on_them_now_and_drops_the_departing_owner_hide(client, isolated_app_database,
                                                                                       monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession,succession_naming," + ON)
    db = su.seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "su-g1"}, {"$set": {"redactions": ["emergency_contacts", "owner_identity"]}})
    assert su.unnamed(client).status_code == 201
    rid = su.requests_for(client, su.OWNER)[0]["id"]
    found = su.lookup(client, su.OWNER, rid, su.NEXT + "@example.invalid")
    assert found.json()["grant_terms"]["redactions"] == ["emergency_contacts"]     # the departing owner hide dropped
    _next_grant(db, "su-g-other", su.OWNER2, ["owner_identity"])                    # now a hide is on the successor
    found = su.lookup(client, su.OWNER, rid, su.NEXT + "@example.invalid")
    assert found.json()["grant_terms"]["redactions"] == ["emergency_contacts", "owner_identity"]
    assert su.name_one(client, su.OWNER, rid).status_code == 200
    made = db.horse_access_grants.find_one({"grantee_user_id": su.NEXT, "horse_id": "su-h1",
                                            "granted_by_user_id": su.OWNER})
    assert sorted(made["redactions"]) == ["emergency_contacts", "owner_identity"]   # kept: issued through carried
